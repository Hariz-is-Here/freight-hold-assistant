import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[2]

load_dotenv(PROJECT_DIR / ".env")


def _text(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    value = _text(name)
    return int(value) if value else default


def _path(name: str, default: Path) -> Path:
    value = _text(name)
    return Path(value).expanduser().resolve() if value else default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    work_dir: Path
    as_of_date: date
    database_url: str
    vault_key: str
    session_secret: str
    llm_api_key: str
    llm_model: str
    llm_model_compare: str
    local_llm_url: str
    local_llm_model: str
    embedding_model: str
    telegram_bot_token: str
    telegram_api_base: str
    smtp_host: str
    smtp_port: int
    smtp_from: str
    review_reminder_minutes: int
    retention_days: int
    log_retention_days: int
    app_base_url: str
    company_email_domain: str

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def company_dir(self) -> Path:
        return self.data_dir / "company_files"


def load() -> Settings:
    return Settings(
        data_dir=_path("DATA_DIR", PROJECT_DIR.parent / "Capstone2"),
        work_dir=_path("WORK_DIR", PROJECT_DIR / "work"),
        as_of_date=date.fromisoformat(_text("AS_OF_DATE", "2026-11-20")),
        database_url=_text("DATABASE_URL", "postgresql://fha:fha@127.0.0.1:5434/fha"),
        vault_key=_text("VAULT_KEY"),
        session_secret=_text("SESSION_SECRET"),
        llm_api_key=_text("LLM_API_KEY"),
        llm_model=_text("LLM_MODEL", "gpt-6-luna"),
        llm_model_compare=_text("LLM_MODEL_COMPARE", "gpt-5.6-luna"),
        local_llm_url=_text("LOCAL_LLM_URL", "http://127.0.0.1:11434"),
        local_llm_model=_text("LOCAL_LLM_MODEL", "qwen3.5:4b"),
        embedding_model=_text("EMBEDDING_MODEL", "bge-m3"),
        telegram_bot_token=_text("TELEGRAM_BOT_TOKEN"),
        telegram_api_base=_text("TELEGRAM_API_BASE", "http://127.0.0.1:8082"),
        smtp_host=_text("SMTP_HOST", "127.0.0.1"),
        smtp_port=_int("SMTP_PORT", 1026),
        smtp_from=_text("SMTP_FROM", "freight-desk@selat-bestari.example"),
        review_reminder_minutes=_int("REVIEW_REMINDER_MINUTES", 120),
        retention_days=_int("RETENTION_DAYS", 365),
        log_retention_days=_int("LOG_RETENTION_DAYS", 90),
        app_base_url=_text("APP_BASE_URL", "http://127.0.0.1:8090"),
        company_email_domain=_text("COMPANY_EMAIL_DOMAIN", "selatbestari.example"),
    )
