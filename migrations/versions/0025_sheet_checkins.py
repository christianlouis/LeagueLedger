"""sheet_checkins + event_results.sheet_codes: team card check-in by answer-sheet code.

Revision ID: 0025_sheet_checkins
Revises: 0024_mobile_app
Create Date: 2026-12-16

Every team gets a team card with its answer-sheet code ("PZX") and a QR code.
Players scan it and check in by name; the quizmaster books the team's result
with its sheet code(s), which books those players for the team. Additive
only; skipped where the table or column already exists.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0025_sheet_checkins'
down_revision: str | Sequence[str] | None = '0024_mobile_app'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    if "sheet_checkins" not in set(insp.get_table_names()):
        op.create_table(
            "sheet_checkins",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=False),
            sa.Column("sheet_code", sa.String(length=8), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("name_key", sa.String(length=100), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("team_name", sa.String(length=100), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("event_id", "name_key", name="_sheet_checkin_name_uc"),
        )
        op.create_index("ix_sheet_checkins_id", "sheet_checkins", ["id"])
        op.create_index("ix_sheet_checkins_event_id", "sheet_checkins", ["event_id"])
        op.create_index("ix_sheet_checkins_user_id", "sheet_checkins", ["user_id"])
    columns = {column["name"] for column in _inspector().get_columns("event_results")}
    if "sheet_codes" not in columns:
        with op.batch_alter_table("event_results") as batch_op:
            batch_op.add_column(sa.Column("sheet_codes", sa.String(length=40), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in _inspector().get_columns("event_results")}
    if "sheet_codes" in columns:
        with op.batch_alter_table("event_results") as batch_op:
            batch_op.drop_column("sheet_codes")
    if "sheet_checkins" in set(_inspector().get_table_names()):
        op.drop_table("sheet_checkins")
