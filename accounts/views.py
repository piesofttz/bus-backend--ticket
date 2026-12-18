import random
from datetime import timedelta

import requests
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from xhtml2pdf import pisa

from .models import AgentWallet, Booking, Bus, OTP, Profile, Route, Seat, WalletTransaction
from .serializers import (
    AgentWalletSerializer,
    BookingSerializer,
    BusSerializer,
    LoginSerializer,
    OTPRequestSerializer,
    OTPVerifySerializer,
    RouteSerializer,
    SeatSerializer,
    UserSerializer,
    WalletDepositSerializer,
    WalletTransactionSerializer,
)
from .utils import normalize_phone_number
from .wallet import (
    TICKET_FEE_AMOUNT,
    confirm_wallet_topup,
    deduct_ticket_fee,
    deposit_to_wallet,
    get_or_create_wallet_for_user,
    get_wallet_by_phone,
    request_selcom_wallet_topup,
)


@extend_schema(
    summary='Login',
    description='Login with a registered phone number. Enter the 9 digits after +255 (e.g. 674303431). Returns JWT access + refresh tokens.',
    request=LoginSerializer,
    responses={200: {'type': 'object', 'properties': {
        'access_token': {'type': 'string', 'description': 'Access token (expires in 3 minutes)'},
        'refresh_token': {'type': 'string', 'description': 'Refresh token (expires in 7 days)'},
        'user': {'$ref': '#/components/schemas/User'},
        'message': {'type': 'string'},
    }}},
    tags=['Auth'],
)
@api_view(['POST'])
@permission_classes([AllowAny])
def login_view(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.validated_data['user']
    login(request, user)
    refresh = RefreshToken.for_user(user)
    if user.is_staff or user.is_superuser:
        try:
            from admin_panel.utils import log_admin_action
            log_admin_action(user, 'login', 'Admin logged in', request)
        except Exception:
            pass
    return Response({
        'access_token': str(refresh.access_token),
        'refresh_token': str(refresh),
        'user': UserSerializer(user).data,
        'message': 'Login successful.',
    }, status=status.HTTP_200_OK)


@extend_schema(
    summary='Logout',
    description='Blacklist the refresh token so the user must login again to get new tokens.',
    request={
        'application/json': {
            'type': 'object',
            'properties': {
                'refresh_token': {'type': 'string', 'description': 'The refresh token to blacklist'},
            },
            'required': ['refresh_token'],
        }
    },
    responses={200: {'type': 'object', 'properties': {'message': {'type': 'string'}}}},
    tags=['Auth'],
)
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def logout_view(request):
    try:
        refresh_token = request.data.get('refresh_token')
        token = RefreshToken(refresh_token)
        token.blacklist()
    except Exception:
        pass
    logout(request)
    return Response({'message': 'Logout successful.'}, status=status.HTTP_200_OK)


@extend_schema(
    summary='Get Current User',
    description='Get logged-in user profile',
    responses={200: UserSerializer},
    tags=['Auth'],
)
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def user_view(request):
    return Response(UserSerializer(request.user).data)


def _sms_configured():
    return bool(getattr(settings, 'SMS_API_URL', '') or '')


def _send_otp_sms(phone_number, code):
    """Send OTP via configured SMS API."""
    sms_url = getattr(settings, 'SMS_API_URL', '') or ''
    sms_user = getattr(settings, 'SMS_USER', '') or ''
    sms_pwd = getattr(settings, 'SMS_PWD', '') or ''
    sms_sender = getattr(settings, 'SMS_SENDER', '') or ''
    sms_language = getattr(settings, 'SMS_LANGUAGE', 'English') or 'English'

    # Provider expects 255XXXXXXXXX (no +)
    number = str(phone_number).strip().replace('+', '')
    msg = f'Your login OTP is {code}. Do not share it with anyone.'

    payload = [
        {
            "user": sms_user,
            "pwd": sms_pwd,
            "number": number,
            "msg": msg,
            "sender": sms_sender,
            "language": sms_language,
        }
    ]

    if not sms_url:
        # Local development fallback: no SMS provider configured.
        print(f"[DEV] SMS is not configured. OTP for {phone_number} is {code}", flush=True)
        return False

    try:
        resp = requests.post(
            sms_url,
            json=payload,
            headers={'Content-Type': 'application/json'},
            timeout=30,
        )
        try:
            print("Status Code", resp.status_code)
            print("Status Txt", resp.text)
        except Exception:
            pass
        try:
            resp.raise_for_status()
        except Exception as e:
            print(f"Exceptional one {e}")
        return resp.ok
    except Exception as e:
        print(f"Exceptional Two {e}")
        return False


@extend_schema(
    summary='Request OTP (Phone Login)',
    description='Request an OTP for the registered phone number. If a valid OTP already exists (within 12 hours), the same OTP will be reused.',
    request=OTPRequestSerializer,
    responses={
        200: {'type': 'object', 'properties': {
            'message': {'type': 'string'},
            'phone_number': {'type': 'string'},
            'expires_in_minutes': {'type': 'integer'},
            'expires_in_hours': {'type': 'integer'},
            'reuse_existing': {'type': 'boolean'},
            'sms_sent': {'type': 'boolean'},
            'otp': {'type': 'string', 'description': 'Only returned when DEBUG=True and no SMS provider is configured'},
        }},
        400: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
    },
    tags=['Auth'],
)
@api_view(['POST'])
@permission_classes([AllowAny])
def otp_request_view(request):
    serializer = OTPRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    phone_number = serializer.validated_data['phone_number']
    user = serializer.validated_data['user']

    now = timezone.now()
    existing_otp = OTP.objects.filter(phone_number=phone_number).order_by('-created_at').first()
    if existing_otp and existing_otp.expires_at > now:
        remaining = existing_otp.expires_at - now
        remaining_minutes = int(remaining.total_seconds() // 60)
        data = {
            'message': 'Using existing OTP. This OTP remains valid for 12 hours.',
            'phone_number': phone_number,
            'expires_in_minutes': remaining_minutes,
            'expires_in_hours': int(getattr(settings, 'OTP_EXPIRY_HOURS', 12)),
            'reuse_existing': True,
        }
        if settings.DEBUG and not _sms_configured():
            data['otp'] = existing_otp.code
            data['message'] = (
                'Using existing OTP. SMS is not configured, so the OTP is returned '
                'in this response for local testing.'
            )
        return Response(data, status=status.HTTP_200_OK)

    otp_length = getattr(settings, 'OTP_LENGTH', 6)
    code = ''.join([str(random.randint(0, 9)) for _ in range(int(otp_length))])
    expiry_hours = int(getattr(settings, 'OTP_EXPIRY_HOURS', 12))
    expires_at = now + timedelta(hours=expiry_hours)

    otp = OTP.objects.create(phone_number=phone_number, code=code, expires_at=expires_at)

    sent = _send_otp_sms(phone_number, code)

    data = {
        'message': 'OTP sent to your phone number.',
        'phone_number': phone_number,
        'expires_in_minutes': expiry_hours * 60,
        'expires_in_hours': expiry_hours,
        'reuse_existing': False,
        'sms_sent': sent,
    }
    if settings.DEBUG and not _sms_configured():
        data['otp'] = code
        data['message'] = (
            'SMS is not configured. The OTP is returned in this response and printed '
            'in the server console for local testing.'
        )
    return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    summary='Verify OTP (Phone Login)',
    description='Verify OTP and login. Returns JWT access + refresh tokens on success. Same OTP can be reused within 12 hours after logout.',
    request=OTPVerifySerializer,
    responses={
        200: {'type': 'object', 'properties': {
            'access_token': {'type': 'string'},
            'refresh_token': {'type': 'string'},
            'user': {'$ref': '#/components/schemas/User'},
            'message': {'type': 'string'},
        }},
        400: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
    },
    tags=['Auth'],
)
@api_view(['POST'])
@permission_classes([AllowAny])
def otp_verify_view(request):
    serializer = OTPVerifySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    phone_number = serializer.validated_data['phone_number']
    code = serializer.validated_data['code']

    try:
        profile = Profile.objects.get(phone_number=phone_number)
    except Profile.DoesNotExist:
        return Response({'error': 'This phone number is not registered.'}, status=status.HTTP_400_BAD_REQUEST)

    user = profile.user
    if not user.is_active:
        return Response({'error': 'User account is disabled.'}, status=status.HTTP_400_BAD_REQUEST)

    otp = OTP.objects.filter(phone_number=phone_number).order_by('-created_at').first()
    if not otp:
        return Response({'error': 'No OTP found. Please request a new OTP.'}, status=status.HTTP_400_BAD_REQUEST)

    now = timezone.now()
    if now > otp.expires_at:
        return Response({'error': 'OTP has expired. Please request a new OTP.'}, status=status.HTTP_400_BAD_REQUEST)

    max_attempts = int(getattr(settings, 'OTP_MAX_ATTEMPTS', 5))
    if otp.attempts >= max_attempts:
        return Response({'error': 'Too many failed attempts. Please request a new OTP.'}, status=status.HTTP_400_BAD_REQUEST)

    if otp.code != code:
        otp.attempts += 1
        otp.save(update_fields=['attempts'])
        return Response({'error': 'Invalid OTP.'}, status=status.HTTP_400_BAD_REQUEST)

    login(request, user)
    if user.is_staff or user.is_superuser:
        try:
            from admin_panel.utils import log_admin_action
            log_admin_action(user, 'login', 'Admin logged in via OTP', request)
        except Exception:
            pass

    refresh = RefreshToken.for_user(user)
    return Response({
        'access_token': str(refresh.access_token),
        'refresh_token': str(refresh),
        'user': UserSerializer(user).data,
        'message': 'Login successful.',
    }, status=status.HTTP_200_OK)


@extend_schema(
    summary='Register',
    description=(
        'Register a new user. Phone number is required (9 digits after +255, e.g. 674303431) '
        'and is used for login. No password is needed. A username is auto-generated.'
    ),
    request={
        'application/json': {
            'type': 'object',
            'properties': {
                'phone_number': {'type': 'string', 'description': 'Phone number (9 digits after +255), e.g. 674303431'},
                'email': {'type': 'string', 'description': 'Email address'},
                'first_name': {'type': 'string', 'description': 'First name'},
                'last_name': {'type': 'string', 'description': 'Last name'},
                'location': {'type': 'string', 'description': 'Location/address'},
                'nida_number': {'type': 'string', 'description': 'NIDA national ID'},
            },
            'required': ['phone_number'],
        }
    },
    responses={201: UserSerializer, 400: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
    tags=['Auth'],
)
@api_view(['POST'])
@permission_classes([AllowAny])
def register_view(request):
    phone_number = request.data.get('phone_number', '')
    email = request.data.get('email', '')
    first_name = request.data.get('first_name', '')
    last_name = request.data.get('last_name', '')
    location = request.data.get('location', '')
    nida_number = request.data.get('nida_number', '')

    normalized = normalize_phone_number(phone_number)
    if not normalized:
        return Response(
            {'error': 'Invalid phone number. Enter the 9 digits after +255, e.g. 674303431.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if Profile.objects.filter(phone_number=normalized).exists():
        return Response(
            {'error': 'This phone number is already registered.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    username = 'user_' + normalized[-9:]
    username = username[:150]

    user = User.objects.create_user(
        username=username,
        password=None,
        email=email,
        first_name=first_name,
        last_name=last_name,
    )

    profile = user.profile
    profile.phone_number = normalized
    profile.location = location
    profile.nida_number = nida_number
    profile.save()

    login(request, user)
    refresh = RefreshToken.for_user(user)
    return Response({
        'access_token': str(refresh.access_token),
        'refresh_token': str(refresh),
        'user': UserSerializer(user).data,
        'message': 'Registration successful.',
    }, status=status.HTTP_201_CREATED)


class RouteListView(APIView):
    # Route catalogue is public so clients can browse before logging in.
    permission_classes = [AllowAny]

    @extend_schema(
        summary='Search Routes',
        description='Search all bus routes by origin or destination. Pass ?search=mwanza to filter.',
        parameters=[
            OpenApiParameter(name='search', type=str, description='Search by origin or destination city'),
        ],
        responses={200: RouteSerializer(many=True)},
        tags=['Routes'],
    )
    def get(self, request):
        search = request.query_params.get('search', '').strip()
        routes = Route.objects.all()
        if search:
            routes = routes.filter(
                origin__icontains=search
            ) | routes.filter(
                destination__icontains=search
            )
        serializer = RouteSerializer(routes, many=True)
        return Response(serializer.data)


class RouteDetailView(APIView):
    # Route details are public so clients can view a route before logging in.
    permission_classes = [AllowAny]

    @extend_schema(
        summary='Get Route by ID',
        description='Get a single bus route by its ID.',
        responses={200: RouteSerializer, 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Routes'],
    )
    def get(self, request, route_id):
        try:
            route = Route.objects.get(pk=route_id)
        except Route.DoesNotExist:
            return Response(
                {'error': 'Route not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = RouteSerializer(route)
        return Response(serializer.data)


class AllBusListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get All Buses',
        description='Get all buses. Optional filters: route_id, search, origin, destination. Returns a list of buses when available; if none are found, returns an object with a message.',
        parameters=[
            OpenApiParameter(name='route_id', type=int, description='Filter by route ID', required=False),
            OpenApiParameter(name='search', type=str, description='Search by bus number or operator', required=False),
            OpenApiParameter(name='origin', type=str, description='Filter by origin city', required=False),
            OpenApiParameter(name='destination', type=str, description='Filter by destination city', required=False),
        ],
        responses={200: BusSerializer(many=True)},
        tags=['Buses'],
    )
    def get(self, request):
        buses = Bus.objects.all()
        route_id = request.query_params.get('route_id')
        search = request.query_params.get('search', '').strip()
        origin = request.query_params.get('origin', '').strip()
        destination = request.query_params.get('destination', '').strip()

        if route_id:
            buses = buses.filter(route_id=route_id)
        if search:
            buses = buses.filter(
                bus_number__icontains=search
            ) | buses.filter(
                operator__icontains=search
            )
        if origin:
            buses = buses.filter(route__origin__icontains=origin)
        if destination:
            buses = buses.filter(route__destination__icontains=destination)

        serializer = BusSerializer(buses, many=True)
        if not buses.exists():
            return Response({
                'buses': [],
                'count': 0,
                'message': 'No buses found.',
            }, status=status.HTTP_200_OK)
        return Response(serializer.data)


class BusListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get Buses for Route',
        description='Get all buses for a specific route by route ID. Returns a list of buses (empty list if none).',
        parameters=[
            OpenApiParameter(name='active_only', type=bool, description='If true, return only active buses (default: true)'),
        ],
        responses={200: BusSerializer(many=True), 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Buses'],
    )
    def get(self, request, route_id):
        try:
            route = Route.objects.get(pk=route_id)
        except Route.DoesNotExist:
            return Response(
                {'error': 'Route not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        buses = Bus.objects.filter(route=route).select_related('route').order_by('departure_time', 'id')
        active_only = request.query_params.get('active_only', '').strip().lower()
        if active_only in ('1', 'true', 'yes'):
            buses = buses.filter(is_active=True)
        serializer = BusSerializer(buses, many=True)
        return Response(serializer.data)


class SeatListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get Seats for Bus',
        description='Get all seats for a specific bus with availability status',
        responses={200: SeatSerializer(many=True), 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Seats'],
    )
    def get(self, request, bus_id):
        try:
            bus = Bus.objects.get(pk=bus_id)
        except Bus.DoesNotExist:
            return Response(
                {'error': 'Bus not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        seats = Seat.objects.filter(bus=bus)
        serializer = SeatSerializer(seats, many=True)
        return Response(serializer.data)


class BookingCreateView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Book a Ticket',
        description='Create a new booking. Agent provides full_name, phone_number, bus ID, seat ID, travel_date, travel_time. Ticket number is auto-generated.',
        request={
            'application/json': {
                'type': 'object',
                'properties': {
                    'full_name': {'type': 'string', 'description': 'Client full name'},
                    'phone_number': {'type': 'string', 'description': 'Client phone number'},
                    'bus': {'type': 'integer', 'description': 'Bus ID'},
                    'seat': {'type': 'integer', 'description': 'Seat ID'},
                    'travel_date': {'type': 'string', 'format': 'date', 'description': 'Travel date (YYYY-MM-DD)'},
                    'travel_time': {'type': 'string', 'format': 'time', 'description': 'Travel time (HH:MM)'},
                },
                'required': ['full_name', 'phone_number', 'bus', 'seat', 'travel_date', 'travel_time'],
            }
        },
        responses={201: BookingSerializer, 400: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Bookings'],
    )
    def post(self, request):
        serializer = BookingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            from django.db import transaction as db_transaction
            with db_transaction.atomic():
                booking = serializer.save(user=request.user)
                wallet, fee_tx, collection_tx, selcom_result = deduct_ticket_fee(
                    user=request.user,
                    booking=booking,
                )
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': f'Booking failed: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)

        response_data = BookingSerializer(booking).data
        response_data['wallet'] = {
            'phone_number': wallet.phone_number,
            'balance': str(wallet.balance),
            'ticket_fee_deducted': str(TICKET_FEE_AMOUNT),
            'selcom_collection': {
                'status': 'submitted' if selcom_result.get('success') else selcom_result.get('status', 'failed'),
                'message': selcom_result.get('message', ''),
                'reference': str(selcom_result.get('raw', {}).get('reference', '')),
            },
        }
        return Response(response_data, status=status.HTTP_201_CREATED)


class BookingListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='List My Bookings',
        description='Get all bookings made by the current user',
        responses={200: BookingSerializer(many=True)},
        tags=['Bookings'],
    )
    def get(self, request):
        bookings = Booking.objects.filter(user=request.user)
        serializer = BookingSerializer(bookings, many=True)
        return Response(serializer.data)


class BookingDetailView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get Booking Detail',
        description='Get a single booking by ID',
        responses={200: BookingSerializer, 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Bookings'],
    )
    def get(self, request, pk):
        try:
            booking = Booking.objects.get(pk=pk, user=request.user)
        except Booking.DoesNotExist:
            return Response(
                {'error': 'Booking not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = BookingSerializer(booking)
        return Response(serializer.data)

    @extend_schema(
        summary='Cancel Booking',
        description='Cancel/delete a booking and free the seat',
        responses={200: {'type': 'object', 'properties': {'message': {'type': 'string'}}}, 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Bookings'],
    )
    def delete(self, request, pk):
        try:
            booking = Booking.objects.get(pk=pk, user=request.user)
        except Booking.DoesNotExist:
            return Response(
                {'error': 'Booking not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        booking.status = 'cancelled'
        booking.delete()
        return Response(
            {'message': 'Booking cancelled successfully.'},
            status=status.HTTP_200_OK,
        )


class BookingReceiptPDFView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Download PDF Receipt',
        description='Download a PDF receipt for a booking',
        responses={200: {'description': 'PDF file'}, 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Bookings'],
    )
    def get(self, request, pk):
        try:
            booking = Booking.objects.get(pk=pk, user=request.user)
        except Booking.DoesNotExist:
            return Response(
                {'error': 'Booking not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        html_string = render_to_string('accounts/receipt.html', {'booking': booking})

        response = HttpResponse(content_type='application/pdf')
        response['Content-Disposition'] = (
            f'attachment; filename="receipt_{booking.ticket_number}.pdf"'
        )

        pisa_status = pisa.CreatePDF(html_string, dest=response)
        if pisa_status.err:
            return Response(
                {'error': 'Failed to generate PDF.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return response


class AgentWalletDepositView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Top up Wallet (real money via Selcom)',
        description=(
            'Creates a Selcom checkout order and triggers Wallet Pull (USSD push) to the phone number. '
            'The customer enters their PIN on the phone. The wallet balance is credited '
            'only after Selcom confirms the payment (via callback or /wallet/deposit/status/).'
        ),
        request=WalletDepositSerializer,
        responses={
            200: {'type': 'object', 'properties': {
                'message': {'type': 'string'},
                'wallet': {'type': 'object'},
                'transaction': {'type': 'object'},
                'selcom': {'type': 'object'},
            }},
            400: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
        },
        tags=['Wallet'],
    )
    def post(self, request):
        serializer = WalletDepositSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        phone_number = serializer.validated_data['phone_number']
        amount = serializer.validated_data['amount']

        try:
            wallet, tx, selcom_result = request_selcom_wallet_topup(
                user=request.user,
                phone_number=phone_number,
                amount=amount,
            )
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': f'Could not start wallet top-up: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)

        meta = tx.metadata or {}
        selcom_data = {
            'status': selcom_result.get('status'),
            'message': selcom_result.get('message'),
            'reference': selcom_result.get('reference'),
            'order_id': meta.get('order_id') or selcom_result.get('order_id'),
            'transid': meta.get('transid') or selcom_result.get('transid'),
            'payment_status': selcom_result.get('payment_status'),
            'http_status': selcom_result.get('http_status'),
        }
        if not selcom_result.get('success'):
            return Response({
                'error': 'Selcom top-up request failed.',
                'selcom': selcom_data,
                'transaction': WalletTransactionSerializer(tx).data,
            }, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'message': 'USSD push sent. Waiting for PIN confirmation on the phone.',
            'wallet': AgentWalletSerializer(wallet).data,
            'transaction': WalletTransactionSerializer(tx).data,
            'selcom': selcom_data,
        }, status=status.HTTP_200_OK)


class AgentWalletDepositStatusView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Check / confirm wallet top-up',
        description=(
            'Query Selcom for a wallet top-up transaction and credit the wallet when confirmed. '
            'Use order_id (preferred) or transid returned by the deposit endpoint.'
        ),
        parameters=[
            OpenApiParameter(name='order_id', type=str, description='Order ID returned by the deposit endpoint (preferred)', required=False),
            OpenApiParameter(name='transid', type=str, description='Transaction ID returned by the deposit endpoint', required=False),
            OpenApiParameter(name='reference', type=str, description='Selcom reference', required=False),
        ],
        responses={
            200: {'type': 'object', 'properties': {
                'message': {'type': 'string'},
                'credited': {'type': 'boolean'},
                'wallet': {'type': 'object'},
            }},
            400: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
            404: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
        },
        tags=['Wallet'],
    )
    def get(self, request):
        order_id = request.query_params.get('order_id', '').strip()
        transid = request.query_params.get('transid', '').strip()
        reference = request.query_params.get('reference', '').strip()
        if not order_id and not transid and not reference:
            return Response(
                {'error': 'order_id, transid, or reference query parameter is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            wallet, credited = confirm_wallet_topup(
                order_id=order_id or None,
                transid=transid or None,
                reference=reference or None,
            )
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        if not wallet:
            return Response(
                {'error': 'Pending wallet top-up not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response({
            'message': 'Wallet credited.' if credited else 'Top-up not confirmed yet.',
            'credited': credited,
            'wallet': AgentWalletSerializer(wallet).data,
        }, status=status.HTTP_200_OK)


class AgentWalletBalanceView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get Agent Wallet Balance by Phone Number',
        description='Get wallet balance and recent transactions by agent phone number (must start with +255).',
        parameters=[
            OpenApiParameter(name='phone_number', type=str, description='Agent phone number, e.g. +255674303431', required=True),
        ],
        responses={200: AgentWalletSerializer, 404: {'type': 'object', 'properties': {'error': {'type': 'string'}}}},
        tags=['Wallet'],
    )
    def get(self, request):
        phone_number = request.query_params.get('phone_number', '').strip()
        if not phone_number:
            return Response({'error': 'phone_number query parameter is required.'}, status=status.HTTP_400_BAD_REQUEST)

        wallet, normalized = get_wallet_by_phone(phone_number)
        if not normalized or not normalized.startswith('+255'):
            return Response({'error': 'Invalid phone number. Use a +255 phone number.'}, status=status.HTTP_400_BAD_REQUEST)
        if not wallet:
            return Response({
                'phone_number': normalized,
                'balance': '0.00',
                'message': 'No wallet found for this phone number.',
                'transactions': [],
            }, status=status.HTTP_404_NOT_FOUND)

        data = AgentWalletSerializer(wallet).data
        data['message'] = 'Wallet balance retrieved successfully.'
        return Response(data, status=status.HTTP_200_OK)


class AgentWalletTransactionsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Get My Wallet Transactions',
        description='Get wallet transactions for the authenticated agent.',
        responses={200: WalletTransactionSerializer(many=True)},
        tags=['Wallet'],
    )
    def get(self, request):
        try:
            wallet = get_or_create_wallet_for_user(request.user)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        txs = wallet.transactions.all()
        return Response(WalletTransactionSerializer(txs, many=True).data)


@extend_schema(
    summary='Payment Callback',
    description='Provider confirms payment; booking becomes confirmed. Accepts callback from payment provider (e.g. mpesa) and marks the associated booking as confirmed.',

    request={
        'application/json': {
            'type': 'object',
            'properties': {
                'booking_id': {'type': 'integer', 'description': 'Booking ID'},
                'ticket_number': {'type': 'string', 'description': 'Booking ticket number'},
                'status': {'type': 'string', 'description': 'Provider payment status (e.g. success/completed)'},
                'transaction_id': {'type': 'string', 'description': 'Provider transaction/reference ID'},
                'amount': {'type': 'number', 'description': 'Paid amount'},
                'phone_number': {'type': 'string', 'description': 'Payer phone number'},
            },
        }
    },
    responses={
        200: {'type': 'object', 'properties': {
            'message': {'type': 'string'},
            'booking_id': {'type': 'integer'},
            'ticket_number': {'type': 'string'},
            'status': {'type': 'string'},
        }},
        400: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
        404: {'type': 'object', 'properties': {'error': {'type': 'string'}}},
    },
    tags=['Payments'],
)
@api_view(['POST'])
@permission_classes([AllowAny])
def payment_callback_view(request, provider):
    data = request.data or {}
    booking_id = data.get('booking_id')
    ticket_number = data.get('ticket_number')

    # Selcom notification for a wallet top-up has no booking attached.
    if not booking_id and not ticket_number:
        wallet_transid = data.get('transid') or data.get('reference') or data.get('order_id')
        if wallet_transid:
            try:
                wallet, credited = confirm_wallet_topup(
                    order_id=str(data.get('order_id')) if data.get('order_id') else None,
                    transid=str(data.get('transid')) if data.get('transid') else None,
                    reference=str(data.get('reference') or data.get('transid') or data.get('order_id')),
                    result=data,
                )
            except ValueError:
                wallet, credited = None, False
            if wallet:
                return Response({
                    'message': 'Wallet top-up confirmed.' if credited else 'Wallet top-up already processed or still pending.',
                    'credited': credited,
                    'wallet': AgentWalletSerializer(wallet).data,
                }, status=status.HTTP_200_OK)

    booking = None
    if booking_id:
        booking = Booking.objects.filter(pk=booking_id).first()
    if not booking and ticket_number:
        booking = Booking.objects.filter(ticket_number=ticket_number).first()

    if not booking:
        return Response(
            {'error': 'Booking not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    # Provider confirms payment; booking becomes confirmed
    if booking.status != 'confirmed':
        booking.status = 'confirmed'
        booking.save(update_fields=['status'])
    else:
        booking.save(update_fields=[])

    return Response({
        'message': 'Payment confirmed. Booking is confirmed.',
        'booking_id': booking.id,
        'ticket_number': booking.ticket_number,
        'status': booking.status,
    }, status=status.HTTP_200_OK)
