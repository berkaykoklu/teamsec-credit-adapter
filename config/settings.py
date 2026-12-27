"""Django settings. Every secret comes from the environment."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"set the environment variable {name}")
    return value


SECRET_KEY = env("DJANGO_SECRET_KEY")
JWT_SECRET = env("JWT_SECRET")
JWT_TTL_SECONDS = int(env("JWT_TTL_SECONDS", "3600"))
if len(JWT_SECRET) < 32:
    raise ImproperlyConfigured("JWT_SECRET must have 32 characters or more")
DEBUG = env("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "rest_framework",
    "adapter",
    "api",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "api.middleware.content_security_policy",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}]

_db = {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": env("DB_NAME", "teamsec"),
    "HOST": env("DB_HOST", "localhost"),
    "PORT": env("DB_PORT", "5432"),
}
DATABASES = {
    # The application role. It is not the table owner, so row-level security applies to it.
    "default": _db | {"USER": "teamsec_app", "PASSWORD": env("DB_APP_PASSWORD"), "CONN_MAX_AGE": 60},
    # Only for migrations and for the admin commands: `manage.py migrate --database owner`.
    "owner": _db | {"USER": "teamsec_owner", "PASSWORD": env("DB_OWNER_PASSWORD", "")},
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.auth.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    # Number of trusted proxies. With 0, a client cannot hide behind a false X-Forwarded-For.
    "NUM_PROXIES": int(env("NUM_PROXIES", "0")),
    "DEFAULT_THROTTLE_RATES": {"login": env("LOGIN_RATE", "10/min")},
}

BANK_URL = env("BANK_URL", "http://localhost:9000")
# BANK001=key1,BANK002=key2
BANK_API_KEYS = dict(p.split("=", 1) for p in env("BANK_API_KEYS", "").split(",") if p)
# Unit of rates that have no unit in the text: BANK001=percent,BANK002=fraction.
# A bank that is not in the list: the unit comes from the column, and a mixed column is an error.
PLAIN_RATE_IS_PERCENT = {
    bank: {"percent": True, "fraction": False}[unit]
    for bank, unit in (p.split("=", 1) for p in env("BANK_RATE_UNITS", "").split(",") if p)
}
# Temporary files of a sync. They need free space on the disk, not memory.
WORK_DIR = env("WORK_DIR", "") or None
ISSUE_SAMPLE_CAP = int(env("ISSUE_SAMPLE_CAP", "100"))

# Optional LLM mapping. Without a key the feature is off and unknown values stay UNKNOWN.
# If both keys are set, Anthropic is used.
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = env("OPENAI_API_KEY", "")
LLM_MODEL = env("LLM_MODEL", "") or ("claude-haiku-5-5" if ANTHROPIC_API_KEY else "gpt-6-luna")
LLM_MAX_VALUES_PER_RUN = 20

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
LANGUAGE_CODE = "tr"
TIME_ZONE = "Europe/Istanbul"
USE_TZ = True
SECURE_CONTENT_TYPE_NOSNIFF = True
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"adapter": {"handlers": ["console"], "level": "INFO"}},
}
