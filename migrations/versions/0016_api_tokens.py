"""Public API v1 and MCP server (#177, #178): personal API tokens and rate limits.

Revision ID: 0016_api_tokens
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive, two new tables:

* ``api_tokens``: personal bearer tokens. Only the SHA-256 hash of a token is
  stored (``token_hash``, unique) plus a short display prefix; ``scopes`` is
  "read" or "read,write"; ``league_id`` optionally pins a token to one league.
* ``api_rate_limits``: fixed-window request counters per token or client IP,
  shared by all replicas (unique per bucket and window).

Each table is only created when it does not exist yet, so a database built by
``create_all`` is left alone.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0016_api_tokens'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TOKENS = "api_tokens"
LIMITS = "api_rate_limits"


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if TOKENS not in tables:
        op.create_table(
            TOKENS,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("token_prefix", sa.String(length=16), nullable=False),
            sa.Column("scopes", sa.String(length=50), nullable=False, server_default="read"),
            sa.Column("league_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["league_id"], ["leagues.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash"),
        )
        op.create_index(op.f("ix_api_tokens_id"), TOKENS, ["id"], unique=False)
        op.create_index(op.f("ix_api_tokens_user_id"), TOKENS, ["user_id"], unique=False)
        op.create_index(op.f("ix_api_tokens_league_id"), TOKENS, ["league_id"], unique=False)
    if LIMITS not in tables:
        op.create_table(
            LIMITS,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bucket", sa.String(length=100), nullable=False),
            sa.Column("window_start", sa.DateTime(), nullable=False),
            sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("bucket", "window_start", name="uq_api_rate_limit_bucket_window"),
        )
        op.create_index(op.f("ix_api_rate_limits_window_start"), LIMITS, ["window_start"], unique=False)


def downgrade() -> None:
    tables = _tables()
    if LIMITS in tables:
        op.drop_table(LIMITS)
    if TOKENS in tables:
        op.drop_table(TOKENS)
