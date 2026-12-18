import base64
import hashlib
import hmac
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import requests
from django.conf import settings


def _timestamp():
    # ISO8601 with timezone offset; Selcom examples show +03:00 style.
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')


def _sign(timestamp, signed_fields, payload, api_secret):
    """Build timestamp=<ts>&field=value... and HMAC-SHA256 sign it."""
    parts = [f'timestamp={timestamp}']
    for field in signed_fields.split(','):
        field = field.strip()
        if field:
            parts.append(f'{field}={payload.get(field, "")}')
    signing_string = '&'.join(parts)
    digest = hmac.new(
        api_secret.encode('utf-8'),
        signing_string.encode('utf-8'),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode('utf-8')


def _build_url(path):
    """Join base URL and path without producing a duplicate /v1 segment."""
    base_url = settings.SELCOM_BASE_URL.rstrip('/')
    path = str(path)
    if not path.startswith('/'):
        path = '/' + path
    if base_url.endswith('/v1') and path.startswith('/v1/'):
        return f'{base_url}{path[3:]}'
    return f'{base_url}{path}'


def _auth_headers(signed_fields, payload):
    timestamp = _timestamp()
    api_key = settings.SELCOM_API_KEY.encode('utf-8')
    return {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Authorization': f'SELCOM {base64.b64encode(api_key).decode("utf-8")}',
        'Digest-Method': 'HS256',
        'Digest': _sign(timestamp, signed_fields, payload, settings.SELCOM_API_SECRET),
        'Timestamp': timestamp,
        'Signed-Fields': signed_fields,
    }


def _first_data_item(data):
    items = data.get('data')
    if isinstance(items, list) and items:
        first = items[0]
        if isinstance(first, dict):
            return first
    if isinstance(items, dict):
        return items
    return {}


def _parse_response(resp, endpoint, payload):
    try:
        data = resp.json()
    except Exception:
        data = {'text': resp.text}

    resultcode = str(data.get('resultcode', '')).strip()
    result = str(data.get('result', '')).strip().upper()
    item = _first_data_item(data) if isinstance(data, dict) else {}
    payment_status = str(item.get('payment_status') or data.get('payment_status') or '').strip().upper()

    completed = (
        resultcode == '000'
        and result in ('SUCCESS', 'COMPLETED')
        and payment_status in ('', 'COMPLETED', 'SUCCESS')
    ) or payment_status in ('COMPLETED', 'SUCCESS')
    in_progress = (
        resultcode in ('111', '927')
        or result in ('INPROGRESS', 'PENDING')
        or payment_status in ('PENDING', 'INPROGRESS')
    ) and not completed

    if completed:
        normalized_status = 'success'
    elif in_progress:
        normalized_status = 'inprogress'
    else:
        normalized_status = 'failed'

    return {
        'success': bool(resp.ok and (completed or in_progress)),
        'completed': bool(completed),
        'status': normalized_status,
        'message': str(data.get('message') or data.get('result') or resp.reason or ''),
        'resultcode': resultcode,
        'result': result,
        'reference': str(data.get('reference') or item.get('reference') or ''),
        'transid': str(data.get('transid') or item.get('transid') or ''),
        'order_id': str(item.get('order_id') or payload.get('order_id') or ''),
        'payment_status': payment_status,
        'payment_token': str(item.get('payment_token') or ''),
        'gateway_buyer_uuid': str(item.get('gateway_buyer_uuid') or ''),
        'payment_gateway_url': str(item.get('payment_gateway_url') or ''),
        'qr': str(item.get('qr') or ''),
        'raw': data,
        'http_status': resp.status_code,
        'endpoint': endpoint,
        'payload': payload,
    }


def _request(method, path, payload, signed_fields):
    url = _build_url(path)
    headers = _auth_headers(signed_fields, payload)
    try:
        if method == 'GET':
            resp = requests.get(
                url,
                params=payload,
                headers=headers,
                timeout=getattr(settings, 'SELCOM_TIMEOUT', 30),
            )
        elif method == 'DELETE':
            resp = requests.delete(
                url,
                params=payload,
                headers=headers,
                timeout=getattr(settings, 'SELCOM_TIMEOUT', 30),
            )
        else:
            resp = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=getattr(settings, 'SELCOM_TIMEOUT', 30),
            )
        return _parse_response(resp, url, payload)
    except Exception as e:
        return {
            'success': False,
            'completed': False,
            'status': 'failed',
            'message': str(e),
            'resultcode': '',
            'result': '',
            'reference': '',
            'transid': '',
            'order_id': str(payload.get('order_id') or ''),
            'payment_status': '',
            'payment_token': '',
            'gateway_buyer_uuid': '',
            'payment_gateway_url': '',
            'qr': '',
            'raw': {},
            'http_status': 0,
            'endpoint': url,
            'payload': payload,
        }


