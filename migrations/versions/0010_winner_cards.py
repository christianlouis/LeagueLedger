"""qr_codes: winner cards per quiz night (#261).

Revision ID: 0010_winner_cards
Revises: 0009_league_changes
Create Date: 2026-12-11

Additive: ``qr_codes.prize`` (first / second / third / estimate),
``qr_codes.bound_team_id`` (the team the first scan bound the card to; the
foreign key nulls itself when that team is deleted) and
``qr_codes.join_by_request`` (later scans ask the captain instead of joining),
plus a unique ``(event_id, prize)`` so a night has at most one card per prize.
All columns are nullable; existing codes stay untouched (prize NULL, which the
unique constraint allows any number of times).

MySQL: ``event_id`` has a foreign key. Without an index of its own, InnoDB
would let the new unique ``(event_id, prize)`` carry that foreign key and then
refuse to drop it again (error 1553). So an explicit ``ix_qr_codes_event_id``
is created first. The downgrade keeps that index: it is harmless, and dropping
it would hit the same error once the unique is gone.

Every column, index and constraint is looked up by name, so a database built
by ``create_all`` (where some already exist) only gets what is missing.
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
EVENT_INDEX = "ix_qr_codes_event_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns() -> set:
    return {c["name"] for c in _inspector().get_columns("qr_codes")}


def _uniques() -> set:
    return {u["name"] for u in _inspector().get_unique_constraints("qr_codes")}


def _indexes() -> set:
    return {i["name"] for i in _inspector().get_indexes("qr_codes")}


def _foreign_keys() -> set:
    return {fk["name"] for fk in _inspector().get_foreign_keys("qr_codes") if fk.get("name")}


def upgrade() -> None:
    columns, uniques, indexes, foreign_keys = _columns(), _uniques(), _indexes(), _foreign_keys()
    wanted_columns = {"prize", "bound_team_id", "join_by_request"}
    if wanted_columns <= columns and CONSTRAINT in uniques and EVENT_INDEX in indexes and FOREIGN_KEY in foreign_keys:
        return
    with op.batch_alter_table("qr_codes") as batch_op:
        if "prize" not in columns:
            batch_op.add_column(sa.Column("prize", sa.String(length=20), nullable=True))
        if "bound_team_id" not in columns:
            batch_op.add_column(sa.Column("bound_team_id", sa.Integer(), nullable=True))
        if "join_by_request" not in columns:
            batch_op.add_column(sa.Column("join_by_request", sa.Boolean(), nullable=True))
        if FOREIGN_KEY not in foreign_keys:
            batch_op.create_foreign_key(FOREIGN_KEY, "teams", ["bound_team_id"], ["id"], ondelete="SET NULL")
        # Before the unique: see the module docstring (MySQL error 1553).
        if EVENT_INDEX not in indexes:
            batch_op.create_index(EVENT_INDEX, ["event_id"])
        if CONSTRAINT not in uniques:
            batch_op.create_unique_constraint(CONSTRAINT, ["event_id", "prize"])


def downgrade() -> None:
    columns, uniques, foreign_keys = _columns(), _uniques(), _foreign_keys()
    with op.batch_alter_table("qr_codes") as batch_op:
        # The unique goes first; ix_qr_codes_event_id stays and keeps carrying the event foreign key.
        if CONSTRAINT in uniques:
            batch_op.drop_constraint(CONSTRAINT, type_="unique")
        if FOREIGN_KEY in foreign_keys:
            batch_op.drop_constraint(FOREIGN_KEY, type_="foreignkey")
        if "join_by_request" in columns:
            batch_op.drop_column("join_by_request")
        if "bound_team_id" in columns:
            batch_op.drop_column("bound_team_id")
        if "prize" in columns:
            batch_op.drop_column("prize")
