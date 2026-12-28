import json
import logging
import sqlite3
import stat
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text

from aibm.config import Settings
from aibm.database import create_database_engine, schema_is_current
from aibm.logging import SafeJsonFormatter
from aibm.main import create_app


def migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")


def test_readiness_requires_explicit_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "data #1.db"
    settings = Settings(database_path=path)
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {
            "error": {
                "code": "NOT_READY",
                "message": "Database unavailable or schema not current.",
                "details": {},
            }
        }
        assert not path.exists()

        with sqlite3.connect(path):
            pass
        assert client.get("/ready").status_code == 503

        migrate(path, monkeypatch)
        assert client.get("/ready").json() == {"status": "ready"}
        assert client.get("/ready").status_code == 200

        with sqlite3.connect(path) as connection:
            connection.execute("UPDATE alembic_version SET version_num = 'unknown_revision'")
        assert client.get("/ready").status_code == 503


def test_migration_and_sqlite_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "database.db"
    migrate(path, monkeypatch)
    migrate(path, monkeypatch)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    engine = create_database_engine(Settings(database_path=path, sqlite_busy_timeout_ms=1234))
    try:
        assert schema_is_current(engine)
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            assert connection.execute(text("PRAGMA busy_timeout")).scalar_one() == 1234
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == ("0005_cli_safety")
    finally:
        engine.dispose()


def test_settings_validate_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIBM_SQLITE_BUSY_TIMEOUT_MS", "0")
    with pytest.raises(ValidationError):
        Settings()


def test_billing_poll_defaults_to_five_minutes() -> None:
    assert Settings().billing_poll_interval_seconds == 300


def test_logs_do_not_include_messages_arguments_or_exception_content() -> None:
    formatter = SafeJsonFormatter()
    record = logging.LogRecord(
        name="aibm",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Authorization: Bearer %s prompt: secret",
        args=("private-token",),
        exc_info=None,
    )
    record.secret = "private-token"
    try:
        raise ValueError("private-exception")
    except ValueError:
        record.exc_info = sys.exc_info()
    formatted = formatter.format(record)
    assert json.loads(formatted)["event"] == "redacted"
    assert "private-token" not in formatted
    assert "prompt" not in formatted
    assert "private-exception" not in formatted
    record.msg = "database_not_ready"
    assert json.loads(formatter.format(record))["event"] == "database_not_ready"
    record.msg = "restore_recovery_failed"
    assert json.loads(formatter.format(record))["event"] == "restore_recovery_failed"
