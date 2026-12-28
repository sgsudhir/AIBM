from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from aibm.config import Settings
from aibm.dashboard import model_usage
from aibm.database import create_database_engine
from aibm.exchange_rates import save_manual_rate
from aibm.models import (
    agent_allocations,
    billing_items,
    billing_snapshots,
    otel_metric_points,
    sessions,
)
from aibm.models import (
    model_usage as model_usage_table,
)


@pytest.fixture
def app_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Engine]]:
    path = tmp_path / "dashboard.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    token = "dashboard-test-admin-token-at-least-32-characters"
    settings = Settings(database_path=path, backup_admin_token=SecretStr(token))
    from aibm.main import create_app

    engine = create_database_engine(settings)
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = f"Bearer {token}"
        yield client, engine
    engine.dispose()


def test_dashboard_assets_and_shell(app_context: tuple[TestClient, Engine]) -> None:
    client, _engine = app_context
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "AIBM" in response.text
    assert "Overview" in response.text
    assert "Usage" in response.text
    assert "Sessions" in response.text
    assert "Budget" in response.text
    assert "Settings" in response.text
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    css = client.get("/static/styles.css").text
    javascript = client.get("/static/app.js").text
    assert '[data-theme="dark"]' in css
    assert "theme-toggle" in javascript
    assert "twinkl" not in css.lower()


def test_help_and_icon_labels_are_available_without_authentication(
    app_context: tuple[TestClient, Engine],
) -> None:
    client, _engine = app_context
    response = client.get("/", headers={"Authorization": ""})
    assert response.status_code == 200
    assert 'data-view="help"' in response.text
    assert 'id="view-help"' in response.text
    assert 'aria-label="Refresh GitHub billing"' in response.text
    assert 'aria-label="Lock dashboard"' in response.text
    assert 'aria-label="Switch to dark theme"' in response.text
    assert 'id="backup-schedule"' not in response.text
    assert "RESTORE DATABASE" in response.text


def test_dashboard_reporting_empty_states(app_context: tuple[TestClient, Engine]) -> None:
    client, _engine = app_context
    summary = client.get("/api/v1/dashboard/summary")
    assert summary.status_code == 200
    body = summary.json()
    assert body["plan_name"] == "Pro+"
    assert body["allowance"]["total_credits"] == "7000"
    assert body["data_state"] == "missing"
    assert body["billing_status"] == "missing"
    assert body["telemetry_status"] == "missing"
    assert body["telemetry_last_received_at"] is None
    assert body["recent_sessions"] == []

    daily = client.get("/api/v1/usage/daily")
    assert daily.status_code == 200
    assert daily.json()["estimated"] == []

    models = client.get("/api/v1/usage/models")
    assert models.status_code == 200
    assert models.json() == {"official": [], "estimated": []}

    agents = client.get("/api/v1/usage/agents")
    assert agents.status_code == 200
    assert agents.json() == []
    assert (
        client.get("/api/v1/agents/missing/status", params={"allocation_id": "missing"}).status_code
        == 404
    )

    sessions = client.get("/api/v1/usage/sessions")
    assert sessions.status_code == 200
    assert sessions.json() == []
    assert client.get("/api/v1/usage/sessions/missing").status_code == 404


def test_dashboard_reports_dated_inr_primary_values(
    app_context: tuple[TestClient, Engine],
) -> None:
    client, engine = app_context
    save_manual_rate(
        engine,
        Decimal("83.25"),
        date(2026, 6, 15),
        datetime(2026, 6, 15, 12, tzinfo=UTC),
        actor_id="operator",
    )

    body = client.get("/api/v1/dashboard/summary").json()

    assert body["subscription_usd"] == "39.00"
    assert body["subscription_inr"] == "3246.7500"
    assert body["usage_value_usd"] == "0.00"
    assert body["usage_value_inr"] == "0.0000"
    assert body["exchange_rate"] == "83.25"
    assert body["exchange_rate_date"] == "2026-06-15"


