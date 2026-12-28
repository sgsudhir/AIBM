import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from sqlalchemy import Engine, select

from aibm.models import billing_items, billing_snapshots, model_usage, sessions

ExportKind = Literal["sessions", "model_usage", "billing_items"]


def export_csv(
    engine: Engine,
    kind: ExportKind,
    *,
    start: date,
    end: date,
) -> str:
    if start > end:
        raise ValueError("Start date must not be after end date")
    if end == date.max:
        raise ValueError("End date is outside the supported range")
    start_time = datetime.combine(start, time.min, tzinfo=UTC)
    end_time = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
    if kind == "sessions":
        statement = select(
            sessions.c.id,
            sessions.c.started_at,
            sessions.c.source,
            sessions.c.model_summary,
            sessions.c.input_tokens,
            sessions.c.output_tokens,
            sessions.c.cached_tokens,
            sessions.c.estimated_credits,
            sessions.c.estimated_credits_available,
        ).where(sessions.c.started_at >= start_time, sessions.c.started_at < end_time)
        provenance = "otel_estimate"
    elif kind == "model_usage":
        statement = select(
            model_usage.c.model,
            model_usage.c.source,
            model_usage.c.period_start,
            model_usage.c.period_end,
            model_usage.c.input_tokens,
            model_usage.c.output_tokens,
            model_usage.c.cached_tokens,
            model_usage.c.estimated_credits,
        ).where(model_usage.c.period_start >= start_time, model_usage.c.period_start < end_time)
        provenance = "otel_estimate"
    else:
        statement = (
            select(
                billing_snapshots.c.fetched_at,
                billing_snapshots.c.period_year,
                billing_snapshots.c.period_month,
                billing_items.c.product,
                billing_items.c.sku,
                billing_items.c.model,
                billing_items.c.unit_type,
                billing_items.c.gross_quantity,
                billing_items.c.discount_quantity,
                billing_items.c.net_quantity,
                billing_items.c.gross_amount,
                billing_items.c.discount_amount,
                billing_items.c.net_amount,
                billing_items.c.token_input,
                billing_items.c.token_output,
            )
            .join(billing_snapshots, billing_items.c.snapshot_id == billing_snapshots.c.id)
            .where(
                billing_snapshots.c.period_year * 12 + billing_snapshots.c.period_month
                >= start.year * 12 + start.month,
                billing_snapshots.c.period_year * 12 + billing_snapshots.c.period_month
                <= end.year * 12 + end.month,
            )
        )
        provenance = "github_official"
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    with engine.connect() as connection:
        result = connection.execute(statement)
        writer.writerow(["data_source", *result.keys()])
        for row in result:
            values = []
            for value in row:
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'" + value
                values.append(value)
            writer.writerow([provenance, *values])
    return output.getvalue()
