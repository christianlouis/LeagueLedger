"""Web Push subscriptions (#181).

Revision ID: 0017_push_subscriptions
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive: one table ``push_subscriptions`` (one row per browser that opted in
to push notifications). Nothing existing changes; downgrade drops the table.

Parallel branches use 0016/0018/0020: when they are merged, ``down_revision``
here is re-chained onto whatever is the head at that time.

Looked up by name first, so a database built by ``create_all`` (where the
table already exists) is left alone.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0017_push_subscriptions'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "push_subscriptions"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("endpoint_hash", sa.String(length=64), nullable=False),
        sa.Column("p256dh", sa.String(length=200), nullable=False),
        sa.Column("auth", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("endpoint_hash"),
    )
    op.create_index("ix_push_subscriptions_user_id", TABLE, ["user_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
