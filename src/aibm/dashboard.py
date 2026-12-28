from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, desc, func, select

from aibm.accounting import add_exact, calendar_month
from aibm.models import (
    agent_allocations,
    billing_items,
    billing_snapshots,
    otel_metric_points,
    sessions,
    usage_events,
)
from aibm.models import (
    model_usage as model_usage_table,
)


def daily_usage(engine: Engine, *, at: datetime | None = None) -> dict[str, object]:
    now = at or datetime.now(UTC)
    period = calendar_month(now)
    with engine.connect() as connection:
        snapshot = (
            connection.execute(
                select(billing_snapshots)
                .where(
                    billing_snapshots.c.period_year == period.start.year,
                    billing_snapshots.c.period_month == period.start.month,
                    billing_snapshots.c.status == "current",
                )
                .order_by(desc(billing_snapshots.c.fetched_at))
                .limit(1)
            )
            .mappings()
            .first()
        )

        official_rows: Sequence[Any] = []
        if snapshot is not None:
            official_rows = connection.execute(
                select(
                    billing_items.c.model,
                    billing_items.c.gross_quantity,
                    billing_items.c.discount_quantity,
                    billing_items.c.net_quantity,
                    billing_items.c.net_amount,
                ).where(billing_items.c.snapshot_id == snapshot["id"])
            ).all()

        estimated_rows = connection.execute(
            select(
                func.strftime("%Y-%m-%d", usage_events.c.event_time).label("day"),
                func.count().label("events"),
                func.coalesce(func.sum(usage_events.c.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(usage_events.c.output_tokens), 0).label("output_tokens"),
            )
            .where(
                usage_events.c.event_time >= period.start,
                usage_events.c.event_time < period.end,
            )
            .group_by(func.strftime("%Y-%m-%d", usage_events.c.event_time))
            .order_by("day")
        ).all()

    official = Decimal(0)
    discounted = Decimal(0)
    billable = Decimal(0)
    billable_amount = Decimal(0)
    for _model, quantity, discounted_quantity, net_quantity, net_amount in official_rows:
        if quantity is not None:
            official = add_exact(official, quantity)
        if discounted_quantity is not None:
            discounted = add_exact(discounted, discounted_quantity)
        if net_quantity is not None:
            billable = add_exact(billable, net_quantity)
        if net_amount is not None:
            billable_amount = add_exact(billable_amount, net_amount)

    return {
        "period": period.start.strftime("%Y-%m"),
        "official": {
            "reported_credits": str(official),
            "discounted_credits": str(discounted),
            "net_billable_credits": str(billable),
            "net_billable_amount_usd": str(billable_amount),
            "snapshot_fetched_at": snapshot["fetched_at"] if snapshot is not None else None,
        },
        "estimated": [
            {
                "day": row.day,
                "events": row.events,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
            }
            for row in estimated_rows
        ],
    }


def model_usage(engine: Engine, *, at: datetime | None = None) -> dict[str, object]:
    period = calendar_month(at or datetime.now(UTC))
    with engine.connect() as connection:
        snapshot_id = connection.execute(
            select(billing_snapshots.c.id)
            .where(
                billing_snapshots.c.period_year == period.start.year,
                billing_snapshots.c.period_month == period.start.month,
                billing_snapshots.c.status == "current",
            )
            .order_by(desc(billing_snapshots.c.fetched_at))
            .limit(1)
        ).scalar_one_or_none()
        billing = connection.execute(
            select(
                billing_items.c.model,
                billing_items.c.gross_quantity,
                billing_items.c.discount_quantity,
                billing_items.c.net_quantity,
                billing_items.c.net_amount,
            ).where(billing_items.c.snapshot_id == snapshot_id, billing_items.c.model.is_not(None))
        ).all()
        telemetry = connection.execute(
            select(
                model_usage_table.c.model,
                model_usage_table.c.input_tokens,
                model_usage_table.c.output_tokens,
                model_usage_table.c.estimated_credits,
            ).where(
                model_usage_table.c.period_start >= period.start,
                model_usage_table.c.period_start < period.end,
            )
        ).all()

    official: dict[str, tuple[Decimal, Decimal, Decimal, Decimal]] = {}
    for row in billing:
        if row.model is not None:
            gross, discounted, billable, billed_amount = official.get(
                row.model,
                (Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
            )
            official[row.model] = (
                add_exact(gross, row.gross_quantity or Decimal(0)),
                add_exact(discounted, row.discount_quantity or Decimal(0)),
                add_exact(billable, row.net_quantity or Decimal(0)),
                add_exact(billed_amount, row.net_amount or Decimal(0)),
            )
    estimated: dict[str, tuple[int, int, Decimal]] = {}
    for row in telemetry:
        inputs, outputs, credits = estimated.get(row.model, (0, 0, Decimal(0)))
        estimated[row.model] = (
            inputs + row.input_tokens,
            outputs + row.output_tokens,
            add_exact(credits, row.estimated_credits),
        )
    return {
        "official": [
            {
                "model": model,
                "gross_quantity": str(values[0]),
                "discount_quantity": str(values[1]),
                "net_quantity": str(values[2]),
                "net_amount": str(values[3]),
            }
            for model, values in sorted(
                official.items(),
                key=lambda item: item[1][0],
                reverse=True,
            )
        ],
        "estimated": [
            {
                "model": model,
                "input_tokens": values[0],
                "output_tokens": values[1],
                "estimated_credits": str(values[2]),
            }
            for model, values in sorted(
                estimated.items(), key=lambda item: item[1][0], reverse=True
            )
        ],
    }


def agent_usage(engine: Engine) -> list[dict[str, object]]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(
                agent_allocations.c.agent_id,
                agent_allocations.c.status,
                func.count().label("allocations"),
                func.coalesce(func.sum(agent_allocations.c.reserved_credits), 0).label(
                    "reserved_credits"
                ),
                func.coalesce(func.sum(agent_allocations.c.consumed_estimate_credits), 0).label(
                    "consumed_estimate_credits"
                ),
            )
            .group_by(agent_allocations.c.agent_id, agent_allocations.c.status)
            .order_by(agent_allocations.c.agent_id, agent_allocations.c.status)
        ).all()
    return [
        {
            "agent_id": row.agent_id,
            "status": row.status,
            "allocations": row.allocations,
            "reserved_credits": str(row.reserved_credits),
            "consumed_estimate_credits": str(row.consumed_estimate_credits),
        }
        for row in rows
    ]


def last_telemetry_received(engine: Engine) -> datetime | None:
    with engine.connect() as connection:
        event_time = connection.execute(select(func.max(usage_events.c.received_at))).scalar_one()
        metric_time = connection.execute(
            select(func.max(otel_metric_points.c.received_at))
        ).scalar_one()
    return max((value for value in (event_time, metric_time) if value is not None), default=None)


def session_list(
    engine: Engine,
    *,
    limit: int = 100,
    source: str | None = None,
) -> list[dict[str, object]]:
    limit = min(max(limit, 1), 500)
    statement = select(sessions).order_by(desc(sessions.c.last_seen_at)).limit(limit)
    if source:
        statement = statement.where(sessions.c.source == source)
    with engine.connect() as connection:
        rows = connection.execute(statement).mappings().all()
    return [dict(row) for row in rows]


def session_detail(engine: Engine, session_id: str) -> dict[str, object] | None:
    with engine.connect() as connection:
        session = (
            connection.execute(select(sessions).where(sessions.c.id == session_id))
            .mappings()
            .first()
        )
        if session is None:
            return None
        event_statement = select(
            usage_events.c.id,
            usage_events.c.event_name,
            usage_events.c.event_time,
            usage_events.c.model,
            usage_events.c.operation,
            usage_events.c.tool_name,
            usage_events.c.input_tokens,
            usage_events.c.output_tokens,
            usage_events.c.duration_ms,
            usage_events.c.trace_id,
            usage_events.c.span_id,
        ).where(usage_events.c.source == session["source"])
        if session["started_at"] is not None:
            event_statement = event_statement.where(
                usage_events.c.event_time >= session["started_at"]
            )
        events = (
            connection.execute(event_statement.order_by(usage_events.c.event_time).limit(500))
            .mappings()
            .all()
        )
    return {"session": dict(session), "events": [dict(row) for row in events]}
