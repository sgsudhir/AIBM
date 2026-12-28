import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine

from aibm.budgets import (
    AuthorizationResult,
    authorize_agent,
    complete_allocation,
    get_allocation,
    get_budget_status,
    heartbeat_allocation,
    load_budget_policy,
    revoke_allocation,
    save_budget_policy,
)
from aibm.config import BudgetPolicySettings, PlanSettings, Settings
from aibm.database import create_database_engine
from aibm.models import billing_items, billing_snapshots, model_usage


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    path = tmp_path / "budget.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    engine = create_database_engine(Settings(database_path=path))
    yield engine
    engine.dispose()


def insert_successful_snapshot(
    engine: Engine,
    *,
    net_quantity: Decimal,
    gross_quantity: Decimal | None = None,
    fetched_at: datetime | None = None,
) -> str:
    now = fetched_at or datetime.now(UTC)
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
                api_version="2026-03-10",
                response_sha256="test",
                raw_response_json='{"usageItems":[]}',
                status="current",
                error_code=None,
                error_message_safe=None,
                exchange_rate_id=None,
            )
        )
        if net_quantity >= 0:
            connection.execute(
                billing_items.insert().values(
                    id=str(uuid4()),
                    snapshot_id=snapshot_id,
                    gross_quantity=gross_quantity if gross_quantity is not None else net_quantity,
                    net_quantity=net_quantity,
                    extra_json="{}",
                )
            )
    return snapshot_id


def test_default_policy_and_atomic_policy_update(engine: Engine) -> None:
    assert load_budget_policy(engine) == BudgetPolicySettings()
    policy = BudgetPolicySettings(
        warning_percent=Decimal("60"),
        optimize_percent=Decimal("70"),
        restricted_percent=Decimal("80"),
        approval_percent=Decimal("90"),
        hard_stop_percent=Decimal("100"),
    )
    saved = save_budget_policy(engine, policy, actor_id="operator")
    assert saved == policy
    assert load_budget_policy(engine) == policy


def test_unknown_and_stale_budget_fail_closed(engine: Engine) -> None:
    settings = Settings(database_path=Path(str(engine.url.database)))
    plan = PlanSettings()
    unknown = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-a",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="test",
        max_duration_minutes=45,
        idempotency_key=None,
    )
    assert not unknown.authorized
    assert unknown.reason_code == "BUDGET_UNKNOWN"

    insert_successful_snapshot(
        engine,
        net_quantity=Decimal("100"),
        fetched_at=datetime.now(UTC) - timedelta(hours=3),
    )
    stale = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-a",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="test",
        max_duration_minutes=45,
        idempotency_key=None,
    )
    assert not stale.authorized
    assert stale.reason_code == "STALE_BUDGET"


def test_stale_billing_does_not_add_overlapping_telemetry(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 6, 15, tzinfo=UTC)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "FixedDateTime":
            return cls(2026, 6, 15, tzinfo=UTC)

    monkeypatch.setattr("aibm.budgets.datetime", FixedDateTime)
    insert_successful_snapshot(
        engine, net_quantity=Decimal("100"), fetched_at=now - timedelta(hours=3)
    )
    with engine.begin() as connection:
        connection.execute(
            model_usage.insert().values(
                id=str(uuid4()),
                source="test",
                model="test",
                period_start=now - timedelta(hours=1),
                period_end=now,
                input_tokens=1,
                output_tokens=1,
                cached_tokens=0,
                estimated_credits=Decimal("30"),
                aggregation_version=1,
            )
        )
    status = get_budget_status(engine, Settings(), PlanSettings())
    assert status.data_state == "stale"
    assert status.github_reported_credits == Decimal("100")
    assert status.otel_estimated_credits == Decimal("30")


def test_budget_uses_gross_consumption_not_discounted_net_quantity(engine: Engine) -> None:
    now = datetime.now(UTC)
    insert_successful_snapshot(
        engine,
        gross_quantity=Decimal("6200"),
        net_quantity=Decimal("12.5"),
        fetched_at=now,
    )

    status = get_budget_status(engine, Settings(), PlanSettings())

    assert status.github_reported_credits == Decimal("6200")
    assert status.remaining_unreserved_credits == Decimal("800")


def test_bootstrap_mode_has_only_small_hard_cap(engine: Engine) -> None:
    settings = Settings(
        database_path=Path(str(engine.url.database)),
        bootstrap_authorization_enabled=True,
        bootstrap_hard_cap_credits=Decimal("25"),
    )
    plan = PlanSettings()
    allowed = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-a",
        project_key=None,
        requested_credits=Decimal("20"),
        purpose="test",
        max_duration_minutes=45,
        idempotency_key="bootstrap-key",
    )
    assert allowed.authorized
    denied = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-b",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="test",
        max_duration_minutes=45,
        idempotency_key=None,
    )
    assert not denied.authorized
    assert denied.reason_code == "INSUFFICIENT_BUDGET"


