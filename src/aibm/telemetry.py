import hashlib
import json
import math
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, and_, case, func
from sqlalchemy.dialects.sqlite import insert

from aibm.models import otel_metric_points, sessions, usage_events
from aibm.privacy import contains_secret

IDENTIFIER = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")
UNIT = re.compile(r"^[A-Za-z0-9_{}.%^-]{1,32}$")
SENSITIVE = re.compile(
    r"prompt|message|content|completion|response\.text|argument|result|"
    r"password|secret|credential|authorization|cookie|api.?key|"
    r"identity|enduser|user\.|host\.|path|directory|workspace|repository|remote|branch|"
    r"description|instruction|definition|exception|stacktrace",
    re.IGNORECASE,
)
TEXT_ATTRIBUTES = {
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.tool.name",
    "gen_ai.conversation.id",
    "gen_ai.agent.name",
    "aibm.allocation.id",
    "service.name",
    "service.version",
}
EVENT_NAMES = {
    "github.copilot.hook.start",
    "github.copilot.hook.end",
    "github.copilot.hook.error",
    "github.copilot.session.truncation",
    "github.copilot.session.compaction_start",
    "github.copilot.session.compaction_complete",
    "github.copilot.skill.invoked",
    "github.copilot.session.shutdown",
    "github.copilot.session.abort",
    "gen_ai.client.operation.exception",
}
NUMERIC_ATTRIBUTE = re.compile(
    r"(?:^|[._])(?:count|duration|tokens|token_count|input_tokens|output_tokens|"
    r"cached_tokens|nano_aiu|turn_count|status_code|success|cost)$"
)
MAX_ATTRIBUTES = 128
MAX_RECORDS = 10000


class InvalidTelemetry(ValueError):
    pass


def identifier(value: Any, secrets: tuple[str, ...] = ()) -> str | None:
    if (
        isinstance(value, str)
        and IDENTIFIER.fullmatch(value)
        and not SENSITIVE.search(value)
        and not contains_secret(value, secrets)
    ):
        return value
    return None


def safe_attributes(
    attributes: Any, secrets: tuple[str, ...] = ()
) -> dict[str, str | int | float | bool]:
    result: dict[str, str | int | float | bool] = {}
    for attribute in attributes:
        if len(result) >= MAX_ATTRIBUTES:
            break
        key = attribute.key
        if not identifier(key, secrets) or SENSITIVE.search(key):
            continue
        kind = attribute.value.WhichOneof("value")
        if kind == "string_value" and key in TEXT_ATTRIBUTES:
            value = identifier(attribute.value.string_value, secrets)
            if value is not None:
                result[key] = value
        elif kind == "int_value" and NUMERIC_ATTRIBUTE.search(key):
            result[key] = attribute.value.int_value
        elif kind == "bool_value" and NUMERIC_ATTRIBUTE.search(key):
            result[key] = attribute.value.bool_value
        elif (
            kind == "double_value"
            and NUMERIC_ATTRIBUTE.search(key)
            and math.isfinite(attribute.value.double_value)
        ):
            result[key] = attribute.value.double_value
    return result


def timestamp(nanoseconds: int) -> datetime:
    if nanoseconds <= 0:
        raise InvalidTelemetry("Missing event timestamp")
    try:
        seconds, nanos = divmod(nanoseconds, 1_000_000_000)
        return datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=nanos // 1000)
    except (OverflowError, OSError, ValueError) as exc:
        raise InvalidTelemetry("Invalid event timestamp") from exc


def source_for(service: str | None) -> str:
    return {
        "aibm-copilot-cli": "copilot_cli",
        "aibm-vscode-agent-host": "vscode_agent_host",
        "copilot-chat": "vscode_extension",
    }.get(service or "", "unknown")


def digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _text(attributes: dict[str, Any], key: str) -> str | None:
    value = attributes.get(key)
    return value if isinstance(value, str) else None


def _count(attributes: dict[str, Any], key: str) -> int | None:
    value = attributes.get(key)
    if type(value) is int and 0 <= value <= 2**63 - 1:
        return value
    return None


def _span_id(value: bytes, length: int, *, required: bool) -> str | None:
    if not value and not required:
        return None
    if len(value) != length or not any(value):
        raise InvalidTelemetry("Invalid trace or span identifier")
    return value.hex()


