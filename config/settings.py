"""
Club Event Portal - settings.

Every value that differs between your laptop and the real server is read
from environment variables (see .env.example). Nothing here needs editing
for a normal installation.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(path):
    """Read KEY=VALUE lines from a .env file (real environment variables win)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


_load_env_file(BASE_DIR / ".env")


def env(name, default=None):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    return str(env(name, str(default))).strip().lower() in {"1", "true", "yes", "on"}


def env_int(name, default):
    try:
        return int(env(name, default))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- core
DEBUG = env_bool("DEBUG", False)
_DEV_KEY = "dev-only-change-me-in-production"
SECRET_KEY = env("SECRET_KEY") or _DEV_KEY
if not DEBUG and SECRET_KEY in {_DEV_KEY, "CHANGE-ME"}:
    # These values are public, so anyone could forge a login with them.
    raise ImproperlyConfigured(
        "SECRET_KEY is not set. Put a long random value in .env; generate one with: "
        'python3 -c "import secrets; print(secrets.token_urlsafe(50))" '
        "(Only trying the portal on your own computer? Set DEBUG=1 instead.)"
    )
ALLOWED_HOSTS = [h.strip() for h in env("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "events",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "events.passwords.TemporaryPasswordMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "events.context_processors.portal",
            ],
        },
    },
]

# ---------------------------------------------------------------- database
# PostgreSQL when POSTGRES_DB is set (Docker / production), SQLite otherwise.
if env("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("POSTGRES_DB"),
            "USER": env("POSTGRES_USER", "portal"),
            "PASSWORD": env("POSTGRES_PASSWORD", ""),
            "HOST": env("POSTGRES_HOST", "db"),
            "PORT": env("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    _data = Path(env("DATA_DIR", BASE_DIR / "data"))
    _data.mkdir(parents=True, exist_ok=True)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": _data / "db.sqlite3",
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

# After this many wrong passwords for one username from one address, further
# attempts from there are refused for LOGIN_LOCK_MINUTES (0 attempts = off).
LOGIN_MAX_FAILURES = env_int("LOGIN_MAX_FAILURES", 5)
LOGIN_LOCK_MINUTES = env_int("LOGIN_LOCK_MINUTES", 15)

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# ---------------------------------------------------------------- locale
LANGUAGE_CODE = "en-in"
TIME_ZONE = env("TIME_ZONE", "Asia/Kolkata")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------- files
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

# Uploaded files are NOT public. They are served only through a login- and
# permission-checked view (events.views.protected_file).
MEDIA_ROOT = Path(env("MEDIA_ROOT", Path(env("DATA_DIR", BASE_DIR / "data")) / "media"))
MEDIA_URL = "/files/"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 60 * 1024 * 1024
MAX_UPLOAD_MB = env_int("MAX_UPLOAD_MB", 15)

# ---------------------------------------------------------------- email
# Default prints emails to the console. Set EMAIL_HOST etc. to send real mail
# (for example through the institution's existing Google Workspace account).
if env("EMAIL_HOST"):
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env("EMAIL_HOST")
    EMAIL_PORT = env_int("EMAIL_PORT", 587)
    EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
# Give up on an unresponsive mail server after this many seconds.
EMAIL_TIMEOUT = env_int("EMAIL_TIMEOUT", 10)
# Send workflow emails in a background thread so pages never wait for them.
# Off by default because some hosts (PythonAnywhere) do not run threads;
# docker-compose.yml turns it on.
EMAIL_BACKGROUND = env_bool("EMAIL_BACKGROUND", False)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "Club Event Portal <no-reply@localhost>")
SWO_NOTIFY_EMAILS = [e.strip() for e in env("SWO_NOTIFY_EMAILS", "").split(",") if e.strip()]

# ---------------------------------------------------------------- security
if not DEBUG:
    SESSION_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
    CSRF_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14

# ---------------------------------------------------------------- portal rules
PORTAL = {
    # Name shown in the header, browser tab and installed app.
    "SITE_NAME": env("SITE_NAME", "Club Event Portal"),
    "SHORT_NAME": env("SITE_SHORT_NAME", "Clubs"),
    "OFFICE_NAME": env("OFFICE_NAME", "Student Welfare Office"),
    # Public address of the portal, used for links inside emails.
    "SITE_URL": env("SITE_URL", "http://localhost:8000").rstrip("/"),
    # A proposal must be submitted at least this many days before the event (0 = off).
    "MIN_LEAD_DAYS": env_int("MIN_LEAD_DAYS", 10),
    # The club must upload its report within this many days after the event ends.
    "REPORT_DUE_DAYS": env_int("REPORT_DUE_DAYS", 7),
    # Office target for deciding on a proposal (used for reminders and highlighting).
    "DECISION_DAYS": env_int("DECISION_DAYS", 3),
    # Block new proposals from a club that has an overdue report.
    "BLOCK_ON_OVERDUE_REPORT": env_bool("BLOCK_ON_OVERDUE_REPORT", True),
    # Minimum and maximum photos in a report.
    "MIN_REPORT_PHOTOS": env_int("MIN_REPORT_PHOTOS", 3),
    "MAX_REPORT_PHOTOS": env_int("MAX_REPORT_PHOTOS", 12),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}
