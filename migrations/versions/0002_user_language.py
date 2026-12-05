"""users.language: preferred UI and mail language (de/en).

Revision ID: 0002_user_language
Revises: 0001_baseline
Create Date: 2026-12-05

Additive and nullable (NULL = follow the browser). Skipped when the column
already exists: a database that predates Alembic is built by ``create_all``
from the current models and only stamped afterwards.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002_user_language'
down_revision: str | Sequence[str] | None = '0001_baseline'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column(table: str, column: str) -> bool:
    return column in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if _has_column("users", "language"):
        return
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("language", sa.String(length=5), nullable=True))


def downgrade() -> None:
    if _has_column("users", "language"):
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("language")
