"""pubs: table booking mode; new tables pub_tables (seat plan) and table_bookings.

Revision ID: 0007_table_booking
Revises: 0006_ranks_guests_quiz_sets
Create Date: 2026-12-11

Additive. Columns and tables that already exist (a database built by
``create_all`` from the current models) are skipped.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0007_table_booking'
down_revision: str | Sequence[str] | None = '0006_ranks_guests_quiz_sets'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PUB_COLUMNS = [
    sa.Column("booking_mode", sa.String(length=20), nullable=False, server_default="none"),
    sa.Column("table_price_cents", sa.Integer(), nullable=True),
    sa.Column("pub_share_percent", sa.Integer(), nullable=True),
    sa.Column("booking_note", sa.String(length=500), nullable=True),
]


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _columns("pubs")
    missing = [column for column in PUB_COLUMNS if column.name not in existing]
    if missing:
        with op.batch_alter_table("pubs") as batch_op:
            for column in missing:
                batch_op.add_column(column)

    tables = _tables()
    if "pub_tables" not in tables:
        op.create_table(
            "pub_tables",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pub_id", sa.Integer(), nullable=False),
            sa.Column("label", sa.String(length=40), nullable=False),
            sa.Column("seats", sa.Integer(), nullable=False),
            sa.Column("position", sa.Integer(), server_default="0", nullable=False),
            sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
            sa.ForeignKeyConstraint(["pub_id"], ["pubs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_pub_tables_id"), "pub_tables", ["id"], unique=False)
        op.create_index(op.f("ix_pub_tables_pub_id"), "pub_tables", ["pub_id"], unique=False)
    if "table_bookings" not in tables:
        op.create_table(
            "table_bookings",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=False),
            sa.Column("pub_table_id", sa.Integer(), nullable=False),
            sa.Column("slot", sa.String(length=40), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("team_name", sa.String(length=100), nullable=False),
            sa.Column("contact_name", sa.String(length=100), nullable=True),
            sa.Column("email", sa.String(length=100), nullable=True),
            sa.Column("persons", sa.Integer(), nullable=False),
            sa.Column("amount_cents", sa.Integer(), server_default="0", nullable=False),
            sa.Column("pub_share_cents", sa.Integer(), server_default="0", nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("stripe_session_id", sa.String(length=255), nullable=True),
            sa.Column("hold_until", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("paid_at", sa.DateTime(), nullable=True),
            sa.Column("cancelled_at", sa.DateTime(), nullable=True),
            sa.Column("paid_out_at", sa.DateTime(), nullable=True),
            sa.Column("language", sa.String(length=5), nullable=True),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["pub_table_id"], ["pub_tables.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("slot"),
            sa.UniqueConstraint("stripe_session_id"),
            sa.UniqueConstraint("token_hash"),
        )
        op.create_index(op.f("ix_table_bookings_id"), "table_bookings", ["id"], unique=False)
        op.create_index(op.f("ix_table_bookings_event_id"), "table_bookings", ["event_id"], unique=False)
        op.create_index(op.f("ix_table_bookings_pub_table_id"), "table_bookings", ["pub_table_id"], unique=False)


def downgrade() -> None:
    tables = _tables()
    if "table_bookings" in tables:
        op.drop_table("table_bookings")
    if "pub_tables" in tables:
        op.drop_table("pub_tables")
    existing = _columns("pubs")
    with op.batch_alter_table("pubs") as batch_op:
        for column in reversed(PUB_COLUMNS):
            if column.name in existing:
                batch_op.drop_column(column.name)
