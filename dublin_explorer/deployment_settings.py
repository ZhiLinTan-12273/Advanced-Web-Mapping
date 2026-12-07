"""Production settings. Everything environment-specific comes from .env."""
import os

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403


def env_list(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = False

if SECRET_KEY == "dev-only-insecure-key":  # noqa: F405
    raise ImproperlyConfigured("Set SECRET_KEY in .env before running the deployment.")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "static_collected"  # noqa: F405

# Switch on once the site is reached through https:// (tunnel or cloud host).
# Leave False for plain http://localhost:8080, where Secure cookies would not be sent.
if os.environ.get("DJANGO_HTTPS", "False") == "True":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_REDIRECT_EXEMPT = [r"^health/"]  # the container health check speaks plain http
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 3600
