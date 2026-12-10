"""pubs: Instagram profile embed flag; pub_news table for the showcase news section.

Revision ID: 0006_pub_news
Revises: 0005_pub_showcase
Create Date: 2026-12-11

Additive. Skips what already exists (a database built by ``create_all``).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006_pub_news'
down_revision: str | Sequence[str] | None = '0005_pub_showcase'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    columns = {c["name"] for c in _inspector().get_columns("pubs")}
    if "show_instagram_profile" not in columns:
        with op.batch_alter_table("pubs") as batch_op:
            batch_op.add_column(sa.Column("show_instagram_profile", sa.Boolean(), nullable=False,
                                          server_default="0"))
    if not _inspector().has_table("pub_news"):
        op.create_table(
            "pub_news",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pub_id", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=120), nullable=False),
            sa.Column("body", sa.Text(), nullable=True),
            sa.Column("starts_on", sa.Date(), nullable=False),
            sa.Column("ends_on", sa.Date(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
            sa.ForeignKeyConstraint(["pub_id"], ["pubs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_pub_news_id", "pub_news", ["id"])
        op.create_index("ix_pub_news_pub_id", "pub_news", ["pub_id"])


def downgrade() -> None:
    if _inspector().has_table("pub_news"):
        op.drop_table("pub_news")
    columns = {c["name"] for c in _inspector().get_columns("pubs")}
    if "show_instagram_profile" in columns:
        with op.batch_alter_table("pubs") as batch_op:
            batch_op.drop_column("show_instagram_profile")
