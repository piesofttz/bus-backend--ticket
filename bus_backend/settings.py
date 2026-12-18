"""
Django settings for bus_backend project.
"""
import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env if present
try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / '.env')
except Exception:
    pass

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'django-insecure-^qyj-)e6q^0n@h+h8%l2w&k0$t%+msm*3nry+v54fy!^waxxm#')

DEBUG = os.environ.get('DJANGO_DEBUG', 'True').lower() in ('true', '1', 'yes')

ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', '*').split(',')

_csrf_trusted_origins = os.environ.get('CSRF_TRUSTED_ORIGINS', '')
if _csrf_trusted_origins:
    CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in _csrf_trusted_origins.split(',') if origin.strip()]
else:
    CSRF_TRUSTED_ORIGINS = [
        'http://localhost:8000',
        'http://127.0.0.1:8000',
        'http://localhost:9093',
        'http://127.0.0.1:9093',
        'http://173.249.49.191:9093',
    ]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework.authtoken',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'drf_spectacular',
    'corsheaders',
    'accounts',
    'admin_panel',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'bus_backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'bus_backend.wsgi.application'

DATABASES = {
    'default': dj_database_url.config(
        default=f'sqlite:///{BASE_DIR / "db.sqlite3"}',
        conn_max_age=600,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

# SMS / OTP settings
SMS_API_URL = os.environ.get('SMS_API_URL', '')
SMS_USER = os.environ.get('SMS_USER', '')
SMS_PWD = os.environ.get('SMS_PWD', '')
SMS_SENDER = os.environ.get('SMS_SENDER', '')
SMS_LANGUAGE = os.environ.get('SMS_LANGUAGE', 'English')
OTP_LENGTH = int(os.environ.get('OTP_LENGTH', '6'))
OTP_EXPIRY_HOURS = int(os.environ.get('OTP_EXPIRY_HOURS', '12'))
OTP_EXPIRY_MINUTES = int(os.environ.get('OTP_EXPIRY_MINUTES', str(OTP_EXPIRY_HOURS * 60)))
OTP_MAX_ATTEMPTS = int(os.environ.get('OTP_MAX_ATTEMPTS', '5'))

# Selcom / Wallet settings
# Base URL may be given with or without the trailing /v1; the client handles both.
# The values below are defaults supplied for this vendor; environment variables
# still take precedence when set in .env / Docker.
SELCOM_BASE_URL = os.environ.get('SELCOM_BASE_URL', 'https://apigw.selcommobile.com/v1')
SELCOM_API_KEY = os.environ.get('SELCOM_API_KEY', 'SW00268841-403deaaa6f51f5237d24b8d5e043d1de')
SELCOM_API_SECRET = os.environ.get('SELCOM_API_SECRET', 'wuFpb9-9QevVv-XVRdiA-1xL4QB-pvC8JN-hsLcNF')
SELCOM_VENDOR = os.environ.get('SELCOM_VENDOR', 'SW00268841')
SELCOM_PIN = os.environ.get('SELCOM_PIN', '')
# Checkout (wallet top-up) endpoints - preferred by Selcom
SELCOM_CREATE_ORDER_PATH = os.environ.get('SELCOM_CREATE_ORDER_PATH', '/v1/checkout/create-order-minimal')
SELCOM_WALLET_PAYMENT_PATH = os.environ.get('SELCOM_WALLET_PAYMENT_PATH', '/v1/checkout/wallet-payment')
SELCOM_ORDER_STATUS_PATH = os.environ.get('SELCOM_ORDER_STATUS_PATH', '/v1/checkout/order-status')
# Legacy / other endpoints
SELCOM_COLLECTION_PATH = os.environ.get('SELCOM_COLLECTION_PATH', '/v1/wallet/pushussd')
SELCOM_COLLECTION_UTILITYREF = os.environ.get('SELCOM_COLLECTION_UTILITYREF', 'BUS_TICKET_FEE')
SELCOM_C2B_QUERY_PATH = os.environ.get('SELCOM_C2B_QUERY_PATH', '/v1/c2b/query-status')
SELCOM_CASHIN_PATH = os.environ.get('SELCOM_CASHIN_PATH', '/v1/walletcashin/process')
SELCOM_CASHIN_UTILITYCODE = os.environ.get('SELCOM_CASHIN_UTILITYCODE', 'CASHIN')
SELCOM_TIMEOUT = int(os.environ.get('SELCOM_TIMEOUT', '30'))
AGENT_TICKET_FEE = os.environ.get('AGENT_TICKET_FEE', '400.00')

from datetime import timedelta  # noqa: E402

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=3),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'UPDATE_LAST_LOGIN': True,
}

SPECTACULAR_SETTINGS = {
    'TITLE': 'Bus Ticket API',
    'DESCRIPTION': 'API for bus ticket booking system',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'ENUM_NAME_OVERRIDES': {
        'BookingStatusEnum': 'accounts.models.Booking.STATUS_CHOICES',
        'WalletTransactionStatusEnum': 'accounts.models.WalletTransaction.STATUS_CHOICES',
    },
}

CORS_ALLOW_ALL_ORIGINS = True
CORS_ALLOW_CREDENTIALS = True

SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False
