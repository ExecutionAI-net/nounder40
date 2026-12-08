"""
Base settings for the No Under 40 backend.

Environment-driven (python-decouple). Development/production modules override.
"""

from pathlib import Path

from decouple import Csv, config

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# --------------------------------------------------------------------------
# Core
# --------------------------------------------------------------------------
SECRET_KEY = config("DJANGO_SECRET_KEY", default="dev-insecure-change-me")
DEBUG = config("DJANGO_DEBUG", default=True, cast=bool)
ALLOWED_HOSTS = config("DJANGO_ALLOWED_HOSTS", default="*", cast=Csv())

# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------
DJANGO_APPS = [
    # daphne MUST be first, before django.contrib.staticfiles — that's what
    # makes `runserver` Channels-aware (ASGI, serving ws/ + http together) in
    # dev, instead of the plain WSGI dev server. Prod runs daphne explicitly.
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_filters",
    "drf_spectacular",
    "channels",
    "django_celery_beat",
]

LOCAL_APPS = [
    "core",
    "accounts",
    "schools",
    "catalog",
    "students",
    "teachers",
    "bookings",
    "commerce",
    "chat",
    "library",
    "notifications",
    "geography",
    "translations",
    "svolgo",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Matrice ruoli scuola applicata anche alle API (non solo alla nav)
    "core.section_guard.SchoolSectionGuardMiddleware",
    # Matrice ruoli HQ applicata anche alle API (QA report, Alto #5)
    "core.section_guard.HQSectionGuardMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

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

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("POSTGRES_DB", default="danza"),
        "USER": config("POSTGRES_USER", default="danza"),
        "PASSWORD": config("POSTGRES_PASSWORD", default="danza"),
        "HOST": config("POSTGRES_HOST", default="db"),
        "PORT": config("POSTGRES_PORT", default="5432"),
        # CONN_MAX_AGE stays at Django's default of 0 — deliberately.
        #
        # Persistent connections look like the obvious fix for the connection
        # exhaustion seen under load, and they are a trap on this stack. Django
        # closes a persistent connection from the request_finished signal, in
        # whichever thread served the request; under ASGI that is a threadpool
        # thread, and when the pool retires it the connection stays parked in
        # that dead thread's `connections` thread-local with nothing left to
        # close it. Measured with ops/testing/load/conn_leak_check.sh — 300
        # concurrent requests, then wait past the max age:
        #
        #     CONN_MAX_AGE=0   baseline 3 -> 6 connections, no errors
        #     CONN_MAX_AGE=60  exhausted, and STILL exhausted 80s later
        #
        # The real limit is concurrent in-flight requests, each holding one
        # connection, against the server's max_connections. Raise
        # max_connections (400 took the failure rate from 19.6% to 0) or put
        # pgbouncer in front — don't reach for CONN_MAX_AGE here.
    }
}

# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

