"""pubs: showcase page fields (social links, feed posts, own domain).

Revision ID: 0005_pub_showcase
Revises: 0004_invitation_links
Create Date: 2026-12-10

Additive and nullable. Columns that already exist (a database built by
``create_all`` from the current models) are skipped.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0005_pub_showcase'
down_revision: str | Sequence[str] | None = '0004_invitation_links'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = [
    sa.Column("tagline", sa.String(length=200), nullable=True),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("address", sa.String(length=255), nullable=True),
    sa.Column("instagram_url", sa.String(length=255), nullable=True),
    sa.Column("facebook_url", sa.String(length=255), nullable=True),
    sa.Column("feed_posts", sa.JSON(), nullable=True),
    sa.Column("show_facebook_page", sa.Boolean(), nullable=False, server_default="0"),
    sa.Column("hashtags", sa.String(length=200), nullable=True),
    sa.Column("custom_domain", sa.String(length=253), nullable=True),
    sa.Column("custom_domain_verified", sa.Boolean(), nullable=False, server_default="0"),
]
# Same name MySQL gives the unique key that create_all makes from unique=True.
UNIQUE = "custom_domain"


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("pubs")}


def _unique_names() -> set:
    inspector = sa.inspect(op.get_bind())
    names = {c["name"] for c in inspector.get_unique_constraints("pubs")}
    names |= {i["name"] for i in inspector.get_indexes("pubs") if i.get("unique")}
    return names


def upgrade() -> None:
    existing = _columns()
    missing = [column for column in COLUMNS if column.name not in existing]
    if missing:
        with op.batch_alter_table("pubs") as batch_op:
            for column in missing:
                batch_op.add_column(column)
    unique = _unique_names()
    has_unique = any("custom_domain" in (name or "") for name in unique)
    if not has_unique:
        with op.batch_alter_table("pubs") as batch_op:
            batch_op.create_unique_constraint(UNIQUE, ["custom_domain"])


def downgrade() -> None:
    existing = _columns()
    with op.batch_alter_table("pubs") as batch_op:
        if UNIQUE in _unique_names():
            batch_op.drop_constraint(UNIQUE, type_="unique")
        for column in reversed(COLUMNS):
            if column.name in existing:
                batch_op.drop_column(column.name)
