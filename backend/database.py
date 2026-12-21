"""Database configuration, tiny stdlib .env loader, engine, and additive schema check."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

logger = logging.getLogger("twiggy.database")

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> None:
    """Load simple KEY=VALUE lines from .env without overriding existing env vars."""
    env_path = path or (REPO_ROOT / ".env")
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError as exc:
        logger.warning("Could not read .env file at %s: %s", env_path, exc)


load_dotenv()


def get_app_env() -> str:
    return os.environ.get("APP_ENV", "development").strip().lower()


def get_dataset_dir() -> Path:
    raw = os.environ.get("DATASET_DIR", "twiggy_genie_dataset").strip()
    path = Path(raw)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path


def normalize_database_url(url: str) -> str:
    """Normalize Postgres URLs for psycopg v3 and enforce SSL on remote Postgres."""
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql+psycopg://" + cleaned[len("postgres://") :]
    elif cleaned.startswith("postgresql://"):
        cleaned = "postgresql+psycopg://" + cleaned[len("postgresql://") :]

    if cleaned.startswith("postgresql+psycopg://"):
        is_local = "localhost" in cleaned or "127.0.0.1" in cleaned
        if not is_local and "sslmode=" not in cleaned:
            sep = "&" if "?" in cleaned else "?"
            cleaned = f"{cleaned}{sep}sslmode=require"
    return cleaned


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Base(DeclarativeBase):
    pass


def build_engine(database_url: str | None = None) -> Engine:
    raw_url = database_url or os.environ.get("DATABASE_URL", "sqlite:///./twiggy.db")
    url = normalize_database_url(raw_url)
    kwargs: dict[str, Any] = {"future": True}

    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
    else:
        kwargs["pool_size"] = 3
        kwargs["max_overflow"] = 2
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 240

    eng = create_engine(url, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_conn: Any, _connection_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.close()

    return eng


DATABASE_URL = normalize_database_url(
    os.environ.get("DATABASE_URL", "sqlite:///./twiggy.db")
)
engine = build_engine(DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def ensure_columns(target_engine: Engine | None = None) -> list[str]:
    """Add any declared new nullable columns that are missing (additive only)."""
    eng = target_engine or engine
    inspector = inspect(eng)
    existing_tables = set(inspector.get_table_names())
    added: list[str] = []

    for table_name, table in Base.metadata.tables.items():
        if table_name not in existing_tables:
            continue
        existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
        for col in table.columns:
            if col.name in existing_cols:
                continue
            if not col.nullable:
                logger.warning(
                    "Skipping non-nullable missing column %s.%s (requires manual migration)",
                    table_name,
                    col.name,
                )
                continue
            col_type = col.type.compile(dialect=eng.dialect)
            stmt = f'ALTER TABLE "{table_name}" ADD COLUMN "{col.name}" {col_type}'
            with eng.begin() as conn:
                conn.execute(text(stmt))
            added.append(f"{table_name}.{col.name}")
            logger.info("Added missing nullable column %s.%s (%s)", table_name, col.name, col_type)
    return added


def init_db(target_engine: Engine | None = None, retries: int = 3) -> None:
    """Create missing tables and add any new nullable columns with connect retries."""
    eng = target_engine or engine
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=eng)
            ensure_columns(eng)
            return
        except Exception as exc:  # pragma: no cover - retry path for Neon wake-up
            last_exc = exc
            logger.warning(
                "Database initialization attempt %d/%d failed: %s", attempt, retries, exc
            )
            if attempt < retries:
                time.sleep(min(2 * attempt, 5))
    if last_exc is not None:
        raise last_exc


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
