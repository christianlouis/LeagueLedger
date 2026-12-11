"""pubs: plan and shop entitlement (LeagueLedger#221, quizarium#132).

Revision ID: 0012_pub_entitlements
Revises: 0011_winner_cards
Create Date: 2026-12-11

Additive: ``pubs.plan`` (house / subscription / trial, NULL for hand-made
pubs), ``pubs.plan_status`` (active / frozen, default active so every existing
pub keeps working), ``pubs.subscription_ref`` (opaque KaufDeinQuiz reference,
unique index ``ix_pubs_subscription_ref`` like ``create_all`` builds it),
``pubs.entitlement_issued_at`` and ``pubs.entitlement_event_id``.

Every column and index is looked up by name, so a database built by
``create_all`` only gets what is missing.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0012_pub_entitlements'
down_revision: str | Sequence[str] | None = '0011_winner_cards'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_pubs_subscription_ref"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns() -> set:
    return {c["name"] for c in _inspector().get_columns("pubs")}


def _indexes() -> set:
    return {i["name"] for i in _inspector().get_indexes("pubs")}


def upgrade() -> None:
    columns, indexes = _columns(), _indexes()
    wanted = {"plan", "plan_status", "subscription_ref", "entitlement_issued_at", "entitlement_event_id"}
    if wanted <= columns and INDEX in indexes:
        return
    with op.batch_alter_table("pubs") as batch_op:
        if "plan" not in columns:
            batch_op.add_column(sa.Column("plan", sa.String(length=20), nullable=True))
        if "plan_status" not in columns:
            batch_op.add_column(sa.Column("plan_status", sa.String(length=20), nullable=False, server_default="active"))
        if "subscription_ref" not in columns:
            batch_op.add_column(sa.Column("subscription_ref", sa.String(length=64), nullable=True))
        if "entitlement_issued_at" not in columns:
            batch_op.add_column(sa.Column("entitlement_issued_at", sa.DateTime(), nullable=True))
        if "entitlement_event_id" not in columns:
            batch_op.add_column(sa.Column("entitlement_event_id", sa.String(length=120), nullable=True))
        if INDEX not in indexes:
            batch_op.create_index(INDEX, ["subscription_ref"], unique=True)


def downgrade() -> None:
    columns, indexes = _columns(), _indexes()
    with op.batch_alter_table("pubs") as batch_op:
        if INDEX in indexes:
            batch_op.drop_index(INDEX)
        for name in ("entitlement_event_id", "entitlement_issued_at", "subscription_ref", "plan_status", "plan"):
            if name in columns:
                batch_op.drop_column(name)
