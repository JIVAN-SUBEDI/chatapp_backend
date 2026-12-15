"""
Django settings for backend project.
"""

from pathlib import Path
from corsheaders.defaults import default_headers
from dotenv import load_dotenv
import os
from datetime import timedelta

# =========================
# BASE DIR + ENV
# =========================

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env file from same folder as manage.py
load_dotenv(BASE_DIR / ".env")

# =========================
# SECURITY
# =========================

SECRET_KEY = os.getenv(
    "SECRET_KEY",
    "django-insecure-m_7@wsv7@k6!rva-ieibzii6dmb#*o@43yiaiz$#-gabbv##h)",
)

DEBUG = os.getenv("DEBUG", "true").lower() == "true"

ALLOWED_HOSTS = ["*"]

# =========================
# APPS
# =========================

INSTALLED_APPS = [
    "daphne",

    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    # Third party apps
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt",
    "channels",

    # Local apps
    "accounts",
    "chats",
]

# =========================
# MIDDLEWARE
# =========================

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",

    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# =========================
# URLS / ASGI / WSGI
# =========================

ROOT_URLCONF = "backend.urls"

ASGI_APPLICATION = "backend.asgi.application"

WSGI_APPLICATION = "backend.wsgi.application"

# =========================
# TEMPLATES
# =========================

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# =========================
# USER MODEL
# =========================

AUTH_USER_MODEL = "accounts.User"

# =========================
# DATABASE
# =========================

# False = the db.sqlite3 file, True = Postgres.
# Turn on only after the data has been moved, then restart.
USE_POSTGRES = True

if USE_POSTGRES:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "hiddenly",
            "USER": "hiddenly",
            "PASSWORD": "justfuckoff",
            "HOST": "127.0.0.1",
            "PORT": "5432",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
            "OPTIONS": {
                # SQLite allows one writer at a time. Without these, two requests
                # writing together fail with "database is locked".
                "timeout": 20,                      # seconds to wait for our turn
                # Queue at the start of a transaction. By default SQLite queues at
                # the first write, and if we already read something it fails at
                # once, ignoring the timeout.
                "transaction_mode": "IMMEDIATE",
                # WAL: readers don't block the writer. Needs a local disk.
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            },
        }
    }

# =========================
# REST FRAMEWORK
# =========================

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
}

SIMPLE_JWT = {
    # Access token valid for 1 day
    "ACCESS_TOKEN_LIFETIME": timedelta(days=1),

    # Refresh token valid for 1 month (30 days)
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),

    # Optional but recommended
    "ROTATE_REFRESH_TOKENS": False,
    "BLACKLIST_AFTER_ROTATION": False,

    "UPDATE_LAST_LOGIN": True,

    "ALGORITHM": "HS256",
    "SIGNING_KEY": SECRET_KEY,

    "AUTH_HEADER_TYPES": ("Bearer",),
}
# =========================
# CORS
# =========================
DEV_BYPASS_PHONE = "+9779800000000"
DEV_FIXED_OTP = "123456"
CORS_ALLOW_ALL_ORIGINS = True

CORS_ALLOW_HEADERS = list(default_headers) + [
    "authorization",
]

# =========================
# CSRF
# =========================

# For local API/mobile testing, this can stay commented.
# Add trusted origins only when using browser frontend with CSRF/session auth.
#
# CSRF_TRUSTED_ORIGINS = [
#     "http://localhost:8080",
#     "http://192.168.1.64:8080",
#     "http://127.0.0.1:3000",
#     "http://localhost:5173",
#     "http://127.0.0.1:5173",
# ]

# =========================
# PASSWORD VALIDATION
# =========================
LIVEKIT_URL='wss://hiddenly-4enguym9.livekit.cloud'
LIVEKIT_API_KEY='APIMtWwFYnwd6Us'
LIVEKIT_API_SECRET='EMufMYCINVL5FFs8qdfp6O1ZFU8eYmgBXVAAnO4jj3DA'
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# =========================
# CHANNELS
# =========================

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [
                os.getenv(
                    "REDIS_URL",
                    "redis://127.0.0.1:6379/0",
                )
            ],
            # Messages waiting for one socket. The default (100) overflows when
            # people send fast, and the app silently misses messages.
            "capacity": 1500,
        },
    },
}
# =========================
# MEDIA
# =========================

MEDIA_URL = "/media/"
# Full links (photos in pushes, socket messages) start with this.
PUBLIC_BASE_URL = "https://hiddenly.org"
MEDIA_ROOT = BASE_DIR / "media"

# =========================
# STATIC
# =========================

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# This avoids staticfiles.W004 warning if static folder does not exist.
STATICFILES_DIRS = []

STATIC_DIR = BASE_DIR / "static"
if STATIC_DIR.exists():
    STATICFILES_DIRS.append(STATIC_DIR)

# =========================
# INTERNATIONALIZATION
# =========================

LANGUAGE_CODE = "en-us"

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True

# =========================
# DEFAULT AUTO FIELD
# =========================

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# =========================
# FIREBASE
# =========================

FIREBASE_CREDENTIALS = BASE_DIR / "chats/firebase_chat.json"

# =========================
# APPLE VOIP PUSH (iPhone call ringing)
# =========================

# The .p8 file is a secret: copy it to the server by hand, never commit it.
APNS_KEY_ID = os.getenv("APNS_KEY_ID", "UP862PDRX8")
APNS_TEAM_ID = os.getenv("APNS_TEAM_ID", "S63RJ2SBPM")
APNS_BUNDLE_ID = os.getenv("APNS_BUNDLE_ID", "com.johnworkspace.hiddenly")
APNS_KEY_PATH = os.getenv(
    "APNS_KEY_PATH", str(BASE_DIR / f"chats/AuthKey_{APNS_KEY_ID}.p8")
)

# =========================
# TWILIO
# =========================

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_VERIFY_SERVICE_SID = os.getenv("TWILIO_VERIFY_SERVICE_SID", "").strip()

# Default false is safer.
# If credentials are missing, API will not break; OTP prints in terminal.
TWILIO_ENABLE_SMS = os.getenv("TWILIO_ENABLE_SMS", "false").lower() == "true"