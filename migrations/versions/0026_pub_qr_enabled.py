"""pubs.qr_enabled: QR features (scan tab, claim codes, posters, cards) per pub.

Revision ID: 0026_pub_qr_enabled
Revises: 0025_sheet_checkins
Create Date: 2026-12-17

Additive; default on, so nothing changes until a pub switches it off.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0026_pub_qr_enabled'
down_revision: str | Sequence[str] | None = '0025_sheet_checkins'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns():
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("pubs")}


def upgrade() -> None:
    if "qr_enabled" not in _columns():
        with op.batch_alter_table("pubs") as batch_op:
            batch_op.add_column(sa.Column("qr_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    if "qr_enabled" in _columns():
        with op.batch_alter_table("pubs") as batch_op:
            batch_op.drop_column("qr_enabled")
