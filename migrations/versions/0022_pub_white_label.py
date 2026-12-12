"""pub white label: app name, theme colours and font per pub, home pub per user.

Revision ID: 0022_pub_white_label
Revises: 0021_push_subscriptions
Create Date: 2026-12-12

LeagueLedger steps into the background: every pub is a tenant and players see
the app in their home pub's look (app/tenant.py). Additive only:

* ``pubs.app_name``, ``pubs.theme_primary``, ``pubs.theme_accent``,
  ``pubs.theme_paper``, ``pubs.theme_font`` (all nullable: NULL = KDQ default look),
* ``pubs.is_demo`` (server default false; demo pubs for sales showcases),
* ``users.home_pub_id`` with ``fk_users_home_pub_id`` (``ON DELETE SET NULL``).

Every column and constraint is looked up first, so a database built by
``create_all`` only gets what is missing.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0022_pub_white_label'
down_revision: str | Sequence[str] | None = '0021_push_subscriptions'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FOREIGN_KEY = "fk_users_home_pub_id"
PUB_COLUMNS = (
    ("app_name", sa.String(length=40)),
    ("theme_primary", sa.String(length=7)),
    ("theme_accent", sa.String(length=7)),
    ("theme_paper", sa.String(length=7)),
    ("theme_font", sa.String(length=20)),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set:
    return {c["name"] for c in _inspector().get_columns(table)}


def _foreign_keys(table: str) -> set:
    return {fk["name"] for fk in _inspector().get_foreign_keys(table) if fk.get("name")}


def upgrade() -> None:
    pub_columns = _columns("pubs")
    missing = [(name, type_) for name, type_ in PUB_COLUMNS if name not in pub_columns]
    if missing or "is_demo" not in pub_columns:
        with op.batch_alter_table("pubs") as batch_op:
            for name, type_ in missing:
                batch_op.add_column(sa.Column(name, type_, nullable=True))
            if "is_demo" not in pub_columns:
                batch_op.add_column(sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="0"))

    user_columns, user_fks = _columns("users"), _foreign_keys("users")
    if "home_pub_id" in user_columns and FOREIGN_KEY in user_fks:
        return
    with op.batch_alter_table("users") as batch_op:
        if "home_pub_id" not in user_columns:
            batch_op.add_column(sa.Column("home_pub_id", sa.Integer(), nullable=True))
        if FOREIGN_KEY not in user_fks:
            batch_op.create_foreign_key(FOREIGN_KEY, "pubs", ["home_pub_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    user_columns, user_fks = _columns("users"), _foreign_keys("users")
    with op.batch_alter_table("users") as batch_op:
        if FOREIGN_KEY in user_fks:
            batch_op.drop_constraint(FOREIGN_KEY, type_="foreignkey")
        if "home_pub_id" in user_columns:
            batch_op.drop_column("home_pub_id")
    pub_columns = _columns("pubs")
    with op.batch_alter_table("pubs") as batch_op:
        for name in ("is_demo", *reversed([name for name, _ in PUB_COLUMNS])):
            if name in pub_columns:
                batch_op.drop_column(name)
