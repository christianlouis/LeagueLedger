"""pub_webhooks: outbound webhooks per pub with a delivery outbox (#231).

Revision ID: 0016_pub_webhooks
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive: two new tables, nothing else changes. Skipped when the tables
already exist (a database built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0016_pub_webhooks'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "pub_webhooks" not in tables:
        op.create_table(
            "pub_webhooks",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pub_id", sa.Integer(), nullable=False),
            sa.Column("url", sa.String(length=500), nullable=False),
            sa.Column("secret", sa.String(length=80), nullable=False),
            sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_success_at", sa.DateTime(), nullable=True),
            sa.Column("last_failure_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.String(length=200), nullable=True),
            sa.ForeignKeyConstraint(["pub_id"], ["pubs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_pub_webhooks_id"), "pub_webhooks", ["id"], unique=False)
        op.create_index(op.f("ix_pub_webhooks_pub_id"), "pub_webhooks", ["pub_id"], unique=False)
    if "webhook_deliveries" not in tables:
        op.create_table(
            "webhook_deliveries",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("uuid", sa.String(length=36), nullable=False),
            sa.Column("webhook_id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=True),
            sa.Column("event_type", sa.String(length=40), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=12), nullable=False),
            sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.Column("last_status_code", sa.Integer(), nullable=True),
            sa.Column("last_error", sa.String(length=200), nullable=True),
            sa.ForeignKeyConstraint(["webhook_id"], ["pub_webhooks.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("uuid"),
        )
        for column in ("id", "webhook_id", "event_id", "status", "next_attempt_at", "created_at"):
            op.create_index(op.f(f"ix_webhook_deliveries_{column}"), "webhook_deliveries", [column], unique=False)


def downgrade() -> None:
    tables = _tables()
    if "webhook_deliveries" in tables:
        op.drop_table("webhook_deliveries")
    if "pub_webhooks" in tables:
        op.drop_table("pub_webhooks")
