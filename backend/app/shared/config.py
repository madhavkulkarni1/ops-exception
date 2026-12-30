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

    default_tenant_id: str = "tenant_default"
    max_upload_bytes: int = 5 * 1024 * 1024
    auto_approve_cap: Decimal = Decimal("5000.00")
    amount_drift_tolerance_pct: Decimal = Decimal("5.00")
    bank_fingerprint_salt: str = "ops_exception_dev_salt"
    graph_recursion_limit: int = 12

    # Optional local advisory investigation model.
    investigation_model_provider: str | None = None
    investigation_model_base_url: str | None = None
    investigation_model_name: str | None = None
    investigation_timeout_seconds: float = 10.0
    openai_api_key: SecretStr | None = None
    openai_embedding_model: str = "text-embedding-3-small"
    openai_chat_model: str = "gpt-4.1-mini"
    policy_embedding_model: str = "BAAI/bge-small-en-v1.5"
    policy_embedding_dimensions: int = 384

    # Local Ollama embeddings and authenticated chat proxy.
    # Embeddings use `/api/embed` with the 768-dimensional nomic-embed-text model.
    # Chat uses the narrow authenticated proxy (`POST /v1/chat/completions`).
    ollama_embed_base_url: str = "http://127.0.0.1:11434"
    ollama_embed_model: str = "nomic-embed-text:latest"
    ollama_embed_model_id: str = "0a109f422b47"
    ollama_embed_dimensions: int = 768
    ollama_embed_token: SecretStr | None = None
    ollama_chat_base_url: str = "http://127.0.0.1:11435"
    ollama_chat_model: str = "qwen3.5:4b-fast"
    ollama_chat_token: SecretStr | None = None
    ollama_timeout_seconds: float = 30.0
    ollama_chat_timeout_seconds: float = 90.0

    # General PDF invoice extraction: deterministic first, OCR for scans,
    # optional LLM only for ambiguous/missing fields.
    ocr_enabled: bool = True
    ocr_dpi: int = 200
    ocr_language: str = "eng"
    tesseract_cmd: str | None = None
    invoice_llm_fallback_enabled: bool = True
    invoice_min_text_chars_per_page: int = 40

    # B2B procurement, document storage, three-way matching and monitoring.
    document_storage_dir: Path = (BACKEND_DIR / "documents").resolve()
    bill_number_sequence_start: int = 1001
    po_number_sequence_start: int = 1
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
        "openai_api_key",
        "investigation_model_provider",
        "investigation_model_base_url",
        "investigation_model_name",
        "ollama_embed_token",
        "ollama_chat_token",
        "tesseract_cmd",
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
