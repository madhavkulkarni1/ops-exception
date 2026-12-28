import re
from decimal import Decimal
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_SQLITE_PATH = (BACKEND_DIR / "opsexception_dev.db").resolve()
DEFAULT_CHECKPOINT_SQLITE_PATH = (BACKEND_DIR / "opsexception_checkpoints.db").resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        extra="forbid",
    )

    app_name: str = "OpsException Agent"
    environment: str = "development"
    # SQLite stays the default for local development and tests.
    # Docker and production use a PostgreSQL URL such as
    # postgresql+asyncpg://user:password@postgres:5432/opsex.
    database_url: str = f"sqlite+aiosqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_pool_timeout_seconds: int = 30
    database_pool_recycle_seconds: int = 1800
    database_echo: bool = False
    # create_all() is only used for local SQLite development. PostgreSQL schema
    # changes are managed by Alembic migrations.
    auto_create_schema: bool = True
    # Enable SQLite PRAGMA foreign_keys=ON for connections built via build_engine.
    # Defaults to False so production behavior is unchanged; tests set
    # SQLITE_FOREIGN_KEYS=1 to enforce referential integrity.
    sqlite_foreign_keys: bool = False

    default_tenant_id: str = "tenant_default"
    max_upload_bytes: int = 5 * 1024 * 1024
    auto_approve_cap: Decimal = Decimal("5000.00")
    amount_drift_tolerance_pct: Decimal = Decimal("5.00")
    bank_fingerprint_salt: str = "ops_exception_dev_salt"
    graph_recursion_limit: int = 12
    policy_embedding_provider: str = "fastembed"
    policy_embedding_model: str = "BAAI/bge-small-en-v1.5"
    policy_embedding_dimensions: int = 384
    policy_embedding_base_url: str | None = None
    policy_embedding_api_key: SecretStr | None = None
    policy_embedding_timeout_seconds: float = 90.0
    # Relevance thresholds keep low-confidence matches out of evidence bundles.
    policy_min_semantic_score: float = 0.35
    policy_min_lexical_score: float = 0.01

    # Optional local advisory investigation model (e.g. Ollama OpenAI-compatible
    # endpoint). No provider is configured by default, so the deterministic
    # investigation behavior is retained without external API credits.
    investigation_model_provider: str | None = None
    investigation_model_base_url: str | None = None
    investigation_model_name: str | None = None
    investigation_model_api_key: SecretStr | None = None
    investigation_timeout_seconds: float = 60.0

    # B2B procurement, document storage, three-way matching and monitoring.
    document_storage_dir: Path = (BACKEND_DIR / "documents").resolve()
    bill_number_sequence_start: int = 1001
    match_qty_tolerance: Decimal = Decimal("0.000")
    match_price_tolerance: Decimal = Decimal("0.01")
    match_tax_rate_tolerance: Decimal = Decimal("0.001")
    match_amount_tolerance: Decimal = Decimal("0.01")
    exception_sla_hours: int = 48
    approval_sla_hours: int = 24

    # LangGraph checkpoint storage. When checkpoint_database_url is unset,
    # PostgreSQL checkpoint storage uses the same PostgreSQL server as
    # database_url. SQLite database_url keeps the SQLite checkpoint file.
    checkpoint_database_url: str | None = None
    checkpoint_sqlite_path: str = str(DEFAULT_CHECKPOINT_SQLITE_PATH)
    checkpoint_pool_min_size: int = 1
    checkpoint_pool_max_size: int = 5

    # Authentication and session settings. Set real values through the environment
    # or backend/.env. No secret has a fixed production default.
    session_secret_key: SecretStr = SecretStr("")
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    cookie_secure: bool = False
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: SecretStr | None = None

    @field_validator(
        "bootstrap_admin_email",
        "bootstrap_admin_password",
        "checkpoint_database_url",
        "investigation_model_provider",
        "investigation_model_base_url",
        "investigation_model_name",
        "investigation_model_api_key",
        "policy_embedding_base_url",
        "policy_embedding_api_key",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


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
