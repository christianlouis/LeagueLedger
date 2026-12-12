"""pub lead language (quizarium#184).

Revision ID: 0016_pub_lead_language
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

English is the authoritative content language of KaufDeinQuiz and
LeagueLedger; each pub has a lead language (``de`` or ``en``). Pub pages
render in it unless the visitor chose a language. Additive: one column with a
server default ``de``; the house pub (Irish Rover) plays in English, so
``plan = 'house'`` pubs and a pub named "Irish Rover" start on ``en``.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0016_pub_lead_language'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("pubs")}
    if "lead_language" in columns:
        return
    with op.batch_alter_table("pubs") as batch_op:
        batch_op.add_column(sa.Column("lead_language", sa.String(length=5), nullable=False, server_default="de"))
    op.execute(sa.text(
        "UPDATE pubs SET lead_language = 'en' WHERE plan = 'house' OR lower(name) = 'irish rover'"
    ))


def downgrade() -> None:
    with op.batch_alter_table("pubs") as batch_op:
        batch_op.drop_column("lead_language")
