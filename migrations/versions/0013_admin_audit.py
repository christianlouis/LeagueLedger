"""admin_audit: log of administrative actions (#64).

Revision ID: 0013_admin_audit
Revises: 0011_winner_cards
Create Date: 2026-12-11

Additive: one new table, nothing else changes. ``user_id`` goes NULL when the
acting account is deleted (``username`` keeps a snapshot of the name). Skipped
when the table already exists (a database built by ``create_all`` from the
current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0013_admin_audit'
down_revision: str | Sequence[str] | None = '0011_winner_cards'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "admin_audit"


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if TABLE in _tables():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(length=100), nullable=True),
        sa.Column("action", sa.String(length=30), nullable=False),
        sa.Column("target_model", sa.String(length=50), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("target_label", sa.String(length=200), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_admin_audit_created_at"), TABLE, ["created_at"], unique=False)
    op.create_index(op.f("ix_admin_audit_user_id"), TABLE, ["user_id"], unique=False)
    op.create_index(op.f("ix_admin_audit_action"), TABLE, ["action"], unique=False)
    op.create_index(op.f("ix_admin_audit_target_model"), TABLE, ["target_model"], unique=False)


def downgrade() -> None:
    if TABLE in _tables():
        op.drop_table(TABLE)
