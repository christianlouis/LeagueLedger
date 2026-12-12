"""wallet_passes: opt-in Apple/Google Wallet passes (#180).

Revision ID: 0018_wallet_passes
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive: two new tables, nothing else changes. Built in parallel with other
revisions (0016/0017/0020); the chain is fixed when they are merged, so the
tests look ``down_revision`` up instead of hard-coding it. Skipped when the
tables already exist (a database built by ``create_all`` from the current
models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0018_wallet_passes'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PASSES = "wallet_passes"
REGISTRATIONS = "wallet_pass_registrations"


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if PASSES not in tables:
        op.create_table(
            PASSES,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("serial", sa.String(length=64), nullable=False),
            sa.Column("auth_token", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=10), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("team_id", sa.Integer(), nullable=False),
            sa.Column("content_hash", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_wallet_passes_serial"), PASSES, ["serial"], unique=True)
        op.create_index(op.f("ix_wallet_passes_user_id"), PASSES, ["user_id"], unique=False)
        op.create_index(op.f("ix_wallet_passes_team_id"), PASSES, ["team_id"], unique=False)
    if REGISTRATIONS not in tables:
        op.create_table(
            REGISTRATIONS,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pass_id", sa.Integer(), nullable=False),
            sa.Column("device_library_id", sa.String(length=128), nullable=False),
            sa.Column("push_token", sa.String(length=255), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["pass_id"], [f"{PASSES}.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("pass_id", "device_library_id", name="_wallet_pass_device_uc"),
        )
        op.create_index(op.f("ix_wallet_pass_registrations_pass_id"), REGISTRATIONS, ["pass_id"], unique=False)
        op.create_index(op.f("ix_wallet_pass_registrations_device_library_id"), REGISTRATIONS,
                        ["device_library_id"], unique=False)


def downgrade() -> None:
    tables = _tables()
    if REGISTRATIONS in tables:
        op.drop_table(REGISTRATIONS)
    if PASSES in tables:
        op.drop_table(PASSES)
