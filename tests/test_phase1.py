import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import Engine, event, inspect, select, text
from sqlalchemy.exc import IntegrityError, NoResultFound, StatementError

from aibm.accounting import calendar_month, credit_usage_value, split_credit_usage
from aibm.config import PlanSettings, Settings
from aibm.database import create_database_engine, schema_is_current
from aibm.exchange_rates import active_rate, convert_usd_to_inr, save_manual_rate
from aibm.models import audit_logs, billing_items, exchange_rates, usage_events
from aibm.settings_service import load_plan, save_plan


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    path = tmp_path / "phase1.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    command.upgrade(Config("alembic.ini"), "head")
    engine = create_database_engine(Settings(database_path=path))
    yield engine
    engine.dispose()


def test_upgrade_from_baseline_preserves_existing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "baseline.db"
    monkeypatch.setenv("AIBM_DATABASE_PATH", str(path))
    config = Config("alembic.ini")
    command.upgrade(config, "0001_baseline")
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=42")
    engine = create_database_engine(Settings(database_path=path))
    try:
        assert not schema_is_current(engine)
        command.upgrade(config, "head")
        assert schema_is_current(engine)
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA user_version")).scalar_one() == 42
        assert {
            "usage_events",
            "sessions",
            "model_usage",
            "billing_snapshots",
            "billing_items",
            "budgets",
            "agent_allocations",
            "exchange_rates",
            "settings",
            "audit_logs",
            "backup_history",
        } <= set(inspect(engine).get_table_names())
        command.check(config)
    finally:
        engine.dispose()


def test_plan_settings_and_exact_accounting(engine: Engine) -> None:
    plan = load_plan(engine)
    assert (plan.base_credits, plan.flex_credits, plan.total_credits) == (
        Decimal("3900"),
        Decimal("3100"),
        Decimal("7000"),
    )
    assert plan.subscription_usd == Decimal("39")
    assert credit_usage_value(plan.total_credits, plan.usd_per_credit) == Decimal("70")
    assert (
        split_credit_usage(Decimal("4000"), plan.base_credits, plan.flex_credits).flex_used == 100
    )
    usage = split_credit_usage(Decimal("7000.5"), plan.base_credits, plan.flex_credits)
    assert (usage.base_used, usage.flex_used, usage.over_allowance, usage.remaining) == (
        Decimal("3900"),
        Decimal("3100"),
        Decimal("0.5"),
        Decimal("0"),
    )
    assert credit_usage_value(
        Decimal("123456789012345678901234567890"), Decimal("0.01")
    ) == Decimal("1234567890123456789012345678.90")

    updated = PlanSettings(
        base_credits=Decimal("100"), flex_credits=Decimal("50"), total_credits=Decimal("150")
    )
    save_plan(engine, updated, actor_id="operator")
    assert load_plan(engine) == updated
    with engine.connect() as connection:
        assert connection.execute(select(audit_logs.c.action)).scalars().all() == ["plan_updated"]
    with pytest.raises(ValidationError):
        PlanSettings.model_validate({"base_credits": 0.1})
    with pytest.raises(ValidationError):
        PlanSettings(total_credits=Decimal("6999"))
    with pytest.raises(ValidationError):
        save_plan(engine, updated.model_copy(update={"total_credits": Decimal("1")}), actor_id="op")
    assert load_plan(engine) == updated
    with pytest.raises(ValueError):
        credit_usage_value(Decimal("-1"), Decimal("0.01"))


