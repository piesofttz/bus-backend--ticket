from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import AgentWallet, Bus, Profile, Route, Seat, WalletTransaction
from .utils import normalize_phone_number


class PhoneNormalizationTests(TestCase):
    def test_nine_digits(self):
        self.assertEqual(normalize_phone_number('674303431'), '+255674303431')

    def test_with_country_code(self):
        self.assertEqual(normalize_phone_number('+255674303431'), '+255674303431')

    def test_with_local_code(self):
        self.assertEqual(normalize_phone_number('255674303431'), '+255674303431')

    def test_with_leading_zero(self):
        self.assertEqual(normalize_phone_number('0674303431'), '+255674303431')

    def test_invalid_short(self):
        self.assertIsNone(normalize_phone_number('12345'))

    def test_invalid_wrong_country(self):
        self.assertIsNone(normalize_phone_number('+254674303431'))


class LoginTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='user_674303431',
            password='testpass',
            email='a@b.com',
        )
        profile = self.user.profile
        profile.phone_number = '+255674303431'
        profile.save()

    def test_login_with_phone_only(self):
        resp = self.client.post('/api/auth/login/', {
            'phone_number': '674303431',
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('access_token', resp.data)
        self.assertEqual(resp.data['user']['username'], self.user.username)

    def test_login_with_full_phone(self):
        resp = self.client.post('/api/auth/login/', {
            'phone_number': '+255674303431',
        }, format='json')
        self.assertEqual(resp.status_code, 200)

    def test_login_unregistered_phone(self):
        resp = self.client.post('/api/auth/login/', {
            'phone_number': '777303431',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('not registered', str(resp.data))

    def test_login_invalid_phone(self):
        resp = self.client.post('/api/auth/login/', {
            'phone_number': '123',
        }, format='json')
        self.assertEqual(resp.status_code, 400)


class RegisterTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_register_with_phone(self):
        resp = self.client.post('/api/auth/register/', {
            'phone_number': '754234512',
            'email': 'c@d.com',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertIn('access_token', resp.data)
        self.assertTrue(
            Profile.objects.filter(phone_number='+255754234512').exists()
        )

    def test_register_requested_payload(self):
        resp = self.client.post('/api/auth/register/', {
            'phone_number': '674303431',
            'email': 'user@example.com',
            'first_name': 'John',
            'last_name': 'Doe',
            'location': 'Dar es Salaam',
            'nida_number': '19920101-12345-00123',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['user']['first_name'], 'John')
        self.assertEqual(resp.data['user']['last_name'], 'Doe')
        profile = Profile.objects.get(phone_number='+255674303431')
        self.assertEqual(profile.location, 'Dar es Salaam')
        self.assertEqual(profile.nida_number, '19920101-12345-00123')

    def test_register_duplicate_phone(self):
        user = User.objects.create_user(username='user_754234512', password='p')
        profile = user.profile
        profile.phone_number = '+255754234512'
        profile.save()

        resp = self.client.post('/api/auth/register/', {
            'phone_number': '754234512',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('already registered', str(resp.data))

    def test_register_invalid_phone(self):
        resp = self.client.post('/api/auth/register/', {
            'phone_number': '12',
        }, format='json')
        self.assertEqual(resp.status_code, 400)


class SeatOrderingTests(TestCase):
    def test_seats_ordered_chronologically(self):
        route = Route.objects.create(
            origin='Mwanza', destination='Dar es Salaam',
            price=35000, duration_hours=10, duration_minutes=0,
        )
        bus = Bus.objects.create(
            route=route, bus_number='BUS-TEST', operator='Test Coach',
            total_seats=53, departure_time='06:00', arrival_time='16:00',
        )
        for i in range(1, 54):
            Seat.objects.create(bus=bus, seat_number=str(i), position=i)

        seats = list(Seat.objects.filter(bus=bus))
        self.assertEqual(len(seats), 53)
        self.assertEqual([s.seat_number for s in seats], [str(n) for n in range(1, 54)])


class WalletSelcomTopupTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='user_750303433', password='x')
        profile = self.user.profile
        profile.phone_number = '+255750303433'
        profile.save()
        self.client.force_authenticate(user=self.user)

    @staticmethod
    def _order_result():
        return {
            'success': True,
            'completed': True,
            'status': 'success',
            'message': 'Order created',
            'reference': 'ORDERREF123',
            'resultcode': '000',
            'result': 'SUCCESS',
            'payment_token': 'TOKEN123',
            'gateway_buyer_uuid': 'BUYER123',
            'raw': {'resultcode': '000', 'result': 'SUCCESS', 'data': [{'payment_token': 'TOKEN123'}]},
            'http_status': 200,
        }

    @staticmethod
    def _payment_result():
        return {
            'success': True,
            'completed': False,
            'status': 'inprogress',
            'message': 'USSD push sent',
            'reference': 'PAYREF123',
            'resultcode': '111',
            'result': 'PENDING',
            'raw': {'resultcode': '111', 'result': 'PENDING'},
            'http_status': 200,
        }

    def _deposit(self):
        with patch('accounts.wallet.create_checkout_order_minimal', return_value=self._order_result()) as create_order, \
             patch('accounts.wallet.process_wallet_payment', return_value=self._payment_result()) as wallet_payment:
            resp = self.client.post('/api/auth/wallet/deposit/', {
                'phone_number': '+255750303433',
                'amount': '1000',
            }, format='json')
        return resp, create_order, wallet_payment

    def test_deposit_triggers_selcom_checkout_and_waits_for_confirmation(self):
        resp, create_order, wallet_payment = self._deposit()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(create_order.called)
        self.assertTrue(wallet_payment.called)
        tx = WalletTransaction.objects.get(pk=resp.data['transaction']['id'])
        self.assertEqual(tx.status, 'pending')
        self.assertEqual(tx.metadata['source'], 'selcom_checkout')
        self.assertTrue(tx.metadata['order_id'])
        self.assertTrue(tx.metadata['transid'])
        self.assertEqual(resp.data['selcom']['order_id'], tx.metadata['order_id'])
        self.assertEqual(resp.data['selcom']['transid'], tx.metadata['transid'])
        self.assertEqual(AgentWallet.objects.get(pk=tx.wallet_id).balance, Decimal('0.00'))

    def test_selcom_callback_credits_wallet_once(self):
        resp, _, _ = self._deposit()
        order_id = resp.data['selcom']['order_id']
        callback = {
            'order_id': order_id,
            'payment_status': 'COMPLETED',
            'transid': resp.data['selcom']['transid'],
            'reference': 'PAYREF123',
        }

        first = self.client.post('/api/payments/callback/selcom/', callback, format='json')
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.data['credited'])
        self.assertEqual(AgentWallet.objects.get(phone_number='+255750303433').balance, Decimal('1000.00'))

        second = self.client.post('/api/payments/callback/selcom/', callback, format='json')
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.data['credited'])
        self.assertEqual(AgentWallet.objects.get(phone_number='+255750303433').balance, Decimal('1000.00'))

    def test_status_query_credits_wallet(self):
        resp, _, _ = self._deposit()
        order_id = resp.data['selcom']['order_id']
        confirmed = {
            'success': True,
            'completed': True,
            'status': 'success',
            'resultcode': '000',
            'result': 'SUCCESS',
            'payment_status': 'COMPLETED',
            'reference': 'PAYREF123',
            'order_id': order_id,
            'raw': {'resultcode': '000', 'result': 'SUCCESS', 'data': [{'payment_status': 'COMPLETED', 'order_id': order_id}]},
            'http_status': 200,
        }
        with patch('accounts.wallet.query_checkout_order_status', return_value=confirmed):
            status_resp = self.client.get('/api/auth/wallet/deposit/status/', {'order_id': order_id})

        self.assertEqual(status_resp.status_code, 200)
        self.assertTrue(status_resp.data['credited'])
        self.assertEqual(AgentWallet.objects.get(phone_number='+255750303433').balance, Decimal('1000.00'))
