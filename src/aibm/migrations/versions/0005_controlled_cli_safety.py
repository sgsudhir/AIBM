"""Bound allocation heartbeats and preserve unknown usage

Revision ID: 0005_cli_safety
Revises: 0004_phase4
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_cli_safety"
down_revision = "0004_phase4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_allocations") as batch_op:
        batch_op.add_column(sa.Column("hard_expires_at", sa.String(length=27), nullable=True))
        batch_op.alter_column(
            "consumed_estimate_credits",
            existing_type=sa.Text(),
            nullable=True,
        )
    op.execute("UPDATE agent_allocations SET hard_expires_at = expires_at")


def downgrade() -> None:
    unknown_usage = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM agent_allocations WHERE consumed_estimate_credits IS NULL LIMIT 1"
            )
        )
        .first()
    )
    if unknown_usage is not None:
        raise RuntimeError(
            "Cannot downgrade while allocations contain unknown consumption estimates"
        )
    with op.batch_alter_table("agent_allocations") as batch_op:
        batch_op.alter_column(
            "consumed_estimate_credits",
            existing_type=sa.Text(),
            nullable=False,
        )
        batch_op.drop_column("hard_expires_at")
