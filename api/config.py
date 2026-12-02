from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_AUTH_SECRET = globals().get("_DEFAULT_AUTH_SECRET") or secrets.token_hex(32)


def _resolve_db_path(raw_value: str | None) -> Path:
    raw = (raw_value or "").strip() or "data/simulador.db"
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate


def _parse_positive_int(raw_value: str | None, default: int, *, minimum: int = 1, name: str) -> int:
    raw = (raw_value or "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        logger.warning("Valor inválido para %s (%r); usando valor por defecto %d.", name, raw_value, default)
        return default
    if parsed < minimum:
        logger.warning("Valor fuera de rango para %s (%d < %d); usando valor por defecto %d.", name, parsed, minimum, default)
        return default
    return parsed


@dataclass(frozen=True)
class Settings:
    database_path: Path
    auth_secret: str
    session_ttl_hours: int
    report_price_cents: int
    report_currency: str
    stripe_secret_key: str
    stripe_webhook_secret: str
    stripe_api_base: str
    app_base_url: str
    groq_api_key: str
    llm_api_key: str
    llm_base_url: str
    llm_model: str

    @property
    def stripe_configured(self) -> bool:
        return bool(self.stripe_secret_key)


def get_settings() -> Settings:
    """Lee la configuración desde os.environ en cada invocación (testable con monkeypatch)."""
    db_raw = os.getenv("DATABASE_PATH") or os.getenv("SIMULADOR_DB_PATH")
    auth_secret = os.getenv("AUTH_SECRET", "").strip() or _DEFAULT_AUTH_SECRET
    session_ttl_hours = _parse_positive_int(
        os.getenv("SESSION_TTL_HOURS"),
        168,
        minimum=1,
        name="SESSION_TTL_HOURS",
    )
    report_price_cents = _parse_positive_int(
        os.getenv("REPORT_PRICE_CENTS"),
        1900,
        minimum=1,
        name="REPORT_PRICE_CENTS",
    )
    report_currency = (os.getenv("REPORT_CURRENCY", "eur").strip().lower() or "eur")
    stripe_secret_key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    stripe_webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    stripe_api_base = (
        os.getenv("STRIPE_API_BASE", "https://api.stripe.com").strip().rstrip("/")
        or "https://api.stripe.com"
    )
    app_base_url = (
        os.getenv("APP_BASE_URL", "http://localhost:8000").strip().rstrip("/")
        or "http://localhost:8000"
    )
    groq_api_key = os.getenv("GROQ_API_KEY", "").strip()
    llm_api_key = os.getenv("LLM_API_KEY", "").strip()
    llm_base_url = (
        os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")
        or "https://api.groq.com/openai/v1"
    )
    llm_model = (
        os.getenv("LLM_MODEL", "llama-3.3-70b-versatile").strip()
        or "llama-3.3-70b-versatile"
    )

    return Settings(
        database_path=_resolve_db_path(db_raw),
        auth_secret=auth_secret,
        session_ttl_hours=session_ttl_hours,
        report_price_cents=report_price_cents,
        report_currency=report_currency,
        stripe_secret_key=stripe_secret_key,
        stripe_webhook_secret=stripe_webhook_secret,
        stripe_api_base=stripe_api_base,
        app_base_url=app_base_url,
        groq_api_key=groq_api_key,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
    )


def reload_settings() -> Settings:
    """Alias explícito para recargar la configuración desde variables de entorno."""
    return get_settings()
