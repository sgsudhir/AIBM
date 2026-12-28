"""Add telemetry observations and session ingestion constraints."""

import sqlalchemy as sa
from alembic import op

revision = "0003_otlp"
down_revision = "0002_phase1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column("estimated_credits_available", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_index(
        "uq_sessions_source_external",
        "sessions",
        ["source", "external_session_id"],
        unique=True,
        sqlite_where=sa.text("external_session_id IS NOT NULL"),
    )
    op.create_table(
        "otel_metric_points",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("service_name", sa.String()),
        sa.Column("metric_name", sa.String(), nullable=False),
        sa.Column("metric_type", sa.String(), nullable=False),
        sa.Column("unit", sa.String()),
        sa.Column("start_time", sa.String(27)),
        sa.Column("event_time", sa.String(27), nullable=False),
        sa.Column("received_at", sa.String(27), nullable=False),
        sa.Column("temporality", sa.Integer()),
        sa.Column("monotonic", sa.Boolean()),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("safe_attributes_json", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False, unique=True),
    )


def downgrade() -> None:
    raise NotImplementedError("Downgrading telemetry data is not supported")
