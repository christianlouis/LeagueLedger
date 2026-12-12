"""Outgoing webhooks for published quiz nights (#231).

Revision ID: 0019_outgoing_webhooks
Revises: 0016_api_tokens
Create Date: 2026-12-12

Additive, two new tables:

* ``pub_webhooks``: one HTTPS receiver per pub (``pub_id`` unique). The
  signing secret is derived from ``SECRET_KEY`` and ``secret_salt``; it is
  never stored.
* ``webhook_deliveries``: outbox and delivery log (status, attempts, next
  attempt, last HTTP status, short error), ``delivery_id`` unique.

Each table is only created when it does not exist yet, so a database built by
``create_all`` is left alone.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0019_outgoing_webhooks'
down_revision: str | Sequence[str] | None = '0016_api_tokens'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WEBHOOKS = "pub_webhooks"
DELIVERIES = "webhook_deliveries"


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if WEBHOOKS not in tables:
        op.create_table(
            WEBHOOKS,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pub_id", sa.Integer(), nullable=False),
            sa.Column("url", sa.String(length=500), nullable=False),
            sa.Column("secret_salt", sa.String(length=64), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("secret_rotated_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["pub_id"], ["pubs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("pub_id"),
        )
        op.create_index(op.f("ix_pub_webhooks_id"), WEBHOOKS, ["id"], unique=False)
    if DELIVERIES not in tables:
        op.create_table(
            DELIVERIES,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("webhook_id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=True),
            sa.Column("event_type", sa.String(length=40), nullable=False),
            sa.Column("delivery_id", sa.String(length=36), nullable=False),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("locked_until", sa.DateTime(), nullable=True),
            sa.Column("last_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("response_status", sa.Integer(), nullable=True),
            sa.Column("last_error", sa.String(length=255), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["webhook_id"], ["pub_webhooks.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("delivery_id"),
        )
        op.create_index(op.f("ix_webhook_deliveries_id"), DELIVERIES, ["id"], unique=False)
        op.create_index(op.f("ix_webhook_deliveries_webhook_id"), DELIVERIES, ["webhook_id"], unique=False)
        op.create_index(op.f("ix_webhook_deliveries_event_id"), DELIVERIES, ["event_id"], unique=False)
        op.create_index(op.f("ix_webhook_deliveries_next_attempt_at"), DELIVERIES, ["next_attempt_at"],
                        unique=False)


def downgrade() -> None:
    tables = _tables()
    if DELIVERIES in tables:
        op.drop_table(DELIVERIES)
    if WEBHOOKS in tables:
        op.drop_table(WEBHOOKS)
