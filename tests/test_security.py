import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.main import create_app
from aibm.models import audit_logs

ADMIN = "admin-test-credential-not-for-real-use-123"
READ = "read-test-credential-not-for-real-use-123"
AGENT = "agent-test-credential-not-for-real-use-123"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    path = tmp_path / "security.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(
        database_path=path,
        backup_directory=tmp_path / "backups",
        backup_admin_token=SecretStr(ADMIN),
        api_read_token=SecretStr(READ),
        api_agent_token=SecretStr(AGENT),
        billing_poll_interval_seconds=0,
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/billing/refresh"),
        ("GET", "/api/v1/billing/current"),
        ("GET", "/api/v1/billing/history"),
        ("POST", "/api/v1/billing/test"),
        ("GET", "/api/v1/budget/status"),
        ("GET", "/api/v1/budget/policies"),
        ("PUT", "/api/v1/budget/policies"),
        ("POST", "/api/v1/agents/authorize"),
        ("POST", "/api/v1/agents/test/heartbeat"),
        ("GET", "/api/v1/agents/test/allocation"),
        ("POST", "/api/v1/agents/test/allocation/complete"),
        ("POST", "/api/v1/agents/test/allocation/revoke"),
        ("GET", "/api/v1/dashboard/summary"),
        ("GET", "/api/v1/usage/daily"),
        ("GET", "/api/v1/usage/models"),
        ("GET", "/api/v1/usage/sessions"),
        ("GET", "/api/v1/usage/sessions/test"),
        ("GET", "/api/v1/settings"),
        ("PUT", "/api/v1/settings"),
    ],
)
def test_api_routes_require_credentials(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_scope_separation_and_denied_access_audit(client: TestClient, tmp_path: Path) -> None:
    read = {"Authorization": f"Bearer {READ}"}
    agent = {"Authorization": f"Bearer {AGENT}"}
    admin = {"Authorization": f"Bearer {ADMIN}"}
    assert client.get("/api/v1/budget/status", headers=read).status_code == 200
    assert client.get("/api/v1/budget/status", headers=agent).status_code == 200
    assert client.get("/api/v1/settings", headers=read).status_code == 403
    assert client.post("/api/v1/agents/authorize", headers=read).status_code == 403
    assert client.get("/api/v1/backups", headers=agent).status_code == 403
    assert client.get("/api/v1/settings", headers=admin).status_code == 200
    assert client.get("/api/v1/backups", headers=admin).status_code == 200

    engine = create_database_engine(Settings(database_path=tmp_path / "security.db"))
    try:
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    select(audit_logs).where(audit_logs.c.action == "api_access_denied")
                )
                .mappings()
                .all()
            )
    finally:
        engine.dispose()
    assert [row["reason_code"] for row in rows] == ["FORBIDDEN", "FORBIDDEN"]
    assert all(READ not in str(row) and AGENT not in str(row) for row in rows)


def test_api_fails_closed_without_configured_tokens(tmp_path: Path) -> None:
    settings = Settings(
        database_path=tmp_path / "missing.db",
        billing_poll_interval_seconds=0,
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/budget/status")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "API_AUTH_NOT_CONFIGURED"


def test_credentials_must_be_distinct() -> None:
    with pytest.raises(ValidationError, match="distinct"):
        Settings(backup_admin_token=SecretStr(ADMIN), api_read_token=SecretStr(ADMIN))


def test_invalid_credentials_are_rate_limited(client: TestClient) -> None:
    for _ in range(10):
        assert client.get("/api/v1/budget/status").status_code == 401
    response = client.get("/api/v1/budget/status")
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMITED"


def test_authenticated_mutations_are_rate_limited(tmp_path: Path) -> None:
    path = tmp_path / "mutation-rate.db"
    settings = Settings(
        database_path=path,
        backup_directory=tmp_path / "backups",
        backup_admin_token=SecretStr(ADMIN),
        api_mutation_limit_per_minute=2,
        billing_poll_interval_seconds=0,
    )
    with TestClient(create_app(settings)) as test_client:
        headers = {"Authorization": f"Bearer {ADMIN}"}
        assert test_client.post("/api/v1/billing/test", headers=headers).status_code in {
            200,
            503,
        }
        assert test_client.post("/api/v1/billing/test", headers=headers).status_code in {
            200,
            503,
        }
        limited = test_client.post("/api/v1/billing/test", headers=headers)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"


@pytest.mark.parametrize("secret", [READ, AGENT])
def test_backup_rejects_scoped_token_in_stored_data(
    client: TestClient, tmp_path: Path, secret: str
) -> None:
    engine = create_database_engine(Settings(database_path=tmp_path / "security.db"))
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                ("unexpected_secret", secret, "2026-01-01T00:00:00.000000Z"),
            )
    finally:
        engine.dispose()
    response = client.post("/api/v1/backups", headers={"Authorization": f"Bearer {ADMIN}"})
    assert response.status_code == 503
    assert not list((tmp_path / "backups").glob("*.aibm-backup"))


def test_secret_input_is_neither_persisted_nor_echoed(client: TestClient, tmp_path: Path) -> None:
    agent_headers = {"Authorization": f"Bearer {AGENT}"}
    request = {
        "agent_id": AGENT,
        "requested_credits": "1",
        "purpose": "test",
    }
    response = client.post("/api/v1/agents/authorize", headers=agent_headers, json=request)
    assert response.status_code == 422
    assert AGENT not in response.text
    request["agent_id"] = "safe-agent"
    request["requested_credits"] = READ
    response = client.post("/api/v1/agents/authorize", headers=agent_headers, json=request)
    assert response.status_code == 422
    assert READ not in response.text

    admin_headers = {"Authorization": f"Bearer {ADMIN}"}
    plan = client.get("/api/v1/settings", headers=admin_headers).json()["plan"]
    plan["plan_name"] = ADMIN
    response = client.put("/api/v1/settings", headers=admin_headers, json=plan)
    assert response.status_code == 422
    assert ADMIN not in response.text
    with sqlite3.connect(tmp_path / "security.db") as db:
        dump = "\n".join(db.iterdump())
    assert all(secret not in dump for secret in (ADMIN, READ, AGENT))
