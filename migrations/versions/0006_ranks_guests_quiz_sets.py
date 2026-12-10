"""leagues: rank tiers + guest list; events: question set.

Revision ID: 0006_ranks_guests_quiz_sets
Revises: 0005_pub_showcase
Create Date: 2026-12-11

Additive and nullable. Columns that already exist (a database built by
``create_all`` from the current models) are skipped.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006_ranks_guests_quiz_sets'
down_revision: str | Sequence[str] | None = '0005_pub_showcase'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = {
    "leagues": [
        sa.Column("rank_tiers", sa.JSON(), nullable=True),
        sa.Column("guest_min_nights", sa.Integer(), nullable=True),
    ],
    "events": [
        sa.Column("quiz_set", sa.String(length=40), nullable=True),
    ],
}


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        existing = _columns(table)
        missing = [column for column in columns if column.name not in existing]
        if missing:
            with op.batch_alter_table(table) as batch_op:
                for column in missing:
                    batch_op.add_column(column)


def downgrade() -> None:
    for table, columns in COLUMNS.items():
        existing = _columns(table)
        with op.batch_alter_table(table) as batch_op:
            for column in reversed(columns):
                if column.name in existing:
                    batch_op.drop_column(column.name)
