from django.conf import settings
from django.core.management.base import BaseCommand

from accounts.selcom import _build_url, selcom_is_configured


def _mask(value):
    value = str(value or '')
    if not value:
        return '(empty)'
    if len(value) <= 8:
        return '*' * len(value)
    return f'{value[:4]}...{value[-4:]}'


class Command(BaseCommand):
    help = 'Show the Selcom configuration used by the running process.'

    def handle(self, *args, **options):
        self.stdout.write(f"BASE_URL: {settings.SELCOM_BASE_URL}")
        self.stdout.write(f"VENDOR: {settings.SELCOM_VENDOR}")
        self.stdout.write(f"API_KEY: {_mask(settings.SELCOM_API_KEY)}")
        self.stdout.write(f"API_SECRET: {_mask(settings.SELCOM_API_SECRET)}")
        self.stdout.write(f"CONFIGURED: {selcom_is_configured()}")
        self.stdout.write(f"PUSH_USSD_URL: {_build_url(settings.SELCOM_COLLECTION_PATH)}")
        self.stdout.write(f"C2B_QUERY_URL: {_build_url(settings.SELCOM_C2B_QUERY_PATH)}")
        self.stdout.write(f"CASHIN_URL: {_build_url(settings.SELCOM_CASHIN_PATH)}")
