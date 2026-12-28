from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    or_,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class DecimalText(TypeDecorator[Decimal]):
    """Persist finite Decimals as text without SQLite numeric coercion."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError("A finite Decimal is required")
        return str(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        result = Decimal(value)
        if not result.is_finite():
            raise ValueError("Stored decimal is not finite")
        return result


class UTCDateTime(TypeDecorator[datetime]):
    """Persist aware instants in a consistent, sortable UTC representation."""

    impl = String(27)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("A timezone-aware datetime is required")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def process_result_value(self, value: str | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        result = datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("Stored timestamp is not timezone-aware")
        return result.astimezone(UTC)


metadata = MetaData()

usage_events = Table(
    "usage_events",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("source", String, nullable=False),
    Column("service_name", String),
    Column("trace_id", String),
    Column("span_id", String),
    Column("parent_span_id", String),
    Column("event_name", String, nullable=False),
    Column("event_time", UTCDateTime(), nullable=False),
    Column("received_at", UTCDateTime(), nullable=False),
    Column("model", String),
    Column("operation", String),
    Column("tool_name", String),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("cached_tokens", Integer),
    Column("duration_ms", Integer),
    Column("safe_attributes_json", Text, nullable=False),
    Column("payload_hash", String, nullable=False),
)
Index(
    "uq_usage_events_span",
    usage_events.c.source,
    usage_events.c.trace_id,
    usage_events.c.span_id,
    usage_events.c.event_name,
    unique=True,
    sqlite_where=and_(usage_events.c.trace_id.is_not(None), usage_events.c.span_id.is_not(None)),
)
Index(
    "uq_usage_events_payload",
    usage_events.c.source,
    usage_events.c.payload_hash,
    unique=True,
    sqlite_where=or_(usage_events.c.trace_id.is_(None), usage_events.c.span_id.is_(None)),
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("external_session_id", String),
    Column("source", String, nullable=False),
    Column("project_key", String),
    Column("agent_name", String),
    Column("model_summary", String),
    Column("started_at", UTCDateTime()),
    Column("last_seen_at", UTCDateTime(), nullable=False),
    Column("ended_at", UTCDateTime()),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cached_tokens", Integer, nullable=False),
    Column("estimated_credits", DecimalText(), nullable=False),
    Column("estimated_credits_available", Boolean, nullable=False, server_default="0"),
    Column("attribution_confidence", String, nullable=False),
    Column("status", String, nullable=False),
)
Index(
    "uq_sessions_source_external",
    sessions.c.source,
    sessions.c.external_session_id,
    unique=True,
    sqlite_where=sessions.c.external_session_id.is_not(None),
)

otel_metric_points = Table(
    "otel_metric_points",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("source", String, nullable=False),
    Column("service_name", String),
    Column("metric_name", String, nullable=False),
    Column("metric_type", String, nullable=False),
    Column("unit", String),
    Column("start_time", UTCDateTime()),
    Column("event_time", UTCDateTime(), nullable=False),
    Column("received_at", UTCDateTime(), nullable=False),
    Column("temporality", Integer),
    Column("monotonic", Boolean),
    Column("value_json", Text, nullable=False),
    Column("safe_attributes_json", Text, nullable=False),
    Column("payload_hash", String(64), nullable=False, unique=True),
)

model_usage = Table(
    "model_usage",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("session_id", String(36), ForeignKey("sessions.id")),
    Column("source", String, nullable=False),
    Column("model", String, nullable=False),
    Column("period_start", UTCDateTime(), nullable=False),
    Column("period_end", UTCDateTime(), nullable=False),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cached_tokens", Integer, nullable=False),
    Column("estimated_credits", DecimalText(), nullable=False),
    Column("aggregation_version", Integer, nullable=False),
)

exchange_rates = Table(
    "exchange_rates",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("base_currency", String(3), nullable=False),
    Column("quote_currency", String(3), nullable=False),
    Column("rate", DecimalText(), nullable=False),
    Column("source", String, nullable=False),
    Column("source_observation_date", Date, nullable=False),
    Column("observed_at", UTCDateTime(), nullable=False),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("is_active", Boolean, nullable=False),
    CheckConstraint("base_currency = 'USD' AND quote_currency = 'INR'", name="ck_fx_currencies"),
)
Index(
    "uq_exchange_rates_active_pair",
    exchange_rates.c.base_currency,
    exchange_rates.c.quote_currency,
    unique=True,
    sqlite_where=exchange_rates.c.is_active.is_(True),
)

billing_snapshots = Table(
    "billing_snapshots",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("account_login", String, nullable=False),
    Column("period_year", Integer, nullable=False),
    Column("period_month", Integer, nullable=False),
    Column("fetched_at", UTCDateTime(), nullable=False),
    Column("http_status", Integer),
    Column("api_version", String, nullable=False),
    Column("response_sha256", String),
    Column("raw_response_json", Text),
    Column("status", String, nullable=False),
    Column("error_code", String),
    Column("error_message_safe", Text),
    Column("exchange_rate_id", String(36), ForeignKey("exchange_rates.id")),
    CheckConstraint("period_month BETWEEN 1 AND 12", name="ck_billing_snapshot_month"),
)

billing_items = Table(
    "billing_items",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("snapshot_id", String(36), ForeignKey("billing_snapshots.id"), nullable=False),
    Column("product", String),
    Column("sku", String),
    Column("model", String),
    Column("unit_type", String),
    Column("price_per_unit", DecimalText()),
    Column("gross_quantity", DecimalText()),
    Column("gross_amount", DecimalText()),
    Column("discount_quantity", DecimalText()),
    Column("discount_amount", DecimalText()),
    Column("net_quantity", DecimalText()),
    Column("net_amount", DecimalText()),
    Column("token_input", Integer),
    Column("token_output", Integer),
    Column("token_image_input", Integer),
    Column("token_image_output", Integer),
    Column("token_cache_read", Integer),
    Column("token_cache_write", Integer),
    Column("extra_json", Text, nullable=False),
)

budgets = Table(
    "budgets",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String, nullable=False),
    Column("period_type", String, nullable=False),
    Column("limit_credits", DecimalText(), nullable=False),
    Column("warning_percent", DecimalText(), nullable=False),
    Column("restrict_percent", DecimalText(), nullable=False),
    Column("approval_percent", DecimalText(), nullable=False),
    Column("hard_stop_percent", DecimalText(), nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
)

agent_allocations = Table(
    "agent_allocations",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("agent_id", String, nullable=False),
    Column("project_key", String),
    Column("requested_credits", DecimalText(), nullable=False),
    Column("reserved_credits", DecimalText(), nullable=False),
    Column("consumed_estimate_credits", DecimalText()),
    Column("status", String, nullable=False),
    Column("purpose", Text, nullable=False),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("expires_at", UTCDateTime(), nullable=False),
    Column("hard_expires_at", UTCDateTime()),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("idempotency_key", String),
    Column("heartbeat_at", UTCDateTime()),
)
Index(
    "uq_agent_allocations_idempotency",
    agent_allocations.c.idempotency_key,
    unique=True,
    sqlite_where=agent_allocations.c.idempotency_key.is_not(None),
)

settings = Table(
    "settings",
    metadata,
    Column("key", String, primary_key=True),
    Column("value_json", Text, nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
)

audit_logs = Table(
    "audit_logs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("actor_type", String, nullable=False),
    Column("actor_id", String, nullable=False),
    Column("action", String, nullable=False),
    Column("resource_type", String, nullable=False),
    Column("resource_id", String),
    Column("result", String, nullable=False),
    Column("reason_code", String),
    Column("metadata_json", Text, nullable=False),
)

backup_history = Table(
    "backup_history",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("filename", String, nullable=False),
    Column("backup_type", String, nullable=False),
    Column("size_bytes", Integer),
    Column("sha256", String),
    Column("status", String, nullable=False),
    Column("schema_version", String),
    Column("triggered_by", String, nullable=False),
    Column("error_message_safe", Text),
)