def test_idempotent_authorization_and_allocation_lifecycle(engine: Engine) -> None:
    insert_successful_snapshot(engine, net_quantity=Decimal("0"))
    settings = Settings(database_path=Path(str(engine.url.database)))
    plan = PlanSettings()
    first = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-a",
        project_key="project-a",
        requested_credits=Decimal("30"),
        purpose="implement feature",
        max_duration_minutes=45,
        idempotency_key="repeat-1",
    )
    retry = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-a",
        project_key="project-a",
        requested_credits=Decimal("30"),
        purpose="implement feature",
        max_duration_minutes=45,
        idempotency_key="repeat-1",
    )
    assert first.authorized
    assert retry.authorized
    assert retry.allocation_id == first.allocation_id

    policy = load_budget_policy(engine)
    ok, reason, expires_at = heartbeat_allocation(
        engine,
        policy,
        agent_id="agent-a",
        allocation_id=first.allocation_id or "",
    )
    assert ok
    assert reason is None
    assert expires_at is not None

    completed, reason, consumed = complete_allocation(
        engine,
        agent_id="agent-a",
        allocation_id=first.allocation_id or "",
        reported_credits=Decimal("12.5"),
    )
    assert completed
    assert reason is None
    assert consumed == Decimal("12.5")
    repeat, repeat_reason, repeat_consumed = complete_allocation(
        engine,
        agent_id="agent-a",
        allocation_id=first.allocation_id or "",
        reported_credits=Decimal("12.5"),
    )
    assert repeat and repeat_reason is None
    assert repeat_consumed == Decimal("12.5")

    row = get_allocation(
        engine,
        agent_id="agent-a",
        allocation_id=first.allocation_id or "",
    )
    assert row is not None
    assert row["status"] == "completed"


def test_allocation_heartbeat_cannot_extend_fixed_deadline(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = datetime(2026, 6, 15, 12, tzinfo=UTC)
    insert_successful_snapshot(
        engine,
        net_quantity=Decimal("0"),
        fetched_at=start,
    )
    settings = Settings(database_path=Path(str(engine.url.database)))

    class FixedDateTime(datetime):
        current = start

        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "FixedDateTime":
            return cls.fromtimestamp(cls.current.timestamp(), tz=UTC)

    monkeypatch.setattr("aibm.budgets.datetime", FixedDateTime)
    allocated = authorize_agent(
        engine,
        settings,
        PlanSettings(),
        agent_id="agent-hard-expiry",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="fixed deadline test",
        max_duration_minutes=30,
        idempotency_key=None,
    )
    assert allocated.authorized
    hard_expires_at = allocated.hard_expires_at
    assert hard_expires_at == start + timedelta(minutes=30)

    FixedDateTime.current = start + timedelta(minutes=5)
    ok, reason, renewed = heartbeat_allocation(
        engine,
        load_budget_policy(engine),
        agent_id="agent-hard-expiry",
        allocation_id=allocated.allocation_id or "",
    )
    assert ok and reason is None
    assert renewed is not None and renewed <= hard_expires_at

    FixedDateTime.current = hard_expires_at
    ok, reason, _ = heartbeat_allocation(
        engine,
        load_budget_policy(engine),
        agent_id="agent-hard-expiry",
        allocation_id=allocated.allocation_id or "",
    )
    assert not ok and reason == "ALLOCATION_EXPIRED"
    row = get_allocation(
        engine,
        agent_id="agent-hard-expiry",
        allocation_id=allocated.allocation_id or "",
    )
    assert row is not None and row["status"] == "expired"


def test_unknown_allocation_usage_is_not_recorded_as_zero(engine: Engine) -> None:
    insert_successful_snapshot(engine, net_quantity=Decimal("0"))
    settings = Settings(database_path=Path(str(engine.url.database)))
    allocation = authorize_agent(
        engine,
        settings,
        PlanSettings(),
        agent_id="agent-unknown-usage",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="usage unavailable",
        max_duration_minutes=10,
        idempotency_key=None,
    )
    assert allocation.authorized

    completed, reason, consumed = complete_allocation(
        engine,
        agent_id="agent-unknown-usage",
        allocation_id=allocation.allocation_id or "",
        reported_credits=None,
    )

    assert completed and reason is None and consumed is None
    row = get_allocation(
        engine,
        agent_id="agent-unknown-usage",
        allocation_id=allocation.allocation_id or "",
    )
    assert row is not None and row["consumed_estimate_credits"] is None


def test_allocation_can_be_revoked(engine: Engine) -> None:
    insert_successful_snapshot(engine, net_quantity=Decimal("0"))
    settings = Settings(database_path=Path(str(engine.url.database)))
    plan = PlanSettings()
    other = authorize_agent(
        engine,
        settings,
        plan,
        agent_id="agent-b",
        project_key=None,
        requested_credits=Decimal("10"),
        purpose="second",
        max_duration_minutes=45,
        idempotency_key=None,
    )
    assert other.authorized
    revoked, revoke_reason = revoke_allocation(
        engine,
        agent_id="agent-b",
        allocation_id=other.allocation_id or "",
    )
    assert revoked
    assert revoke_reason is None


def test_concurrent_authorization_cannot_over_reserve(engine: Engine) -> None:
    insert_successful_snapshot(engine, net_quantity=Decimal("0"))
    settings = Settings(database_path=Path(str(engine.url.database)))
    plan = PlanSettings(
        base_credits=Decimal("50"),
        flex_credits=Decimal("50"),
        total_credits=Decimal("100"),
    )
    barrier = threading.Barrier(2)
    results: list[AuthorizationResult] = []

    def request(agent: str) -> None:
        barrier.wait()
        result = authorize_agent(
            engine,
            settings,
            plan,
            agent_id=agent,
            project_key=None,
            requested_credits=Decimal("60"),
            purpose="concurrent",
            max_duration_minutes=45,
            idempotency_key=None,
        )
        results.append(result)

    threads = [
        threading.Thread(target=request, args=("agent-a",)),
        threading.Thread(target=request, args=("agent-b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    authorized = [result for result in results if result.authorized]
    denied = [result for result in results if not result.authorized]
    assert len(authorized) == 1
    assert len(denied) == 1
    assert denied[0].reason_code == "INSUFFICIENT_BUDGET"

    status = get_budget_status(engine, settings, plan)
    assert status.active_reserved_credits == Decimal("60")
