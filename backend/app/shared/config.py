from decimal import Decimal
from pathlib import Path
import re
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_SQLITE_PATH = (BACKEND_DIR / "opsexception_dev.db").resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        extra="forbid",
    )

    app_name: str = "OpsException Agent"
    environment: str = "development"
    database_url: str = f"sqlite+aiosqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"
    default_tenant_id: str = "tenant_default"
    max_upload_bytes: int = 5 * 1024 * 1024
    auto_approve_cap: Decimal = Decimal("5000.00")
    amount_drift_tolerance_pct: Decimal = Decimal("5.00")
    bank_fingerprint_salt: str = "ops_exception_dev_salt"
    graph_recursion_limit: int = 12


settings = Settings()

_PATH_PATTERN = re.compile(r"([A-Za-z]:\\[^\s'\"]+|/(?:home|Users|var|tmp|opt|etc)/[^\s'\"]+)")
_SECRET_PATTERN = re.compile(
    r"(?i)(api_key|secret|token|password|account_number|iban|routing_number)\s*[:=]\s*[^\s,;]+"
)


def redact_text(value: str | None) -> str:
    if not value:
        return ""
    cleaned = _PATH_PATTERN.sub("[REDACTED_PATH]", value)
    cleaned = _SECRET_PATTERN.sub(r"\1=[REDACTED]", cleaned)
    return cleaned