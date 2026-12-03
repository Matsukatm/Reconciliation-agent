"""Environment-driven configuration. No secrets are hard-coded; see .env.example."""
import os


def _bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


class Config:
    ENV = os.environ.get("APP_ENV", "development")
    DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg2://recon_app:apppass@localhost:5432/recon")
    MIGRATION_DATABASE_URL = os.environ.get("MIGRATION_DATABASE_URL", "")
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-secret-change-me-0123456789")
    APP_ENCRYPTION_KEY = os.environ.get("APP_ENCRYPTION_KEY", "dev-insecure-encryption-key-change-me")
    REDIS_URL = os.environ.get("REDIS_URL", "")
    COOKIE_SECURE = _bool("COOKIE_SECURE", False)
    ACCESS_TTL_MIN = _int("ACCESS_TTL_MIN", 15)
    REFRESH_TTL_DAYS = _int("REFRESH_TTL_DAYS", 7)
    MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 10)
    MAX_IMPORT_ROWS = _int("MAX_IMPORT_ROWS", 100000)
    UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "/tmp/recon_uploads")
    PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:5000")
    # AI (F13)
    AI_ENABLED = _bool("AI_ENABLED", False)
    OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
    OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    AI_TIMEOUT_S = _int("AI_TIMEOUT_S", 20)
    AI_DAILY_CAP_MICRO_USD = _int("AI_DAILY_CAP_MICRO_USD", 1_000_000)  # per tenant/day (1 USD)
    AI_GLOBAL_DAILY_CAP_MICRO_USD = _int("AI_GLOBAL_DAILY_CAP_MICRO_USD", 10_000_000)
    AI_PRICE_IN_MICRO_PER_1K = _int("AI_PRICE_IN_MICRO_PER_1K", 150)
    AI_PRICE_OUT_MICRO_PER_1K = _int("AI_PRICE_OUT_MICRO_PER_1K", 600)
    # SMTP (F16/F18)
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_FROM = os.environ.get("SMTP_FROM", "reconciliation@example.com")
    SMTP_TLS = _bool("SMTP_TLS", True)
    # WhatsApp Cloud API
    WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
    WHATSAPP_PHONE_ID = os.environ.get("WHATSAPP_PHONE_ID", "")
    WHATSAPP_TEMPLATE = os.environ.get("WHATSAPP_TEMPLATE", "")
    WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v19.0")
    # Webhooks / SSRF
    ALLOW_INSECURE_WEBHOOKS = _bool("ALLOW_INSECURE_WEBHOOKS", False)
    ALLOW_PRIVATE_WEBHOOK_TARGETS = _bool("ALLOW_PRIVATE_WEBHOOK_TARGETS", False)  # dev only
    # Daraja
    DARAJA_TRUSTED_PROXY = _bool("DARAJA_TRUSTED_PROXY", False)
    # Celery
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", os.environ.get("REDIS_URL", "") or "redis://localhost:6379/0")
    CELERY_EAGER = _bool("CELERY_EAGER", False)
    # CORS
    ALLOWED_ORIGINS = [o for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000").split(",") if o]
    # Signup / limits
    ALLOW_SELF_SIGNUP = _bool("ALLOW_SELF_SIGNUP", True)
    RATELIMIT_ENABLED = _bool("RATELIMIT_ENABLED", True)

    @classmethod
    def validate(cls):
        if cls.ENV == "production":
            if "dev-insecure" in cls.SECRET_KEY or len(cls.SECRET_KEY) < 32:
                raise RuntimeError("SECRET_KEY must be set to a strong value (>=32 chars) in production")
            if "dev-insecure" in cls.APP_ENCRYPTION_KEY:
                raise RuntimeError("APP_ENCRYPTION_KEY must be set in production")
            if not cls.COOKIE_SECURE:
                raise RuntimeError("COOKIE_SECURE must be true in production")
