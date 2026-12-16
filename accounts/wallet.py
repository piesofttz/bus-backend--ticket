from decimal import Decimal

from django.db import transaction
from django.db.models import Q

from .models import AgentWallet, WalletTransaction
from .selcom import generate_selcom_transid, query_selcom_transaction, send_collection_to_selcom
from .utils import normalize_phone_number

TICKET_FEE_AMOUNT = Decimal('400.00')


def _normalize_wallet_phone(phone_number):
    normalized = normalize_phone_number(phone_number)
    if not normalized or not normalized.startswith('+255'):
        raise ValueError('A valid +255 phone number is required to use the wallet.')
    return normalized


def get_or_create_wallet_for_phone(phone_number, user):
    """Get the wallet by phone number (the wallet identity).

    Falls back to the user's existing wallet if the phone has no wallet yet.
    This avoids duplicate-key errors when a wallet with the phone already exists
    but is linked to a different user.
    """
    normalized = _normalize_wallet_phone(phone_number)
    with transaction.atomic():
        wallet = AgentWallet.objects.select_for_update().filter(phone_number=normalized).first()
        if wallet:
            return wallet

        user_wallet = AgentWallet.objects.select_for_update().filter(user=user).first()
        if user_wallet:
            user_wallet.phone_number = normalized
            user_wallet.save(update_fields=['phone_number', 'updated_at'])
            return user_wallet

        return AgentWallet.objects.create(
            user=user,
            phone_number=normalized,
            balance=Decimal('0.00'),
        )


def get_or_create_wallet_for_user(user):
    profile = getattr(user, 'profile', None)
    phone = normalize_phone_number(getattr(profile, 'phone_number', None)) if profile else None
    if not phone:
        raise ValueError('User must have a valid +255 phone number to use wallet.')
    return get_or_create_wallet_for_phone(phone, user)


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
    # The phone number identifies the wallet to top up.
    wallet = get_or_create_wallet_for_phone(phone_number, user)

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


def request_selcom_wallet_topup(*, user, phone_number, amount):
    """Trigger a real money pull from the phone via Selcom Push USSD.

    The customer enters their PIN on the phone. Selcom's push response only
    confirms the prompt was sent, so the wallet balance stays unchanged until
    `confirm_wallet_topup` receives the C2B notification / status query.
    """
    wallet = get_or_create_wallet_for_phone(phone_number, user)

    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError('Amount must be greater than 0.')

    transid = generate_selcom_transid('DEP')
    result = send_collection_to_selcom(
        transid=transid,
        amount=amount,
        msisdn=wallet.phone_number,
        utilityref=transid,
    )

    with transaction.atomic():
        locked_wallet = AgentWallet.objects.select_for_update().get(pk=wallet.pk)
        tx = WalletTransaction.objects.create(
            wallet=locked_wallet,
            transaction_type='deposit',
            amount=amount,
            balance_before=locked_wallet.balance,
            balance_after=locked_wallet.balance,
            reference=f'SELCOM-{transid}',
            description='Selcom wallet top-up - waiting for PIN confirmation',
            status='pending' if result.get('success') else 'failed',
            external_reference=str(result.get('reference') or ''),
            metadata={
                'transid': transid,
                'source': 'selcom_pushussd',
                'selcom': result,
            },
        )
    return locked_wallet, tx, result


def _selcom_confirmed(result):
    if not result:
        return False
    resultcode = str(result.get('resultcode', '')).strip()
    outcome = str(result.get('result', '')).strip().upper()
    status = str(result.get('status', '')).strip().lower()
    return (
        resultcode == '000'
        or outcome in ('SUCCESS', 'COMPLETED')
        or status == 'success'
    )


def confirm_wallet_topup(*, transid=None, reference=None, result=None):
    """Credit the wallet once Selcom confirms a pending top-up.

    Returns (wallet, credited). `credited` is False if still pending, already
    credited, or not found.
    """
    if not transid and not reference:
        raise ValueError('transid or reference is required.')

    transactions = WalletTransaction.objects.filter(transaction_type='deposit')
    if transid:
        transactions = transactions.filter(metadata__transid=str(transid))
    else:
        transactions = transactions.filter(
            Q(external_reference=str(reference)) | Q(reference__icontains=str(reference))
        )
    tx = transactions.order_by('-id').first()
    if not tx:
        return None, False

    if result is None:
        # Selcom may resolve the transaction by our transid or by the reference
        # it returned in the push response. Try both.
        query_ids = []
        for candidate_id in (
            transid,
            (tx.metadata or {}).get('transid'),
            tx.external_reference,
        ):
            if candidate_id and str(candidate_id) not in query_ids:
                query_ids.append(str(candidate_id))

        result = {}
        for query_id in query_ids:
            candidate = query_selcom_transaction(query_id)
            if _selcom_confirmed(candidate):
                result = candidate
                break
            if not result or candidate.get('http_status') == 200:
                result = candidate

        if not result:
            return tx.wallet, False

        metadata = dict(tx.metadata or {})
        metadata['last_query'] = result
        tx.metadata = metadata
        tx.save(update_fields=['metadata'])

    if not _selcom_confirmed(result):
        if str(result.get('status', '')).lower() == 'failed' and tx.status == 'pending':
            with transaction.atomic():
                failed_tx = WalletTransaction.objects.select_for_update().get(pk=tx.pk)
                if failed_tx.status == 'pending':
                    failed_tx.status = 'failed'
                    failed_tx.description = 'Selcom wallet top-up failed'
                    failed_tx.save(update_fields=['status', 'description'])
        return tx.wallet, False

    with transaction.atomic():
        confirmed_tx = WalletTransaction.objects.select_for_update().get(pk=tx.pk)
        if confirmed_tx.status == 'completed':
            return confirmed_tx.wallet, False

        wallet = AgentWallet.objects.select_for_update().get(pk=confirmed_tx.wallet_id)
        before = wallet.balance
        wallet.balance = before + confirmed_tx.amount
        wallet.save(update_fields=['balance', 'updated_at'])

        confirmed_tx.balance_before = before
        confirmed_tx.balance_after = wallet.balance
        confirmed_tx.status = 'completed'
        confirmed_tx.description = 'Selcom wallet top-up confirmed'
        confirmed_tx.external_reference = str(result.get('reference') or confirmed_tx.external_reference)
        confirmed_tx.save(update_fields=[
            'balance_before', 'balance_after', 'status',
            'description', 'external_reference',
        ])
    return wallet, True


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
