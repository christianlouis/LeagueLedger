"""wallet_passes + wallet_devices: Apple/Google Wallet team passes (#180).

Revision ID: 0016_wallet_passes
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive: two new tables, nothing else changes. Skipped when the tables
already exist (a database built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0016_wallet_passes'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "wallet_passes" not in tables:
        op.create_table(
            "wallet_passes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("serial", sa.String(length=40), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("team_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("content_hash", sa.String(length=64), nullable=True),
            sa.Column("apple", sa.Boolean(), server_default="0", nullable=False),
            sa.Column("google", sa.Boolean(), server_default="0", nullable=False),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "team_id", name="_wallet_user_team_uc"),
        )
        op.create_index(op.f("ix_wallet_passes_serial"), "wallet_passes", ["serial"], unique=True)
        op.create_index(op.f("ix_wallet_passes_user_id"), "wallet_passes", ["user_id"], unique=False)
        op.create_index(op.f("ix_wallet_passes_team_id"), "wallet_passes", ["team_id"], unique=False)
        op.create_index(op.f("ix_wallet_passes_updated_at"), "wallet_passes", ["updated_at"], unique=False)
    if "wallet_devices" not in tables:
        op.create_table(
            "wallet_devices",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pass_id", sa.Integer(), nullable=False),
            sa.Column("device_id", sa.String(length=128), nullable=False),
            sa.Column("push_token", sa.String(length=255), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["pass_id"], ["wallet_passes.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("device_id", "pass_id", name="_wallet_device_pass_uc"),
        )
        op.create_index(op.f("ix_wallet_devices_pass_id"), "wallet_devices", ["pass_id"], unique=False)
        op.create_index(op.f("ix_wallet_devices_device_id"), "wallet_devices", ["device_id"], unique=False)


def downgrade() -> None:
    tables = _tables()
    if "wallet_devices" in tables:
        op.drop_table("wallet_devices")
    if "wallet_passes" in tables:
        op.drop_table("wallet_passes")
