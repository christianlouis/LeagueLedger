"""team_night_signups + wallet_news + wallet_passes.news_key.

Revision ID: 0023_night_signups_wallet_news
Revises: 0022_pub_white_label
Create Date: 2026-12-14

Teams say "we will probably come" to a planned quiz night (no reservation),
and short news reach the wallet passes: quiz-day reminders, a captain's
message to the team, a quizmaster's or pub's message to the teams of a night,
cancellations. Additive only; every table and column is looked up first, so a
database built by ``create_all`` only gets what is missing.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0023_night_signups_wallet_news'
down_revision: str | Sequence[str] | None = '0022_pub_white_label'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    tables = set(insp.get_table_names())
    if "team_night_signups" not in tables:
        op.create_table(
            "team_night_signups",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("team_id", sa.Integer(), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("team_id", "event_id", name="_team_night_signup_uc"),
        )
        op.create_index(op.f("ix_team_night_signups_team_id"), "team_night_signups", ["team_id"], unique=False)
        op.create_index(op.f("ix_team_night_signups_event_id"), "team_night_signups", ["event_id"], unique=False)
    if "wallet_news" not in tables:
        op.create_table(
            "wallet_news",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("team_id", sa.Integer(), nullable=True),
            sa.Column("event_id", sa.Integer(), nullable=True),
            sa.Column("league_id", sa.Integer(), nullable=True),
            sa.Column("signed_only", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("text", sa.String(length=140), nullable=True),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["league_id"], ["leagues.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_wallet_news_team_id"), "wallet_news", ["team_id"], unique=False)
        op.create_index(op.f("ix_wallet_news_event_id"), "wallet_news", ["event_id"], unique=False)
        op.create_index(op.f("ix_wallet_news_league_id"), "wallet_news", ["league_id"], unique=False)
        op.create_index(op.f("ix_wallet_news_created_at"), "wallet_news", ["created_at"], unique=False)
    if "news_key" not in {c["name"] for c in insp.get_columns("wallet_passes")}:
        op.add_column("wallet_passes", sa.Column("news_key", sa.String(length=64), nullable=True))


def downgrade() -> None:
    insp = _inspector()
    tables = set(insp.get_table_names())
    if "news_key" in {c["name"] for c in insp.get_columns("wallet_passes")}:
        with op.batch_alter_table("wallet_passes") as batch:
            batch.drop_column("news_key")
    if "wallet_news" in tables:
        op.drop_table("wallet_news")
    if "team_night_signups" in tables:
        op.drop_table("team_night_signups")