def test_controlled_agent_usage_and_status(app_context: tuple[TestClient, Engine]) -> None:
    client, engine = app_context
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            agent_allocations.insert().values(
                id="alloc-test",
                agent_id="test-agent",
                project_key="test-project",
                requested_credits=Decimal("25"),
                reserved_credits=Decimal("20"),
                consumed_estimate_credits=Decimal("5"),
                status="active",
                purpose="Test controlled run",
                created_at=now,
                expires_at=now + timedelta(minutes=30),
                hard_expires_at=now + timedelta(minutes=45),
                updated_at=now,
                heartbeat_at=now,
            )
        )

    agents = client.get("/api/v1/usage/agents")
    assert agents.status_code == 200
    assert agents.json() == [
        {
            "agent_id": "test-agent",
            "status": "active",
            "allocations": 1,
            "reserved_credits": "20",
            "consumed_estimate_credits": "5",
        }
    ]

    status = client.get(
        "/api/v1/agents/test-agent/status",
        params={"allocation_id": "alloc-test"},
    )
    assert status.status_code == 200
    assert status.json()["allocation_id"] == "alloc-test"
    assert status.json()["status"] == "active"


def test_session_detail_serializes_timestamps(app_context: tuple[TestClient, Engine]) -> None:
    client, engine = app_context
    started_at = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            sessions.insert().values(
                id="session-detail-test",
                external_session_id="external-session-detail-test",
                source="vscode_extension",
                project_key="AIBM",
                agent_name="Copilot",
                model_summary="test-model",
                started_at=started_at,
                last_seen_at=started_at,
                ended_at=None,
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                estimated_credits=Decimal("0"),
                estimated_credits_available=False,
                attribution_confidence="direct",
                status="active",
            )
        )

    response = client.get("/api/v1/usage/sessions/session-detail-test")

    assert response.status_code == 200
    assert response.json()["session"]["started_at"] == "2026-12-29T00:00:00+00:00"
    assert response.json()["events"] == []


def test_dashboard_separates_consumed_credits_from_discount_and_billable_net(
    app_context: tuple[TestClient, Engine],
) -> None:
    client, engine = app_context
    now = datetime.now(UTC)
    snapshot_id = str(uuid4())
    with engine.begin() as connection:
        connection.execute(
            billing_snapshots.insert().values(
                id=snapshot_id,
                account_login="octocat",
                period_year=now.year,
                period_month=now.month,
                fetched_at=now,
                http_status=200,
                api_version="test",
                status="current",
            )
        )
        connection.execute(
            billing_items.insert().values(
                id=str(uuid4()),
                snapshot_id=snapshot_id,
                product="Copilot",
                sku="Copilot AI Credits",
                model="test-model",
                unit_type="ai-credits",
                gross_quantity=Decimal("6200"),
                discount_quantity=Decimal("6187.5"),
                net_quantity=Decimal("12.5"),
                gross_amount=Decimal("62"),
                discount_amount=Decimal("61.875"),
                net_amount=Decimal("0.125"),
                extra_json="{}",
            )
        )

    summary = client.get("/api/v1/dashboard/summary").json()
    model_rows = client.get("/api/v1/usage/models").json()["official"]

    assert summary["used_credits"] == "6200"
    assert summary["remaining_credits"] == "800"
    assert summary["usage_value_usd"] == "62.00"
    assert summary["discounted_credits"] == "6187.5"
    assert summary["net_billable_credits"] == "12.5"
    assert summary["additional_billed_usd"] == "0.125"
    assert model_rows[0]["gross_quantity"] == "6200"
    assert model_rows[0]["discount_quantity"] == "6187.5"
    assert model_rows[0]["net_quantity"] == "12.5"
    assert model_rows[0]["net_amount"] == "0.125"


def test_settings_plan_and_policy_routes(app_context: tuple[TestClient, Engine]) -> None:
    client, _engine = app_context
    settings = client.get("/api/v1/settings")
    assert settings.status_code == 200
    assert settings.json()["plan"]["plan_name"] == "Pro+"
    assert settings.json()["github"]["connected"] is False

    policies = client.get("/api/v1/budget/policies")
    assert policies.status_code == 200
    policy = policies.json()
    policy["warning_percent"] = "65"
    response = client.put("/api/v1/budget/policies", json=policy)
    assert response.status_code == 200
    assert response.json()["warning_percent"] == "65"

    plan = client.get("/api/v1/settings").json()["plan"]
    plan["plan_name"] = "Custom"
    response = client.put("/api/v1/settings", json=plan)
    assert response.status_code == 200
    assert response.json()["plan"]["plan_name"] == "Custom"