def selcom_is_configured():
    return all([
        getattr(settings, 'SELCOM_BASE_URL', ''),
        getattr(settings, 'SELCOM_API_KEY', ''),
        getattr(settings, 'SELCOM_API_SECRET', ''),
        getattr(settings, 'SELCOM_VENDOR', ''),
    ])


def generate_selcom_transid(prefix='WAL'):
    return f'{prefix}{uuid.uuid4().hex[:16].upper()}'


def generate_selcom_order_id(prefix='ORD'):
    # Selcom order_id must be unique per vendor.
    return f'{prefix}{uuid.uuid4().hex[:20].upper()}'


def _msisdn(phone_number):
    return str(phone_number).strip().replace('+', '')


def _amount(value):
    return str(int(Decimal(str(value))))


def create_checkout_order_minimal(*, order_id, amount, buyer_name, buyer_phone, buyer_email='',
                                  buyer_remarks='Wallet top up', merchant_remarks='Bus wallet top up',
                                  no_of_items=1, currency='TZS', webhook=None, redirect_url=None,
                                  cancel_url=None):
    """Create a Selcom Checkout order (minimal). Required before wallet-payment."""
    if not selcom_is_configured():
        return {
            'success': False, 'completed': False, 'status': 'skipped',
            'message': 'Selcom is not configured.', 'raw': {},
            'order_id': str(order_id),
        }

    payload = {
        'vendor': str(settings.SELCOM_VENDOR),
        'order_id': str(order_id),
        'buyer_email': str(buyer_email or f'{_msisdn(buyer_phone)}@example.com'),
        'buyer_name': str(buyer_name or 'Wallet Customer'),
        'buyer_phone': _msisdn(buyer_phone),
        'amount': int(Decimal(str(amount))),
        'currency': str(currency),
        'buyer_remarks': str(buyer_remarks),
        'merchant_remarks': str(merchant_remarks),
        'no_of_items': int(no_of_items),
    }
    # Optional fields only when provided.
    if webhook:
        payload['webhook'] = str(webhook)
    if redirect_url:
        payload['redirect_url'] = str(redirect_url)
    if cancel_url:
        payload['cancel_url'] = str(cancel_url)

    signed_fields = 'vendor,order_id,buyer_email,buyer_name,buyer_phone,amount,currency,buyer_remarks,merchant_remarks,no_of_items'
    path = getattr(settings, 'SELCOM_CREATE_ORDER_PATH', '/v1/checkout/create-order-minimal')
    result = _request('POST', path, payload, signed_fields)
    # Order creation is "successful" when Selcom returns 000/SUCCESS.
    if result.get('resultcode') == '000' or str(result.get('result', '')).upper() == 'SUCCESS':
        result['success'] = True
        result['completed'] = True
        result['status'] = 'success'
    return result


def process_wallet_payment(*, transid, order_id, msisdn):
    """Trigger USSD wallet pull for an existing checkout order."""
    if not selcom_is_configured():
        return {
            'success': False, 'completed': False, 'status': 'skipped',
            'message': 'Selcom is not configured.', 'raw': {},
            'order_id': str(order_id), 'transid': str(transid),
        }

    payload = {
        'transid': str(transid),
        'order_id': str(order_id),
        'msisdn': _msisdn(msisdn),
    }
    signed_fields = 'transid,order_id,msisdn'
    path = getattr(settings, 'SELCOM_WALLET_PAYMENT_PATH', '/v1/checkout/wallet-payment')
    return _request('POST', path, payload, signed_fields)


