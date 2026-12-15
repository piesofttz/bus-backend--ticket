import base64
import hashlib
import hmac
from datetime import datetime, timezone
from decimal import Decimal

import requests
from django.conf import settings


def _timestamp():
    # ISO8601 with timezone offset; Selcom examples show +03:00 style
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')


def _sign(timestamp, signed_fields, payload, api_secret):
    parts = [f'timestamp={timestamp}']
    for field in signed_fields.split(','):
        field = field.strip()
        if field:
            parts.append(f'{field}={payload.get(field, "")}')
    signing_string = '&'.join(parts)
    digest = hmac.new(api_secret.encode('utf-8'), signing_string.encode('utf-8'), hashlib.sha256).digest()
    return base64.b64encode(digest).decode('utf-8')


def selcom_is_configured():
    return all([
        getattr(settings, 'SELCOM_BASE_URL', ''),
        getattr(settings, 'SELCOM_API_KEY', ''),
        getattr(settings, 'SELCOM_API_SECRET', ''),
        getattr(settings, 'SELCOM_VENDOR', ''),
    ])


def send_collection_to_selcom(*, transid, amount, msisdn, utilityref=None):
    """Send funds to Selcom collection account using Wallet Pull Funds (Push USSD).

    Returns dict with success/status/message/raw.
    """
    if not selcom_is_configured():
        return {
            'success': False,
            'status': 'skipped',
            'message': 'Selcom is not configured.',
            'raw': {},
        }

    base_url = settings.SELCOM_BASE_URL.rstrip('/')
    path = getattr(settings, 'SELCOM_COLLECTION_PATH', '/v1/wallet/pushussd')
    if not path.startswith('/'):
        path = '/' + path
    # avoid double /v1 when base_url already includes /v1
    if base_url.endswith('/v1') and path.startswith('/v1/'):
        url = f'{base_url}{path[3:]}'
    else:
        url = f'{base_url}{path}'

    payload = {
        'transid': str(transid),
        'utilityref': str(utilityref or getattr(settings, 'SELCOM_COLLECTION_UTILITYREF', 'BUS_TICKET_FEE')),
        'amount': str(int(Decimal(str(amount)))),
        'vendor': str(settings.SELCOM_VENDOR),
        'msisdn': str(msisdn).replace('+', ''),
    }

    # Selcom "Wallet Pull Funds (Push USSD)" docs: transid, utilityref, amount, vendor, msisdn
    signed_fields = 'transid,utilityref,amount,vendor,msisdn'

    timestamp = _timestamp()
    digest = _sign(timestamp, signed_fields, payload, settings.SELCOM_API_SECRET)
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Authorization': f'SELCOM {base64.b64encode(settings.SELCOM_API_KEY.encode("utf-8")).decode("utf-8")}',
        'Digest-Method': 'HS256',
        'Digest': digest,
        'Timestamp': timestamp,
        'Signed-Fields': signed_fields,
    }

    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=getattr(settings, 'SELCOM_TIMEOUT', 30))
        data = {}
        try:
            data = resp.json()
        except Exception:
            data = {'text': resp.text}
        ok = resp.ok and (str(data.get('resultcode', '')).upper() in ('000', '111') or str(data.get('result', '')).upper() in ('SUCCESS', 'PENDING'))
        return {
            'success': bool(ok),
            'status': 'submitted' if ok else 'failed',
            'message': data.get('message') or data.get('result') or resp.reason,
            'raw': data,
            'http_status': resp.status_code,
            'endpoint': url,
            'payload': payload,
        }
    except Exception as e:
        return {
            'success': False,
            'status': 'failed',
            'message': str(e),
            'raw': {},
            'endpoint': url,
        }