def test_month_boundary_uses_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    prior = calendar_month(datetime(2027, 1, 1, 5, 29, 59, tzinfo=ist))
    assert prior.start == datetime(2026, 12, 1, tzinfo=UTC)
    assert prior.end == datetime(2027, 1, 1, tzinfo=UTC)
    current = calendar_month(datetime(2027, 1, 1, 5, 30, tzinfo=ist))
    assert current.start == prior.end
    assert calendar_month(datetime(2028, 2, 29, tzinfo=UTC)).end == datetime(2028, 3, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        calendar_month(datetime(2027, 1, 1))


def test_rates_preserve_historical_values_and_audit(engine: Engine) -> None:
    assert active_rate(engine) is None
    observed = datetime(2026, 12, 28, 12, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    first = save_manual_rate(
        engine, Decimal("83.123456789"), date(2026, 12, 28), observed, actor_id="operator"
    )
    second = save_manual_rate(
        engine, Decimal("85"), date(2026, 12, 29), observed + timedelta(days=1), actor_id="operator"
    )
    assert active_rate(engine) == second
    assert first.observed_at == observed.astimezone(UTC)
    conversion = convert_usd_to_inr(engine, Decimal("12.34"), exchange_rate_id=first.id)
    assert conversion.inr == Decimal("1025.74345677626")
    assert conversion.exchange_rate_id == first.id
    with engine.connect() as connection:
        assert connection.execute(select(audit_logs.c.action)).scalars().all() == [
            "exchange_rate_updated",
            "exchange_rate_updated",
        ]
        assert (
            connection.execute(
                text("SELECT typeof(rate) FROM exchange_rates WHERE id=:id"), {"id": first.id}
            ).scalar_one()
            == "text"
        )
    with pytest.raises(NoResultFound):
        convert_usd_to_inr(engine, Decimal("1"), exchange_rate_id="missing")
    with pytest.raises(ValueError):
        save_manual_rate(engine, Decimal("0"), date.today(), observed, actor_id="operator")
    with pytest.raises(ValueError):
        save_manual_rate(engine, Decimal("1"), date.today(), datetime.now(), actor_id="operator")


def test_rate_and_audit_are_atomic(engine: Engine) -> None:
    now = datetime.now(UTC)
    initial = save_manual_rate(engine, Decimal("80"), now.date(), now, actor_id="operator")

    def reject_audit(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if statement.startswith("INSERT INTO audit_logs"):
            raise RuntimeError("audit failure")

    event.listen(engine, "before_cursor_execute", reject_audit)
    try:
        with pytest.raises(RuntimeError, match="audit failure"):
            save_manual_rate(engine, Decimal("90"), now.date(), now, actor_id="operator")
        with pytest.raises(RuntimeError, match="audit failure"):
            save_plan(
                engine,
                PlanSettings(plan_name="Custom"),
                actor_id="operator",
            )
    finally:
        event.remove(engine, "before_cursor_execute", reject_audit)
    assert active_rate(engine) == initial
    assert load_plan(engine) == PlanSettings()
    with engine.connect() as connection:
        assert len(connection.execute(select(exchange_rates.c.id)).all()) == 1


def test_decimal_and_timestamp_validation_at_storage_boundary(engine: Engine) -> None:
    now = datetime.now(UTC)
    original = Decimal("83.123456789012345678901234567890123456")
    rate = save_manual_rate(engine, original, now.date(), now, actor_id="operator")
    assert active_rate(engine) == rate
    with pytest.raises(StatementError), engine.begin() as connection:
        connection.execute(
            exchange_rates.insert().values(
                id="invalid-rate",
                base_currency="USD",
                quote_currency="INR",
                rate=1.25,
                source="manual",
                source_observation_date=now.date(),
                observed_at=now,
                created_at=now,
                is_active=False,
            )
        )
    with pytest.raises(StatementError), engine.begin() as connection:
        connection.execute(
            usage_events.insert().values(
                id="invalid-time",
                source="unknown",
                event_name="span",
                event_time=datetime(2026, 12, 1),
                received_at=now,
                safe_attributes_json="{}",
                payload_hash="hash",
            )
        )


def test_schema_deduplication_and_foreign_keys(engine: Engine) -> None:
    now = datetime.now(UTC)
    payload = {
        "id": "event-1",
        "source": "copilot_cli",
        "event_name": "span",
        "event_time": now,
        "received_at": now,
        "safe_attributes_json": "{}",
        "payload_hash": "hash-1",
    }
    with engine.begin() as connection:
        connection.execute(usage_events.insert().values(**payload))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(usage_events.insert().values(**{**payload, "id": "event-2"}))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            billing_items.insert().values(id="item", snapshot_id="missing", extra_json="{}")
        )
    with engine.begin() as connection:
        connection.execute(
            usage_events.insert().values(
                **{**payload, "id": "span-1", "trace_id": "trace", "span_id": "span"}
            )
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            usage_events.insert().values(
                **{**payload, "id": "span-2", "trace_id": "trace", "span_id": "span"}
            )
        )
