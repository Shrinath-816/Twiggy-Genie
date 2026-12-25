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
    """Load simple KEY=VALUE lines from a .env file into ``os.environ``.

    Why this exists:
        Avoids adding ``python-dotenv`` as a dependency for the small set of
        local config variables the app needs.

    Parameters:
        path: Optional explicit path to a ``.env`` file. Defaults to
            ``<repo_root>/.env``.

    Returns:
        None.

    Side effects:
        Mutates ``os.environ`` for keys that are not already set. Existing
        environment variables (such as Render/Vercel dashboard secrets or test
        overrides) always win. Silently returns if the file does not exist and
        logs a warning on read errors.
    """
    env_path = path or (REPO_ROOT / ".env")
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            # Skip blanks, comments, and malformed lines without '='.
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            # Only populate missing keys so deployment env vars are never overwritten.
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError as exc:
        logger.warning("Could not read .env file at %s: %s", env_path, exc)


load_dotenv()


def get_app_env() -> str:
    """Return the normalized runtime environment name (``development`` by default).

    Reads ``APP_ENV`` from the environment and lowercases it so safety guards
    like refusing ``seed --reset`` in ``production`` behave consistently.
    """
    return os.environ.get("APP_ENV", "development").strip().lower()


def get_dataset_dir() -> Path:
    """Resolve the directory holding the unmodified hackathon JSON dataset.

    Reads ``DATASET_DIR`` (default ``twiggy_genie_dataset``). Relative paths are
    anchored to ``REPO_ROOT`` so commands work regardless of current working
    directory. Does not read or modify files.
    """
    raw = os.environ.get("DATASET_DIR", "twiggy_genie_dataset").strip()
    path = Path(raw)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path


def normalize_database_url(url: str) -> str:
    """Normalize a database connection URL for SQLAlchemy + psycopg v3.

    Why this exists:
        Cloud hosts (like Neon and older Postgres URLs) often supply
        ``postgres://`` or ``postgresql://``. SQLAlchemy needs the explicit
        ``postgresql+psycopg://`` scheme to select psycopg v3, and remote
        Postgres connections must enforce TLS (``sslmode=require``).

    Parameters:
        url: Raw ``DATABASE_URL`` string.

    Returns:
        Normalized SQLAlchemy-compatible URL string. Pure function (no state change).
    """
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql+psycopg://" + cleaned[len("postgres://") :]
    elif cleaned.startswith("postgresql://"):
        cleaned = "postgresql+psycopg://" + cleaned[len("postgresql://") :]

    if cleaned.startswith("postgresql+psycopg://"):
        is_local = "localhost" in cleaned or "127.0.0.1" in cleaned
        # Remote Postgres (e.g. Neon) requires TLS unless caller already set sslmode.
        if not is_local and "sslmode=" not in cleaned:
            sep = "&" if "?" in cleaned else "?"
            cleaned = f"{cleaned}{sep}sslmode=require"
    return cleaned


def utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp.

    All database timestamps are stored and compared in UTC so order lifecycle
    math and token expiry never depend on the server's local timezone.
    """
    return datetime.now(timezone.utc)


def as_utc(dt: datetime | None) -> datetime | None:
    """Convert a datetime value to timezone-aware UTC.

    Why this exists:
        SQLite drops timezone info when reading ``DateTime`` columns back out,
        returning naive datetimes. Subtracting a naive datetime from an aware
        UTC datetime raises ``TypeError``, so callers normalize through here.

    Parameters:
        dt: Naive or timezone-aware ``datetime``, or ``None``.

    Returns:
        Timezone-aware UTC ``datetime``, or ``None`` if input was ``None``.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base class for all 9 ORM table models."""

    pass


def build_engine(database_url: str | None = None) -> Engine:
    """Create and configure a SQLAlchemy ``Engine`` for SQLite or Postgres.

    Why two branches exist:
        - SQLite needs ``check_same_thread=False`` for FastAPI worker threads
          plus WAL mode, foreign keys, and a busy timeout to handle concurrent
          API + MCP calls without locking errors.
        - Managed Postgres (Neon Free) uses a small pool with ``pool_pre_ping``
          and ``pool_recycle`` so stale idle connections after scale-to-zero
          reconnect cleanly.

    Parameters:
        database_url: Optional override URL. Defaults to ``DATABASE_URL`` env
            var or ``sqlite:///./twiggy.db``.

    Returns:
        Configured SQLAlchemy ``Engine`` (registers a connect listener on SQLite).
    """
    raw_url = database_url or os.environ.get("DATABASE_URL", "sqlite:///./twiggy.db")
    url = normalize_database_url(raw_url)
    kwargs: dict[str, Any] = {"future": True}

    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
    else:
        # Keep pool small for Neon Free connection limits; pre-ping recovers dropped sockets.
        kwargs["pool_size"] = 3
        kwargs["max_overflow"] = 2
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 240

    eng = create_engine(url, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_conn: Any, _connection_record: Any) -> None:
            # SQLite disables FK enforcement by default; WAL allows concurrent readers/writer.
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
    """Add declared nullable columns that are missing from existing DB tables.

    Why this exists:
        Replaces a heavy Alembic setup for additive schema evolutions (such as
        adding ``api_tokens.revoked_at``) so existing SQLite/Neon databases
        upgrade safely on startup without wiping user data.

    Parameters:
        target_engine: Optional engine to inspect/alter; defaults to module ``engine``.

    Returns:
        List of ``"table.column"`` strings that were newly added.

    Side effects:
        Executes ``ALTER TABLE ... ADD COLUMN`` DDL inside a transaction for each
        missing nullable column. Non-nullable missing columns are skipped with a
        warning because they need an explicit backfill strategy.
    """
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
    """Create missing tables and apply additive column updates on startup.

    Retries with short backoff because Neon Postgres Free suspends idle
    databases and the first connection attempt can briefly fail while waking.

    Parameters:
        target_engine: Optional engine to initialize; defaults to module ``engine``.
        retries: Maximum connection/DDL attempts before re-raising the error.

    Side effects:
        Creates any missing tables in the database and adds missing nullable
        columns via ``ensure_columns()``.
    """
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
    """FastAPI dependency yielding a scoped SQLAlchemy ``Session`` per request.

    Rolls back the transaction automatically if an unhandled exception escapes
    a route handler (preventing half-committed state from leaking back into the
    connection pool) and always closes the session when the request finishes.
    """
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
