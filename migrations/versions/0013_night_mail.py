"""Mail after the quiz night (#229): opt-in on users, delivery log.

Revision ID: 0013_night_mail
Revises: 0012_pub_entitlements
Create Date: 2026-12-11

Additive:

* ``users.night_mail_opt_in`` (NOT NULL, default 0): existing users stay
  opted out, nobody gets a mail without ticking the box (GDPR).
* ``users.night_mail_opt_in_at``: when the user opted in (consent record).
* ``users.night_mail_opt_in_source`` / ``night_mail_opt_in_version``: where
  the user opted in (profile or offer page) and which wording they agreed to.
* ``night_mail_deliveries``: one row per (user, quiz night), unique, so a
  restarted or parallel job never sends the same night mail twice.

Everything is looked up by name first, so a database built by ``create_all``
(where the columns and the table already exist) only gets what is missing.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0013_night_mail'
down_revision: str | Sequence[str] | None = '0012_pub_entitlements'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "night_mail_deliveries"
UNIQUE = "uq_night_mail_user_event"
USER_COLUMNS = ("night_mail_opt_in", "night_mail_opt_in_at", "night_mail_opt_in_source", "night_mail_opt_in_version")


def _inspector():
    return sa.inspect(op.get_bind())


def _user_columns() -> set:
    return {c["name"] for c in _inspector().get_columns("users")}


def upgrade() -> None:
    columns = _user_columns()
    if not set(USER_COLUMNS) <= columns:
        with op.batch_alter_table("users") as batch_op:
            if "night_mail_opt_in" not in columns:
                batch_op.add_column(sa.Column("night_mail_opt_in", sa.Boolean(), nullable=False,
                                              server_default="0"))
            if "night_mail_opt_in_at" not in columns:
                batch_op.add_column(sa.Column("night_mail_opt_in_at", sa.DateTime(), nullable=True))
            if "night_mail_opt_in_source" not in columns:
                batch_op.add_column(sa.Column("night_mail_opt_in_source", sa.String(length=20), nullable=True))
            if "night_mail_opt_in_version" not in columns:
                batch_op.add_column(sa.Column("night_mail_opt_in_version", sa.String(length=20), nullable=True))

    if not _inspector().has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "event_id", name=UNIQUE),
        )
        op.create_index("ix_night_mail_deliveries_id", TABLE, ["id"])
        op.create_index("ix_night_mail_deliveries_user_id", TABLE, ["user_id"])
        op.create_index("ix_night_mail_deliveries_event_id", TABLE, ["event_id"])


def downgrade() -> None:
    if _inspector().has_table(TABLE):
        op.drop_table(TABLE)
    columns = _user_columns()
    with op.batch_alter_table("users") as batch_op:
        for name in reversed(USER_COLUMNS):
            if name in columns:
                batch_op.drop_column(name)
