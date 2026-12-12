"""push_subscriptions: Web Push opt-in per device (#279).

Revision ID: 0021_push_subscriptions
Revises: 0020_pub_lead_language
Create Date: 2026-12-12

Additive: two new tables, nothing else changes. Skipped when the tables
already exist (a database built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0021_push_subscriptions'
down_revision: str | Sequence[str] | None = '0020_pub_lead_language'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "push_subscriptions" not in tables:
        op.create_table(
            "push_subscriptions",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("endpoint", sa.Text(), nullable=False),
            sa.Column("endpoint_hash", sa.String(length=64), nullable=False),
            sa.Column("p256dh", sa.String(length=200), nullable=False),
            sa.Column("auth", sa.String(length=100), nullable=False),
            sa.Column("user_agent", sa.String(length=200), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_success_at", sa.DateTime(), nullable=True),
            sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("endpoint_hash"),
        )
        op.create_index("ix_push_subscriptions_id", "push_subscriptions", ["id"])
        op.create_index("ix_push_subscriptions_user_id", "push_subscriptions", ["user_id"])
    if "push_deliveries" not in tables:
        op.create_table(
            "push_deliveries",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "event_id", name="uq_push_delivery_user_event"),
        )
        op.create_index("ix_push_deliveries_id", "push_deliveries", ["id"])
        op.create_index("ix_push_deliveries_user_id", "push_deliveries", ["user_id"])
        op.create_index("ix_push_deliveries_event_id", "push_deliveries", ["event_id"])


def downgrade() -> None:
    tables = _tables()
    if "push_deliveries" in tables:
        op.drop_table("push_deliveries")
    if "push_subscriptions" in tables:
        op.drop_table("push_subscriptions")
