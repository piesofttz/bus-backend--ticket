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


def _parse_response(resp, endpoint, payload):
    try:
        data = resp.json()
    except Exception:
        data = {'text': resp.text}

    resultcode = str(data.get('resultcode', '')).strip()
    result = str(data.get('result', '')).strip().upper()
    completed = resultcode == '000' or result == 'SUCCESS'
    in_progress = resultcode in ('111', '927') or result in ('INPROGRESS', 'INPROGRESS', 'PENDING')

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
        'reference': str(data.get('reference') or ''),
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


def _msisdn(phone_number):
    return str(phone_number).strip().replace('+', '')


def _amount(value):
    return str(int(Decimal(str(value))))


def send_collection_to_selcom(*, transid, amount, msisdn, utilityref=None):
    """Wallet Pull Funds (Push USSD).

    This triggers a PIN prompt on the customer's phone. A successful response
    only means the push was accepted; the money is actually debited after the
    customer enters PIN and Selcom sends a C2B notification.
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
