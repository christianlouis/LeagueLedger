"""mcp_oauth: OAuth clients, codes and grants for the MCP server (#178, #281).

Revision ID: 0017_mcp_oauth
Revises: 0015_pg_case_insensitive_unique
Create Date: 2026-12-12

Additive: three new tables. Codes and tokens are stored as SHA-256 hashes only;
client secrets are derived from SECRET_KEY and not stored. Rows of a deleted
user go with the user (ON DELETE CASCADE). Skipped per table when it already
exists (a database built by ``create_all`` from the current models).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0017_mcp_oauth'
down_revision: str | Sequence[str] | None = '0015_pg_case_insensitive_unique'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "mcp_oauth_clients" not in tables:
        op.create_table(
            "mcp_oauth_clients",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("client_id", sa.String(length=64), nullable=False),
            sa.Column("client_name", sa.String(length=200), nullable=True),
            sa.Column("client_metadata", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_mcp_oauth_clients_client_id"), "mcp_oauth_clients", ["client_id"], unique=True)
    if "mcp_oauth_codes" not in tables:
        op.create_table(
            "mcp_oauth_codes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("client_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("redirect_uri", sa.Text(), nullable=False),
            sa.Column("redirect_uri_explicit", sa.Boolean(), nullable=False),
            sa.Column("code_challenge", sa.String(length=128), nullable=False),
            sa.Column("scopes", sa.String(length=100), nullable=False),
            sa.Column("resource", sa.String(length=500), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("code_hash"),
        )
        op.create_index(op.f("ix_mcp_oauth_codes_client_id"), "mcp_oauth_codes", ["client_id"], unique=False)
        op.create_index(op.f("ix_mcp_oauth_codes_user_id"), "mcp_oauth_codes", ["user_id"], unique=False)
    if "mcp_oauth_grants" not in tables:
        op.create_table(
            "mcp_oauth_grants",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("client_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("scopes", sa.String(length=100), nullable=False),
            sa.Column("resource", sa.String(length=500), nullable=True),
            sa.Column("access_hash", sa.String(length=64), nullable=False),
            sa.Column("access_expires_at", sa.DateTime(), nullable=False),
            sa.Column("refresh_hash", sa.String(length=64), nullable=False),
            sa.Column("refresh_expires_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("access_hash"),
            sa.UniqueConstraint("refresh_hash"),
        )
        op.create_index(op.f("ix_mcp_oauth_grants_client_id"), "mcp_oauth_grants", ["client_id"], unique=False)
        op.create_index(op.f("ix_mcp_oauth_grants_user_id"), "mcp_oauth_grants", ["user_id"], unique=False)


def downgrade() -> None:
    tables = _tables()
    for table in ("mcp_oauth_grants", "mcp_oauth_codes", "mcp_oauth_clients"):
        if table in tables:
            op.drop_table(table)
