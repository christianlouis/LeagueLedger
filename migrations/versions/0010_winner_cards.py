"""qr_codes: winner cards per quiz night (#261).

Revision ID: 0010_winner_cards
Revises: 0009_league_changes
Create Date: 2026-12-11

Additive: ``qr_codes.prize`` (first / second / third / estimate) and
``qr_codes.bound_team_id`` (the team the first scan bound the card to), plus a
unique ``(event_id, prize)`` so a night has at most one card per prize. Both
columns are nullable; existing codes stay untouched (prize NULL, which the
unique constraint allows any number of times). Columns or the constraint that
already exist (a database built by ``create_all``) are skipped.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0010_winner_cards'
down_revision: str | Sequence[str] | None = '0009_league_changes'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "uq_qr_codes_event_prize"
FOREIGN_KEY = "fk_qr_codes_bound_team_id"


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("qr_codes")}


def _uniques() -> set:
    return {u["name"] for u in sa.inspect(op.get_bind()).get_unique_constraints("qr_codes")}


def upgrade() -> None:
    columns = _columns()
    uniques = _uniques()
    if "prize" in columns and "bound_team_id" in columns and CONSTRAINT in uniques:
        return
    with op.batch_alter_table("qr_codes") as batch_op:
        if "prize" not in columns:
            batch_op.add_column(sa.Column("prize", sa.String(length=20), nullable=True))
        if "bound_team_id" not in columns:
            batch_op.add_column(sa.Column("bound_team_id", sa.Integer(), nullable=True))
            batch_op.create_foreign_key(FOREIGN_KEY, "teams", ["bound_team_id"], ["id"])
        if CONSTRAINT not in uniques:
            batch_op.create_unique_constraint(CONSTRAINT, ["event_id", "prize"])


def downgrade() -> None:
    columns = _columns()
    uniques = _uniques()
    foreign_keys = {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys("qr_codes")}
    with op.batch_alter_table("qr_codes") as batch_op:
        if CONSTRAINT in uniques:
            batch_op.drop_constraint(CONSTRAINT, type_="unique")
        if "bound_team_id" in columns:
            if FOREIGN_KEY in foreign_keys:
                batch_op.drop_constraint(FOREIGN_KEY, type_="foreignkey")
            batch_op.drop_column("bound_team_id")
        if "prize" in columns:
            batch_op.drop_column("prize")