# The rule shown on every password form is "8+ characters, letters and
# numbers". Niente controllo di somiglianza sul *nome*: una ballerina di nome
# Alina che sceglie "Alina1812" veniva rifiutata senza spiegazione, e
# nome+cifre e' la password che la maggior parte sceglie davvero
# (Carlo, 2026-09-06) — per questo 89e9059 aveva tolto il validatore di Django.
AUTH_PASSWORD_VALIDATORS = [
    # QA R2-M17: senza questo, "qa-r2-student-s2" era una password valida per
    # qa-r2-student-s2@uberip.com. Il validatore di Django avrebbe chiuso anche
    # quel buco, ma insieme avrebbe riaperto il caso "Alina1812": guarda tutti
    # gli attributi, nome compreso. Il nostro guarda solo l'e-mail. Va per primo
    # perche' e' il controllo piu' economico ed emette `password_too_similar`,
    # il codice che la pagina di reset gia' traduce
    # (vedi accounts/views.password_reset_confirm_view).
    {"NAME": "accounts.validators.EmailSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# PBKDF2 stays first (encodes new/reset passwords). The BCrypt hashers let the
# Phase 8 ETL keep Supabase-origin logins working: GoTrue stores plain bcrypt,
# re-encoded as "bcrypt$$2b$..." during the migration (see etl_from_supabase).
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.BCryptPasswordHasher",
]

# --------------------------------------------------------------------------
# DRF + JWT (fleshed out in Phase 2/3)
# --------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_FILTER_BACKENDS": ("django_filters.rest_framework.DjangoFilterBackend",),
    # X-R3-06: a bare JSON scalar body ("just a string", 42, null) reached
    # every hand-rolled `request.data.get(...)` and surfaced as a 500. No
    # endpoint here wants one; the parser turns them away once, for all of
    # them. Arrays still pass -- the attendance endpoints take one by design.
    "DEFAULT_PARSER_CLASSES": (
        "core.parsers.ObjectOrArrayJSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # List endpoints return plain arrays (matching the Supabase .select() shape
    # the frontend consumes). Opt into pagination per-view where a list is large.
    "DEFAULT_PAGINATION_CLASS": None,
    # Decimals (credits, prices) as JSON numbers, not strings — the frontend
    # does arithmetic on them directly.
    "COERCE_DECIMAL_TO_STRING": False,
    # Rate limiting. There was none, and it was exploitable: login took 30 wrong
    # passwords without complaint, password-reset answered 20 requests in half a
    # second. The named scopes below are the real fix and are applied per view in
    # accounts/throttling.py; anon/user are a backstop for everything else, set
    # high enough that ordinary use (a school dashboard fires six requests per
    # page) never reaches them.
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": config("THROTTLE_ANON", default="300/min"),
        "user": config("THROTTLE_USER", default="1000/min"),
        "login": config("THROTTLE_LOGIN", default="10/min"),
        "register": config("THROTTLE_REGISTER", default="5/hour"),
        "password_reset": config("THROTTLE_PASSWORD_RESET", default="5/hour"),
    },
    # nginx is the only hop in front of Django and sets X-Forwarded-For (both
    # compose files). Without this DRF keys every throttle on nginx's own IP, so
    # a single attacker would lock out every user on the platform.
    "NUM_PROXIES": config("NUM_PROXIES", default=1, cast=int),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "No Under 40 API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# --------------------------------------------------------------------------
# JWT (Bearer, dreemli-style — access in memory, refresh rotated + blacklisted)
# --------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=config("JWT_ACCESS_MINUTES", default=60, cast=int)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=config("JWT_REFRESH_DAYS", default=30, cast=int)),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

# --------------------------------------------------------------------------
# Google OAuth (id_token verified server-side; no allauth flow needed)
# --------------------------------------------------------------------------
GOOGLE_OAUTH2_CLIENT_ID = config("GOOGLE_OAUTH2_CLIENT_ID", default="").strip()

# --------------------------------------------------------------------------
# Stripe Connect (Phase 6)
# --------------------------------------------------------------------------
STRIPE_SECRET_KEY = config("STRIPE_SECRET_KEY", default="")
STRIPE_WEBHOOK_SECRET = config("STRIPE_WEBHOOK_SECRET", default="")
# Second signing secret, for the "Connected accounts" event destination.
# Charges are destination charges (transfer_data + application_fee), so every
# money event fires on the platform account and is signed with the secret
# above; account.updated is the one event that fires on the school's own
# connected account, which Stripe only delivers to a separate destination
# with its own secret. Empty means that destination is not configured.
STRIPE_CONNECT_WEBHOOK_SECRET = config("STRIPE_CONNECT_WEBHOOK_SECRET", default="")

# --------------------------------------------------------------------------
# ZeptoMail (Phase 6)
# --------------------------------------------------------------------------
ZEPTO_MAIL_TOKEN = config("ZEPTO_MAIL_TOKEN", default="")
ZEPTO_MAIL_FROM = config("ZEPTO_MAIL_FROM", default="")
ZEPTO_MAIL_FROM_NAME = config("ZEPTO_MAIL_FROM_NAME", default="No Under 40")

# --------------------------------------------------------------------------
# Anthropic API (HQ translations auto-fill, package/email-template auto-translate)
# --------------------------------------------------------------------------
ANTHROPIC_API_KEY = config("ANTHROPIC_API_KEY", default="")

# --------------------------------------------------------------------------
# Svolgo CRM (one-way mirror of this platform's records into the office's
# Frappe-based CRM — svolgo/README.md). Nothing leaves this backend unless
# SVOLGO_SYNC_ENABLED is true AND the three credentials are set: a deploy that
# carries the code but not the switch does nothing.
# --------------------------------------------------------------------------
SVOLGO_BASE_URL = config("SVOLGO_BASE_URL", default="").rstrip("/")
SVOLGO_API_KEY = config("SVOLGO_API_KEY", default="")
SVOLGO_API_SECRET = config("SVOLGO_API_SECRET", default="")
SVOLGO_SYNC_ENABLED = config("SVOLGO_SYNC_ENABLED", default=False, cast=bool)
# The office writes Date & Time values in its own time zone, not UTC.
SVOLGO_TIMEZONE = config("SVOLGO_TIMEZONE", default="Europe/Rome")

# --------------------------------------------------------------------------
# Channels (Realtime — consumers land in Phase 5)
# --------------------------------------------------------------------------
REDIS_URL = config("REDIS_URL", default="redis://redis:6379/0")

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    }
}

# --------------------------------------------------------------------------
# Cache (Redis)
# --------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    }
}

# --------------------------------------------------------------------------
# Celery (tasks + beat cron — Phase 6)
# --------------------------------------------------------------------------
CELERY_BROKER_URL = config("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default=REDIS_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "UTC"

# --------------------------------------------------------------------------
# Frontend (for building links inside transactional emails — password reset)
# --------------------------------------------------------------------------
FRONTEND_URL = config("NEXT_PUBLIC_APP_URL", default="http://localhost")

# --------------------------------------------------------------------------
# CORS
# --------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = config(
    "CORS_ALLOWED_ORIGINS",
    default="http://localhost:3000,http://localhost",
    cast=Csv(),
)
CORS_ALLOW_CREDENTIALS = True

# --------------------------------------------------------------------------
# i18n / tz
# --------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --------------------------------------------------------------------------
# Static & media
# --------------------------------------------------------------------------
# Prefixed so Django admin static never collides with Next.js's own /_next/static.
STATIC_URL = "/django-static/"
STATIC_ROOT = config("STATIC_ROOT", default="/var/www/static")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # Non-manifest in dev: collectstatic stays forgiving. Prod can opt into the
    # manifest (hashed) variant later.
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
MEDIA_URL = "/media/"
MEDIA_ROOT = config("MEDIA_ROOT", default="/var/www/media")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --------------------------------------------------------------------------
# Sentry (error tracking) — SENTRY_DSN is only set in deployed environments
# (develop/main on EC2); left empty locally, so init() never runs there.
# --------------------------------------------------------------------------
SENTRY_DSN = config("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=config("SENTRY_ENVIRONMENT", default="development"),
    )