def ingest_traces(engine: Engine, request: Any, *, secrets: tuple[str, ...] = ()) -> int:
    rejected = 0
    count = sum(
        1 + len(span.events)
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    )
    if count > MAX_RECORDS:
        raise InvalidTelemetry("Too many spans")
    received_at = datetime.now(UTC)
    with engine.begin() as connection:
        for resource in request.resource_spans:
            resource_attrs = safe_attributes(resource.resource.attributes, secrets)
            service = _text(resource_attrs, "service.name")
            source = source_for(service)
            allocation_id = _text(resource_attrs, "aibm.allocation.id")
            for scope in resource.scope_spans:
                for span in scope.spans:
                    try:
                        trace_id = _span_id(span.trace_id, 16, required=True)
                        span_id = _span_id(span.span_id, 8, required=True)
                        parent_id = _span_id(span.parent_span_id, 8, required=False)
                        start = timestamp(span.start_time_unix_nano)
                        end = timestamp(span.end_time_unix_nano)
                        if span.end_time_unix_nano < span.start_time_unix_nano:
                            raise InvalidTelemetry("Invalid span duration")
                        event_times = [timestamp(event.time_unix_nano) for event in span.events]
                    except InvalidTelemetry:
                        rejected += 1
                        continue
                    attrs = safe_attributes(span.attributes, secrets)
                    if allocation_id is not None:
                        attrs["aibm.allocation.id"] = allocation_id
                    operation = _text(attrs, "gen_ai.operation.name")
                    event_name = "otel.span"
                    model = _text(attrs, "gen_ai.response.model") or _text(
                        attrs, "gen_ai.request.model"
                    )
                    input_tokens = _count(attrs, "gen_ai.usage.input_tokens")
                    output_tokens = _count(attrs, "gen_ai.usage.output_tokens")
                    cached_tokens = _count(attrs, "gen_ai.usage.cache_read.input_tokens")
                    safe_json = json.dumps(attrs, sort_keys=True, separators=(",", ":"))
                    payload_hash = digest(
                        [source, trace_id, span_id, event_name, span.start_time_unix_nano]
                    )
                    result = connection.execute(
                        insert(usage_events)
                        .values(
                            id=str(uuid4()),
                            source=source,
                            service_name=service,
                            trace_id=trace_id,
                            span_id=span_id,
                            parent_span_id=parent_id,
                            event_name=event_name,
                            event_time=start,
                            received_at=received_at,
                            model=model,
                            operation=operation,
                            tool_name=_text(attrs, "gen_ai.tool.name"),
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            cached_tokens=cached_tokens,
                            duration_ms=(span.end_time_unix_nano - span.start_time_unix_nano)
                            // 1_000_000,
                            safe_attributes_json=safe_json,
                            payload_hash=payload_hash,
                        )
                        .on_conflict_do_nothing()
                    )
                    for index, (span_event, event_time) in enumerate(
                        zip(span.events, event_times, strict=True)
                    ):
                        safe_event_name = (
                            span_event.name if span_event.name in EVENT_NAMES else "otel.event"
                        )
                        event_attrs = safe_attributes(span_event.attributes, secrets)
                        event_key = f"event.{index}.{safe_event_name}"
                        connection.execute(
                            insert(usage_events)
                            .values(
                                id=str(uuid4()),
                                source=source,
                                service_name=service,
                                trace_id=trace_id,
                                span_id=span_id,
                                parent_span_id=parent_id,
                                event_name=event_key,
                                event_time=event_time,
                                received_at=received_at,
                                safe_attributes_json=json.dumps(
                                    event_attrs, sort_keys=True, separators=(",", ":")
                                ),
                                payload_hash=digest(
                                    [
                                        source,
                                        trace_id,
                                        span_id,
                                        index,
                                        span_event.time_unix_nano,
                                        safe_event_name,
                                    ]
                                ),
                            )
                            .on_conflict_do_nothing()
                        )
                    conversation = _text(attrs, "gen_ai.conversation.id")
                    if not result.rowcount or conversation is None:
                        continue
                    is_chat = operation == "chat"
                    row = insert(sessions).values(
                        id=str(uuid4()),
                        external_session_id=conversation,
                        source=source,
                        started_at=start,
                        last_seen_at=end,
                        input_tokens=input_tokens or 0 if is_chat else 0,
                        output_tokens=output_tokens or 0 if is_chat else 0,
                        cached_tokens=cached_tokens or 0 if is_chat else 0,
                        estimated_credits=Decimal(0),
                        estimated_credits_available=False,
                        attribution_confidence="direct",
                        status="unknown",
                    )
                    updated = connection.execute(
                        row.on_conflict_do_update(
                            index_elements=[sessions.c.source, sessions.c.external_session_id],
                            index_where=sessions.c.external_session_id.is_not(None),
                            set_={
                                "started_at": case(
                                    (sessions.c.started_at.is_(None), row.excluded.started_at),
                                    else_=func.min(sessions.c.started_at, row.excluded.started_at),
                                ),
                                "last_seen_at": func.max(
                                    sessions.c.last_seen_at, row.excluded.last_seen_at
                                ),
                                "input_tokens": sessions.c.input_tokens + row.excluded.input_tokens,
                                "output_tokens": sessions.c.output_tokens
                                + row.excluded.output_tokens,
                                "cached_tokens": sessions.c.cached_tokens
                                + row.excluded.cached_tokens,
                            },
                            where=and_(
                                sessions.c.input_tokens
                                <= 2**63 - 1 - (input_tokens or 0 if is_chat else 0),
                                sessions.c.output_tokens
                                <= 2**63 - 1 - (output_tokens or 0 if is_chat else 0),
                                sessions.c.cached_tokens
                                <= 2**63 - 1 - (cached_tokens or 0 if is_chat else 0),
                            ),
                        )
                    )
                    if not updated.rowcount:
                        raise InvalidTelemetry("Session token count exceeds storage limit")
    return rejected


