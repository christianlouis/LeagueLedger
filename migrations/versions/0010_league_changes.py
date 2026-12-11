"""league_changes: log of changes to a league's scoring rules (#222).

Revision ID: 0010_league_changes
Revises: 0009_pub_seat_plan_image
Create Date: 2026-12-11

Additive: one new table, no change to existing columns, so league scoring
behaves exactly as before. Skipped when the table already exists (a database
built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0010_league_changes'
down_revision: str | Sequence[str] | None = '0009_pub_seat_plan_image'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "league_changes" in _tables():
        return
    op.create_table(
        "league_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("league_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("field", sa.String(length=50), nullable=False),
        sa.Column("old_value", sa.String(length=500), nullable=True),
        sa.Column("new_value", sa.String(length=500), nullable=True),
        sa.Column("affected_nights", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["league_id"], ["leagues.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_league_changes_id"), "league_changes", ["id"], unique=False)
    op.create_index(op.f("ix_league_changes_league_id"), "league_changes", ["league_id"], unique=False)


def downgrade() -> None:
    if "league_changes" in _tables():
        op.drop_table("league_changes")