def query_checkout_order_status(order_id):
    """Query checkout order status by order_id."""
    if not selcom_is_configured():
        return {
            'success': False, 'completed': False, 'status': 'skipped',
            'message': 'Selcom is not configured.', 'raw': {},
            'order_id': str(order_id),
        }
    payload = {'order_id': str(order_id)}
    path = getattr(settings, 'SELCOM_ORDER_STATUS_PATH', '/v1/checkout/order-status')
    result = _request('GET', path, payload, 'order_id')
    # For order status, payment_status is authoritative.
    payment_status = str(result.get('payment_status') or '').upper()
    if payment_status == 'COMPLETED':
        result['success'] = True
        result['completed'] = True
        result['status'] = 'success'
    elif payment_status in ('PENDING', 'INPROGRESS'):
        result['success'] = True
        result['completed'] = False
        result['status'] = 'inprogress'
    elif payment_status in ('FAILED', 'CANCELLED', 'USERCANCELLED', 'REJECTED', 'EXPIRED'):
        result['success'] = False
        result['completed'] = False
        result['status'] = 'failed'
    return result


def send_collection_to_selcom(*, transid, amount, msisdn, utilityref=None):
    """Legacy wallet pull endpoint (kept for compatibility)."""
    if not selcom_is_configured():
        return {
            'success': False,
            'completed': False,
            'status': 'skipped',
            'message': 'Selcom is not configured.',
            'raw': {},
        }

    payload = {
        'transid': str(transid),
        'utilityref': str(utilityref or getattr(settings, 'SELCOM_COLLECTION_UTILITYREF', 'BUS_TICKET_FEE')),
        'amount': _amount(amount),
        'vendor': str(settings.SELCOM_VENDOR),
        'msisdn': _msisdn(msisdn),
    }
    signed_fields = 'transid,utilityref,amount,vendor,msisdn'
    path = getattr(settings, 'SELCOM_COLLECTION_PATH', '/v1/wallet/pushussd')
    return _request('POST', path, payload, signed_fields)


def query_selcom_transaction(transid):
    """Query C2B transaction status using the Selcom reference/transid."""
    if not selcom_is_configured():
        return {
            'success': False,
            'completed': False,
            'status': 'skipped',
            'message': 'Selcom is not configured.',
            'raw': {},
        }
    payload = {'transid': str(transid)}
    path = getattr(settings, 'SELCOM_C2B_QUERY_PATH', '/v1/c2b/query-status')
    return _request('GET', path, payload, 'transid')


def wallet_cashin(*, transid, amount, msisdn, utilitycode=None, utilityref=None, pin=None):
    """Wallet Cashin (/v1/walletcashin/process).

    Credits a wallet from the vendor float account. Requires the float PIN.
    utilitycode: VMCASHIN, AMCASHIN, TPCASHIN, EZCASHIN, HPCASHIN, TTCASHIN
    or CASHIN (Selcom auto-routes by MNP lookup).
    """
    if not selcom_is_configured():
        return {
            'success': False,
            'completed': False,
            'status': 'skipped',
            'message': 'Selcom is not configured.',
            'raw': {},
        }

    payload = {
        'transid': str(transid),
        'utilitycode': str(utilitycode or getattr(settings, 'SELCOM_CASHIN_UTILITYCODE', 'CASHIN')),
        'utilityref': _msisdn(utilityref or msisdn),
        'amount': _amount(amount),
        'vendor': str(settings.SELCOM_VENDOR),
        'pin': str(pin if pin is not None else getattr(settings, 'SELCOM_PIN', '')),
        'msisdn': _msisdn(msisdn),
    }
    signed_fields = 'transid,utilitycode,utilityref,amount,vendor,pin,msisdn'
    path = getattr(settings, 'SELCOM_CASHIN_PATH', '/v1/walletcashin/process')
    return _request('POST', path, payload, signed_fields)
