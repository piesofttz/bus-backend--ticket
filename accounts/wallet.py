from decimal import Decimal

from django.db import transaction

from .models import AgentWallet, WalletTransaction
from .selcom import send_collection_to_selcom
from .utils import normalize_phone_number

TICKET_FEE_AMOUNT = Decimal('400.00')


def get_or_create_wallet_for_user(user):
    profile = getattr(user, 'profile', None)
    phone = normalize_phone_number(getattr(profile, 'phone_number', None)) if profile else None
    if not phone:
        raise ValueError('User must have a valid +255 phone number to use wallet.')

    with transaction.atomic():
        wallet, _ = AgentWallet.objects.select_for_update().get_or_create(
            user=user,
            defaults={'phone_number': phone, 'balance': Decimal('0.00')},
        )
        if wallet.phone_number != phone:
            wallet.phone_number = phone
            wallet.save(update_fields=['phone_number', 'updated_at'])
        return wallet


def get_wallet_by_phone(phone_number):
    normalized = normalize_phone_number(phone_number)
    if not normalized or not normalized.startswith('+255'):
        return None, normalized
    try:
        wallet = AgentWallet.objects.get(phone_number=normalized)
        return wallet, normalized
    except AgentWallet.DoesNotExist:
        return None, normalized


@transaction.atomic
def deposit_to_wallet(*, user, phone_number, amount, reference='', description='Wallet deposit'):
    wallet = get_or_create_wallet_for_user(user)
    normalized = normalize_phone_number(phone_number)
    if not normalized or normalized != wallet.phone_number:
        # allow depositing to own wallet by provided phone; enforce ownership
        if normalized != wallet.phone_number:
            raise ValueError('You can only deposit to your own wallet phone number.')

    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError('Amount must be greater than 0.')

    locked_wallet = AgentWallet.objects.select_for_update().get(pk=wallet.pk)
    before = locked_wallet.balance
    locked_wallet.balance = before + amount
    locked_wallet.save(update_fields=['balance', 'updated_at'])

    tx = WalletTransaction.objects.create(
        wallet=locked_wallet,
        transaction_type='deposit',
        amount=amount,
        balance_before=before,
        balance_after=locked_wallet.balance,
        reference=reference or f'DEP-{locked_wallet.id}-{WalletTransaction.objects.count() + 1}',
        description=description,
        status='completed',
        metadata={'source': 'api'},
    )
    return locked_wallet, tx


@transaction.atomic
def deduct_ticket_fee(*, user, booking):
    wallet = get_or_create_wallet_for_user(user)
    locked_wallet = AgentWallet.objects.select_for_update().get(pk=wallet.pk)

    fee = TICKET_FEE_AMOUNT
    if locked_wallet.balance < fee:
        raise ValueError(f'Insufficient wallet balance. Required Tsh {fee:.0f}, available Tsh {locked_wallet.balance:.0f}.')

    before = locked_wallet.balance
    locked_wallet.balance = before - fee
    locked_wallet.save(update_fields=['balance', 'updated_at'])

    fee_tx = WalletTransaction.objects.create(
        wallet=locked_wallet,
        transaction_type='ticket_fee',
        amount=fee,
        balance_before=before,
        balance_after=locked_wallet.balance,
        reference=f'BOOK-{booking.ticket_number}',
        description=f'Ticket fee deduction for booking {booking.ticket_number}',
        status='completed',
        booking=booking,
        metadata={'route': str(booking.bus.route), 'booking_id': booking.id},
    )

    selcom_result = send_collection_to_selcom(
        transid=f'BUSFEE{booking.id}{booking.ticket_number.replace("-", "")}'[:50],
        amount=fee,
        msisdn=locked_wallet.phone_number,
        utilityref=f'BUS-{booking.ticket_number}',
    )

    collection_tx = WalletTransaction.objects.create(
        wallet=locked_wallet,
        transaction_type='selcom_collection',
        amount=fee,
        balance_before=locked_wallet.balance,
        balance_after=locked_wallet.balance,
        reference=f'SELCOM-{booking.ticket_number}',
        description='Tsh 400 ticket fee sent to Selcom collection account',
        status='completed' if selcom_result.get('success') else 'failed',
        booking=booking,
        external_reference=str(selcom_result.get('raw', {}).get('reference', '')),
        metadata={
            'selcom': selcom_result,
            'booking_id': booking.id,
        },
    )

    return locked_wallet, fee_tx, collection_tx, selcom_result