def _metric_value(point: Any, metric_type: str) -> dict[str, Any]:
    if metric_type not in {"gauge", "sum", "histogram"}:
        raise InvalidTelemetry("Unsupported metric type")
    if point.flags & 1:
        return {"no_recorded_value": True}
    if metric_type in {"gauge", "sum"}:
        kind = point.WhichOneof("value")
        if kind not in {"as_int", "as_double"}:
            raise InvalidTelemetry("Missing metric value")
        value = getattr(point, kind)
        if isinstance(value, float) and not math.isfinite(value):
            raise InvalidTelemetry("Non-finite metric value")
        return {"value": value}
    if metric_type == "histogram":
        if len(point.bucket_counts) > 256 or len(point.explicit_bounds) > 255:
            raise InvalidTelemetry("Histogram exceeds bounds")
        histogram: dict[str, Any] = {
            "count": point.count,
            "bucket_counts": list(point.bucket_counts),
            "explicit_bounds": list(point.explicit_bounds),
        }
        for field in ("sum", "min", "max"):
            if point.HasField(field):
                histogram[field] = getattr(point, field)
        try:
            json.dumps(histogram, allow_nan=False)
        except ValueError as exc:
            raise InvalidTelemetry("Non-finite metric value") from exc
        return histogram
    raise InvalidTelemetry("Unsupported metric type")


def ingest_metrics(engine: Engine, request: Any, *, secrets: tuple[str, ...] = ()) -> int:
    rejected = 0
    count = 0
    received_at = datetime.now(UTC)
    with engine.begin() as connection:
        for resource in request.resource_metrics:
            resource_attrs = safe_attributes(resource.resource.attributes, secrets)
            service = _text(resource_attrs, "service.name")
            source = source_for(service)
            allocation_id = _text(resource_attrs, "aibm.allocation.id")
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    metric_type = metric.WhichOneof("data")
                    if metric_type is None:
                        raise InvalidTelemetry("Metric has no data")
                    data = getattr(metric, metric_type)
                    count += len(data.data_points)
                    if count > MAX_RECORDS:
                        raise InvalidTelemetry("Too many metric points")
                    for point in data.data_points:
                        try:
                            name = identifier(metric.name, secrets)
                            if name is None:
                                raise InvalidTelemetry("Invalid metric name")
                            event_time = timestamp(point.time_unix_nano)
                            start = (
                                timestamp(point.start_time_unix_nano)
                                if point.start_time_unix_nano
                                else None
                            )
                            if start and start > event_time:
                                raise InvalidTelemetry("Invalid metric interval")
                            value = _metric_value(point, metric_type)
                            attrs = safe_attributes(point.attributes, secrets)
                            if allocation_id is not None:
                                attrs["aibm.allocation.id"] = allocation_id
                            temporality = (
                                data.aggregation_temporality
                                if metric_type in {"sum", "histogram"}
                                else None
                            )
                            monotonic = data.is_monotonic if metric_type == "sum" else None
                            unit = (
                                metric.unit
                                if UNIT.fullmatch(metric.unit)
                                and not contains_secret(metric.unit, secrets)
                                else None
                            )
                            scope_name = identifier(scope.scope.name, secrets)
                            point_hash = digest(
                                [
                                    source,
                                    service,
                                    resource_attrs,
                                    scope_name,
                                    name,
                                    metric_type,
                                    unit,
                                    point.start_time_unix_nano,
                                    point.time_unix_nano,
                                    temporality,
                                    monotonic,
                                    value,
                                    attrs,
                                ]
                            )
                        except InvalidTelemetry:
                            rejected += 1
                            continue
                        connection.execute(
                            insert(otel_metric_points)
                            .values(
                                id=str(uuid4()),
                                source=source,
                                service_name=service,
                                metric_name=name,
                                metric_type=metric_type,
                                unit=unit,
                                start_time=start,
                                event_time=event_time,
                                received_at=received_at,
                                temporality=temporality,
                                monotonic=monotonic,
                                value_json=json.dumps(
                                    value, sort_keys=True, separators=(",", ":"), allow_nan=False
                                ),
                                safe_attributes_json=json.dumps(
                                    attrs, sort_keys=True, separators=(",", ":")
                                ),
                                payload_hash=point_hash,
                            )
                            .on_conflict_do_nothing()
                        )
    return rejected
