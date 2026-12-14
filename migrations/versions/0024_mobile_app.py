"""mobile_devices + mobile_login_codes: native app (mobile/).

Revision ID: 0024_mobile_app
Revises: 0023_night_signups_wallet_news
Create Date: 2026-12-14

Push tokens of the native iOS/Android app and the one-time codes that hand a
system-browser login over to the app. Additive only; skipped when the tables
already exist (a database built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0024_mobile_app'
down_revision: str | Sequence[str] | None = '0023_night_signups_wallet_news'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "mobile_devices" not in tables:
        op.create_table(
            "mobile_devices",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token", sa.String(length=200), nullable=False),
            sa.Column("platform", sa.String(length=10), nullable=True),
            sa.Column("app_version", sa.String(length=20), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_success_at", sa.DateTime(), nullable=True),
            sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token"),
        )
        op.create_index("ix_mobile_devices_id", "mobile_devices", ["id"])
        op.create_index("ix_mobile_devices_user_id", "mobile_devices", ["user_id"])
    if "mobile_login_codes" not in tables:
        op.create_table(
            "mobile_login_codes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("challenge", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("code_hash"),
        )
        op.create_index("ix_mobile_login_codes_id", "mobile_login_codes", ["id"])
        op.create_index("ix_mobile_login_codes_user_id", "mobile_login_codes", ["user_id"])


def downgrade() -> None:
    tables = _tables()
    if "mobile_login_codes" in tables:
        op.drop_table("mobile_login_codes")
    if "mobile_devices" in tables:
        op.drop_table("mobile_devices")
