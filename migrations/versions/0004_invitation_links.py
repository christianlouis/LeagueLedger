"""invitations: shareable link invitations without an e-mail address.

Revision ID: 0004_invitation_links
Revises: 0003_align_legacy_schema
Create Date: 2026-12-05

``invitations.email`` becomes nullable (NULL = link invitation) and the new
nullable ``invitations.label`` names who a link is meant for. Both changes
only widen the schema; existing rows stay valid.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0004_invitation_links'
down_revision: str | Sequence[str] | None = '0003_align_legacy_schema'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> dict:
    return {c["name"]: c for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    columns = _columns("invitations")
    with op.batch_alter_table("invitations") as batch_op:
        if "label" not in columns:
            batch_op.add_column(sa.Column("label", sa.String(length=100), nullable=True))
        if not columns["email"]["nullable"]:
            batch_op.alter_column("email", existing_type=sa.String(length=100), nullable=True)


def downgrade() -> None:
    columns = _columns("invitations")
    op.execute("DELETE FROM invitations WHERE email IS NULL")
    with op.batch_alter_table("invitations") as batch_op:
        if columns["email"]["nullable"]:
            batch_op.alter_column("email", existing_type=sa.String(length=100), nullable=False)
        if "label" in columns:
            batch_op.drop_column("label")
