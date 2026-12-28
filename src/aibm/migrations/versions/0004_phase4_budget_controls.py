"""Add Phase 4 budget control fields

Revision ID: 0004_phase4
Revises: 0003_otlp
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_phase4"
down_revision = "0003_otlp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_allocations",
        sa.Column("idempotency_key", sa.String(), nullable=True),
    )
    op.add_column(
        "agent_allocations",
        sa.Column("heartbeat_at", sa.String(length=27), nullable=True),
    )
    op.create_index(
        "uq_agent_allocations_idempotency",
        "agent_allocations",
        ["idempotency_key"],
        unique=True,
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_agent_allocations_idempotency",
        table_name="agent_allocations",
    )
    op.drop_column("agent_allocations", "heartbeat_at")
    op.drop_column("agent_allocations", "idempotency_key")
