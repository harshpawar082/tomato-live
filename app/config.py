"""All settings come from environment variables, so no secret ever lives in the code."""

import os


def read_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    if value.strip().lower() in ("1", "true", "yes", "on"):
        return True
    return False


class Settings:
    def __init__(self):
        self.database_url = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/tomato")
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")

        # Used to sign login tokens (JWT). Must be a long random string in production.
        self.jwt_secret = os.getenv("JWT_SECRET", "dev-only-secret-change-me-in-production")
        self.jwt_expiry_hours = int(os.getenv("JWT_EXPIRY_HOURS", "24"))

        # Shared secret between us and the payment provider. The evaluators sign with
        # whsec_aiopen_r2_test, so the deployment must set exactly that value.
        self.payment_webhook_secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "")
        # A signed webhook older than this many seconds is treated as a replay.
        self.webhook_tolerance_seconds = int(os.getenv("WEBHOOK_TOLERANCE_SECONDS", "300"))

        # The /api/eval/* test hooks only exist when this flag is on.
        self.eval_hooks_enabled = read_bool("EVAL_HOOKS_ENABLED", False)

        # Dispatch: how long a rider has to answer, and how far we look for riders.
        self.offer_timeout_seconds = float(os.getenv("OFFER_TIMEOUT_SECONDS", "30"))
        self.dispatch_radius_km = float(os.getenv("DISPATCH_RADIUS_KM", "10"))
        # Stop offering an order that found no rider for this long. It stays READY and is
        # listed under /api/ops/delays, so a person can decide. Old orders never block riders.
        self.dispatch_give_up_minutes = float(os.getenv("DISPATCH_GIVE_UP_MINUTES", "10"))
        # Token bucket limits, see app/rate_limit.py.
        self.rate_limit_enabled = read_bool("RATE_LIMIT_ENABLED", True)
        # Background jobs run inside the API process. The tests start them by hand.
        self.background_jobs_enabled = read_bool("BACKGROUND_JOBS_ENABLED", True)

        # AI support: any OpenAI-compatible API. Without a key, answers come from plain rules.
        self.llm_api_key = os.getenv("LLM_API_KEY", "").strip()
        self.llm_base_url = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
        self.llm_model = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
        # Tried when the first model is overloaded. Leave empty to have no second model.
        self.llm_fallback_model = os.getenv("LLM_FALLBACK_MODEL", "gemini-3.1-flash-lite").strip()
        # How long the model "thinks" before answering. Our questions are simple, so low is
        # enough and much faster. Leave empty for a provider that does not know this setting.
        self.llm_reasoning_effort = os.getenv("LLM_REASONING_EFFORT", "low").strip()
        # Limit for one whole support answer, all rounds together. After that we use the rules.
        self.llm_timeout_seconds = float(os.getenv("LLM_TIMEOUT_SECONDS", "20"))

        # Optional admin account created at startup.
        self.admin_email = os.getenv("ADMIN_EMAIL", "")
        self.admin_password = os.getenv("ADMIN_PASSWORD", "")


settings = Settings()