def test_model_usage_does_not_add_repeated_billing_snapshots(
    app_context: tuple[TestClient, Engine],
) -> None:
    _client, engine = app_context
    now = datetime(2026, 6, 15, tzinfo=UTC)
    with engine.begin() as connection:
        for offset, quantity in ((2, Decimal("100.01")), (1, Decimal("110.02"))):
            identifier = str(uuid4())
            connection.execute(
                billing_snapshots.insert().values(
                    id=identifier,
                    account_login="test",
                    period_year=now.year,
                    period_month=now.month,
                    fetched_at=now - timedelta(hours=offset),
                    api_version="test",
                    status="current",
                )
            )
            connection.execute(
                billing_items.insert().values(
                    id=str(uuid4()),
                    snapshot_id=identifier,
                    model="test-model",
                    gross_quantity=quantity,
                    net_quantity=quantity,
                    extra_json="{}",
                )
            )
        for amount in ("0.1", "0.2"):
            connection.execute(
                model_usage_table.insert().values(
                    id=str(uuid4()),
                    source="test",
                    model="test-model",
                    period_start=now,
                    period_end=now + timedelta(minutes=1),
                    input_tokens=1,
                    output_tokens=2,
                    cached_tokens=0,
                    estimated_credits=Decimal(amount),
                    aggregation_version=1,
                )
            )
    result = model_usage(engine, at=now)
    assert result["official"] == [
        {
            "model": "test-model",
            "gross_quantity": "110.02",
            "discount_quantity": "0",
            "net_quantity": "110.02",
            "net_amount": "0",
        }
    ]
    assert result["estimated"] == [
        {"model": "test-model", "input_tokens": 2, "output_tokens": 4, "estimated_credits": "0.3"}
    ]


def test_outage_retains_successful_billing_and_reports_last_telemetry(
    app_context: tuple[TestClient, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, engine = app_context
    now = datetime(2026, 6, 15, tzinfo=UTC)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "FixedDateTime":
            return cls(2026, 6, 15, tzinfo=UTC)

    monkeypatch.setattr("aibm.main.datetime", FixedDateTime)
    monkeypatch.setattr("aibm.budgets.datetime", FixedDateTime)
    success_id = str(uuid4())
    with engine.begin() as connection:
        for identifier, fetched_at, status, error_code in (
            (success_id, now - timedelta(hours=3), "current", None),
            (str(uuid4()), now - timedelta(minutes=1), "error", "NETWORK_ERROR"),
        ):
            connection.execute(
                billing_snapshots.insert().values(
                    id=identifier,
                    account_login="test",
                    period_year=now.year,
                    period_month=now.month,
                    fetched_at=fetched_at,
                    api_version="test",
                    status=status,
                    error_code=error_code,
                )
            )
        connection.execute(
            billing_items.insert().values(
                id=str(uuid4()),
                snapshot_id=success_id,
                model="test",
                gross_quantity=Decimal("3"),
                net_quantity=Decimal("3"),
                extra_json="{}",
            )
        )
        connection.execute(
            otel_metric_points.insert().values(
                id=str(uuid4()),
                source="test",
                metric_name="test",
                metric_type="gauge",
                event_time=now - timedelta(days=1),
                received_at=now - timedelta(days=1),
                value_json="1",
                safe_attributes_json="{}",
                payload_hash="a" * 64,
            )
        )
    billing = client.get("/api/v1/billing/current").json()
    assert billing["snapshot"]["id"] == success_id
    assert len(billing["items"]) == 1
    assert billing["freshness"] == "stale_or_error"
    assert billing["latest_attempt"]["error_code"] == "NETWORK_ERROR"
    summary = client.get("/api/v1/dashboard/summary").json()
    assert summary["data_state"] == "stale"
    assert summary["used_credits"] == "3"
    assert summary["telemetry_status"] == "observed"
    assert summary["telemetry_last_received_at"].startswith("2026-06-14")
    with engine.begin() as connection:
        connection.execute(billing_snapshots.delete().where(billing_snapshots.c.status == "error"))
    assert client.get("/api/v1/billing/current").json()["freshness"] == "stale_or_error"
