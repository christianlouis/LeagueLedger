"""pubs: optional seat plan picture shown above the table choice.

Revision ID: 0009_pub_seat_plan_image
Revises: 0008_table_booking
Create Date: 2026-12-11

Additive. Columns that already exist (a database built by ``create_all``) are skipped.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009_pub_seat_plan_image'
down_revision: str | Sequence[str] | None = '0008_table_booking'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PUB_COLUMNS = [
    sa.Column("seat_plan_image", sa.LargeBinary(length=16 * 1024 * 1024), nullable=True),
    sa.Column("seat_plan_image_type", sa.String(length=20), nullable=True),
    sa.Column("seat_plan_image_updated", sa.DateTime(), nullable=True),
]


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("pubs")}
    missing = [column for column in PUB_COLUMNS if column.name not in existing]
    if missing:
        with op.batch_alter_table("pubs") as batch_op:
            for column in missing:
                batch_op.add_column(column)


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("pubs")}
    with op.batch_alter_table("pubs") as batch_op:
        for column in reversed(PUB_COLUMNS):
            if column.name in existing:
                batch_op.drop_column(column.name)
