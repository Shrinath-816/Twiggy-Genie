"""Pytest fixtures: live uvicorn server with temp SQLite DB seeded from twiggy_genie_dataset/."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_DIR = REPO_ROOT / "twiggy_genie_dataset"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def test_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("twiggy_db") / "test_twiggy.db"


@pytest.fixture(scope="session")
def live_server(test_db_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Generator[str, None, None]:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_url = f"sqlite:///{test_db_path.as_posix()}"
    log_path = tmp_path_factory.mktemp("twiggy_logs") / "uvicorn.log"

    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "test",
            "DATABASE_URL": db_url,
            "DATASET_DIR": str(DATASET_DIR),
            "BASE_URL": base_url,
            "FRONTEND_ORIGIN": "http://localhost:5173",
            "ENFORCE_OPEN_HOURS": "false",
            "SIM_SCALE": "0.001",
            "ORDER_SSE_POLL_SECONDS": "0.1",
            "LOG_LEVEL": "WARNING",
        }
    )

    log_file = log_path.open("w+", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )

    deadline = time.time() + 20.0
    ready = False
    while time.time() < deadline:
        if proc.poll() is not None:
            log_file.flush()
            log_file.seek(0)
            output = log_file.read()
            log_file.close()
            raise RuntimeError(
                f"uvicorn exited early with code {proc.returncode}\noutput: {output}"
            )
        try:
            resp = httpx2.get(f"{base_url}/api/health", timeout=1.0)
            if resp.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.15)

    if not ready:
        proc.terminate()
        log_file.flush()
        log_file.seek(0)
        output = log_file.read()
        log_file.close()
        raise RuntimeError(f"uvicorn did not become ready within 20 seconds\noutput: {output}")

    try:
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


@pytest.fixture(scope="session")
def client(live_server: str) -> Generator[httpx2.Client, None, None]:
    with httpx2.Client(base_url=live_server, timeout=10.0) as http:
        yield http


@pytest.fixture()
def db_session(test_db_path: Path) -> Generator[Session, None, None]:
    """Fresh SQLAlchemy session pointing at the live server's SQLite DB for direct assertions."""
    eng = create_engine(
        f"sqlite:///{test_db_path.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    session_local = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        eng.dispose()
