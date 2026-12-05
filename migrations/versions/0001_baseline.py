"""Baseline: the schema that main 75ef0c8 produces (create_all + legacy migrations).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-05

Frozen snapshot of ``app.models`` at commit 75ef0c8 (issue #218). Never edit it;
schema changes go into new revisions.

Idempotent on purpose: every table is created only if it does not exist yet,
the same way ``Base.metadata.create_all`` used to do at startup. On an empty
database this creates everything. On a database that predates Alembic it
creates nothing (all tables exist), so ``app.migrate`` can also call
``create_schema`` before the one-time legacy catch-up and then stamp this
revision. It never drops or alters anything.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0001_baseline'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_LEAGUE = {
    "name": "Default League",
    "slug": "default",
    "description": "Default league for existing LeagueLedger data.",
    "publisher_name": "LeagueLedger",
    "is_active": True,
}


def _missing(tables: set, name: str) -> bool:
    """True (and remember the table) if ``name`` still has to be created."""
    if name in tables:
        return False
    tables.add(name)
    return True


def upgrade() -> None:
    create_schema(op)


def downgrade() -> None:
    # Nothing below the baseline; dropping production tables is never done.
    raise NotImplementedError("The baseline revision cannot be downgraded.")


def create_schema(op) -> None:
    """Create every baseline table that is missing, then the default league.

    ``op`` is Alembic's operations object (the module-level ``op`` during an
    upgrade, or an ``Operations`` bound to a plain connection from app.migrate).
    """
    offline = op.get_context().as_sql  # `alembic upgrade --sql`: plain script for an empty database
    bind = op.get_bind()
    tables = set() if offline else set(sa.inspect(bind).get_table_names())
    if _missing(tables, 'pub_groups'):
        op.create_table('pub_groups',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('slug', sa.String(length=120), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('is_active', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('exchange_points', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name')
        )
        op.create_index(op.f('ix_pub_groups_id'), 'pub_groups', ['id'], unique=False)
        op.create_index(op.f('ix_pub_groups_slug'), 'pub_groups', ['slug'], unique=True)
    if _missing(tables, 'pubs'):
        op.create_table('pubs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('slug', sa.String(length=120), nullable=False),
        sa.Column('city', sa.String(length=100), nullable=True),
        sa.Column('website', sa.String(length=255), nullable=True),
        sa.Column('is_active', sa.Boolean(), server_default='1', nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name')
        )
        op.create_index(op.f('ix_pubs_id'), 'pubs', ['id'], unique=False)
        op.create_index(op.f('ix_pubs_slug'), 'pubs', ['slug'], unique=True)
    if _missing(tables, 'system_settings'):
        op.create_table('system_settings',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('setup_completed', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id')
        )
    if _missing(tables, 'users'):
        op.create_table('users',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('username', sa.String(length=50), nullable=False),
        sa.Column('email', sa.String(length=100), nullable=False),
        sa.Column('hashed_password', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=True),
        sa.Column('is_verified', sa.Boolean(), nullable=True),
        sa.Column('is_admin', sa.Boolean(), nullable=True),
        sa.Column('verification_token', sa.String(length=255), nullable=True),
        sa.Column('verification_token_expires_at', sa.DateTime(), nullable=True),
        sa.Column('last_verification_email_sent', sa.DateTime(), nullable=True),
        sa.Column('reset_token', sa.String(length=255), nullable=True),
        sa.Column('reset_token_expires_at', sa.DateTime(), nullable=True),
        sa.Column('last_login', sa.DateTime(), nullable=True),
        sa.Column('is_oauth_user', sa.Boolean(), nullable=True),
        sa.Column('oauth_id', sa.String(length=255), nullable=True),
        sa.Column('oauth_provider', sa.String(length=50), nullable=True),
        sa.Column('additional_oauth_providers', sa.JSON(), nullable=True),
        sa.Column('first_name', sa.String(length=50), nullable=True),
        sa.Column('last_name', sa.String(length=50), nullable=True),
        sa.Column('picture', sa.String(length=255), nullable=True),
        sa.Column('picture_manually_deleted', sa.Boolean(), nullable=True),
        sa.Column('privacy_settings', sa.JSON(), nullable=True),
        sa.Column('display_name', sa.String(length=40), nullable=True),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_users_email'), 'users', ['email'], unique=True)
        op.create_index(op.f('ix_users_id'), 'users', ['id'], unique=False)
        op.create_index(op.f('ix_users_username'), 'users', ['username'], unique=True)
    if _missing(tables, 'leagues'):
        op.create_table('leagues',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('slug', sa.String(length=120), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('publisher_name', sa.String(length=100), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=True),
        sa.Column('placement_points', sa.JSON(), nullable=True),
        sa.Column('qr_points_tiebreaker', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('result_rounds', sa.Integer(), nullable=True),
        sa.Column('pub_id', sa.Integer(), nullable=True),
        sa.Column('pub_group_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
        sa.ForeignKeyConstraint(['pub_id'], ['pubs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['pub_group_id'], ['pub_groups.id'], ondelete='SET NULL')
        )
        op.create_index(op.f('ix_leagues_id'), 'leagues', ['id'], unique=False)
        op.create_index(op.f('ix_leagues_pub_group_id'), 'leagues', ['pub_group_id'], unique=False)
        op.create_index(op.f('ix_leagues_pub_id'), 'leagues', ['pub_id'], unique=False)
        op.create_index(op.f('ix_leagues_slug'), 'leagues', ['slug'], unique=True)
    if _missing(tables, 'oauth_accounts'):
        op.create_table('oauth_accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('provider', sa.String(length=50), nullable=True),
        sa.Column('provider_user_id', sa.String(length=255), nullable=True),
        sa.Column('access_token', sa.String(length=255), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('refresh_token', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_oauth_accounts_id'), 'oauth_accounts', ['id'], unique=False)
    if _missing(tables, 'pub_group_members'):
        op.create_table('pub_group_members',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('group_id', sa.Integer(), nullable=False),
        sa.Column('pub_id', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('group_id', 'pub_id', name='_pub_group_member_uc'),
        sa.ForeignKeyConstraint(['group_id'], ['pub_groups.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['pub_id'], ['pubs.id'], ondelete='CASCADE')
        )
        op.create_index(op.f('ix_pub_group_members_group_id'), 'pub_group_members', ['group_id'], unique=False)
        op.create_index(op.f('ix_pub_group_members_id'), 'pub_group_members', ['id'], unique=False)
        op.create_index(op.f('ix_pub_group_members_pub_id'), 'pub_group_members', ['pub_id'], unique=False)
    if _missing(tables, 'pub_publicans'):
        op.create_table('pub_publicans',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('pub_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('pub_id', 'user_id', name='_pub_publican_uc'),
        sa.ForeignKeyConstraint(['pub_id'], ['pubs.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], )
        )
        op.create_index(op.f('ix_pub_publicans_id'), 'pub_publicans', ['id'], unique=False)
        op.create_index(op.f('ix_pub_publicans_pub_id'), 'pub_publicans', ['pub_id'], unique=False)
        op.create_index(op.f('ix_pub_publicans_user_id'), 'pub_publicans', ['user_id'], unique=False)
    if _missing(tables, 'user_points'):
        op.create_table('user_points',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('points', sa.Float(), nullable=False),
        sa.Column('reason', sa.String(length=200), nullable=True),
        sa.Column('awarded_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_user_points_id'), 'user_points', ['id'], unique=False)
    if _missing(tables, 'events'):
        op.create_table('events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('location', sa.String(length=200), nullable=True),
        sa.Column('event_date', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('source', sa.String(length=30), nullable=True),
        sa.Column('external_id', sa.String(length=128), nullable=True),
        sa.Column('payload_hash', sa.String(length=64), nullable=True),
        sa.Column('quizmaster_id', sa.Integer(), nullable=True),
        sa.Column('quizmaster_name', sa.String(length=100), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='published', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('source', 'external_id', name='_event_source_external_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['quizmaster_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_events_id'), 'events', ['id'], unique=False)
        op.create_index(op.f('ix_events_league_id'), 'events', ['league_id'], unique=False)
    if _missing(tables, 'invitations'):
        op.create_table('invitations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=100), nullable=False),
        sa.Column('role', sa.String(length=20), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('venue', sa.String(length=200), nullable=True),
        sa.Column('pub_id', sa.Integer(), nullable=True),
        sa.Column('can_edit_all_nights', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('can_merge_teams', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('language', sa.String(length=5), nullable=True),
        sa.Column('invited_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_sent_at', sa.DateTime(), nullable=False),
        sa.Column('send_count', sa.Integer(), server_default='1', nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('accepted_at', sa.DateTime(), nullable=True),
        sa.Column('accepted_by', sa.Integer(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_by', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['pub_id'], ['pubs.id'], ondelete='CASCADE'),
        sa.UniqueConstraint('token_hash'),
        sa.ForeignKeyConstraint(['invited_by'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['accepted_by'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['revoked_by'], ['users.id'], ondelete='SET NULL')
        )
        op.create_index(op.f('ix_invitations_email'), 'invitations', ['email'], unique=False)
        op.create_index(op.f('ix_invitations_id'), 'invitations', ['id'], unique=False)
        op.create_index(op.f('ix_invitations_invited_by'), 'invitations', ['invited_by'], unique=False)
        op.create_index(op.f('ix_invitations_league_id'), 'invitations', ['league_id'], unique=False)
        op.create_index(op.f('ix_invitations_pub_id'), 'invitations', ['pub_id'], unique=False)
    if _missing(tables, 'league_quizmasters'):
        op.create_table('league_quizmasters',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('venue', sa.String(length=200), nullable=True),
        sa.Column('can_edit_all_nights', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('can_merge_teams', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'user_id', 'venue', name='_league_quizmaster_venue_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], )
        )
        op.create_index(op.f('ix_league_quizmasters_id'), 'league_quizmasters', ['id'], unique=False)
        op.create_index(op.f('ix_league_quizmasters_league_id'), 'league_quizmasters', ['league_id'], unique=False)
        op.create_index(op.f('ix_league_quizmasters_user_id'), 'league_quizmasters', ['user_id'], unique=False)
    if _missing(tables, 'qr_sets'):
        op.create_table('qr_sets',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], )
        )
        op.create_index(op.f('ix_qr_sets_id'), 'qr_sets', ['id'], unique=False)
        op.create_index(op.f('ix_qr_sets_league_id'), 'qr_sets', ['league_id'], unique=False)
    if _missing(tables, 'seasons'):
        op.create_table('seasons',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=False),
        sa.Column('halfway_date', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'name', name='_league_season_name_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], )
        )
        op.create_index(op.f('ix_seasons_id'), 'seasons', ['id'], unique=False)
        op.create_index(op.f('ix_seasons_league_id'), 'seasons', ['league_id'], unique=False)
    if _missing(tables, 'teams'):
        op.create_table('teams',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('logo_url', sa.String(length=255), nullable=True),
        sa.Column('is_public', sa.Boolean(), nullable=True),
        sa.Column('is_open', sa.Boolean(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('owner_id', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'name', name='_league_team_name_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_teams_id'), 'teams', ['id'], unique=False)
        op.create_index(op.f('ix_teams_league_id'), 'teams', ['league_id'], unique=False)
    if _missing(tables, 'venue_brands'):
        op.create_table('venue_brands',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=False),
        sa.Column('venue', sa.String(length=200), nullable=False),
        sa.Column('background_color', sa.String(length=7), nullable=True),
        sa.Column('accent_color', sa.String(length=7), nullable=True),
        sa.Column('logo_png', sa.LargeBinary(length=16777216), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'venue', name='_venue_brand_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ondelete='CASCADE')
        )
        op.create_index(op.f('ix_venue_brands_id'), 'venue_brands', ['id'], unique=False)
        op.create_index(op.f('ix_venue_brands_league_id'), 'venue_brands', ['league_id'], unique=False)
    if _missing(tables, 'venue_publicans'):
        op.create_table('venue_publicans',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('venue', sa.String(length=200), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'user_id', 'venue', name='_venue_publican_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_venue_publicans_id'), 'venue_publicans', ['id'], unique=False)
        op.create_index(op.f('ix_venue_publicans_league_id'), 'venue_publicans', ['league_id'], unique=False)
        op.create_index(op.f('ix_venue_publicans_user_id'), 'venue_publicans', ['user_id'], unique=False)
    if _missing(tables, 'event_attendees'):
        op.create_table('event_attendees',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('check_in_time', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_event_attendees_id'), 'event_attendees', ['id'], unique=False)
    if _missing(tables, 'event_changes'):
        op.create_table('event_changes',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('action', sa.String(length=20), nullable=False),
        sa.Column('summary', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_event_changes_event_id'), 'event_changes', ['event_id'], unique=False)
        op.create_index(op.f('ix_event_changes_id'), 'event_changes', ['id'], unique=False)
    if _missing(tables, 'event_players'):
        op.create_table('event_players',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('name_key', sa.String(length=100), nullable=False),
        sa.Column('source', sa.String(length=30), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_id', 'name_key', name='_event_player_name_uc'),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_event_players_event_id'), 'event_players', ['event_id'], unique=False)
        op.create_index(op.f('ix_event_players_id'), 'event_players', ['id'], unique=False)
        op.create_index(op.f('ix_event_players_name_key'), 'event_players', ['name_key'], unique=False)
        op.create_index(op.f('ix_event_players_team_id'), 'event_players', ['team_id'], unique=False)
        op.create_index(op.f('ix_event_players_user_id'), 'event_players', ['user_id'], unique=False)
    if _missing(tables, 'event_results'):
        op.create_table('event_results',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('rank', sa.Integer(), nullable=True),
        sa.Column('points', sa.Float(), nullable=False),
        sa.Column('score', sa.Float(), nullable=True),
        sa.Column('round_scores', sa.JSON(), nullable=True),
        sa.Column('tiebreak', sa.Float(), nullable=True),
        sa.Column('source', sa.String(length=30), nullable=False),
        sa.Column('entered_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_id', 'team_id', name='_event_team_result_uc'),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['entered_by'], ['users.id'], )
        )
        op.create_index(op.f('ix_event_results_event_id'), 'event_results', ['event_id'], unique=False)
        op.create_index(op.f('ix_event_results_id'), 'event_results', ['id'], unique=False)
        op.create_index(op.f('ix_event_results_team_id'), 'event_results', ['team_id'], unique=False)
    if _missing(tables, 'invitation_sends'):
        op.create_table('invitation_sends',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('invitation_id', sa.Integer(), nullable=True),
        sa.Column('inviter_id', sa.Integer(), nullable=False),
        sa.Column('sent_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['invitation_id'], ['invitations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['inviter_id'], ['users.id'], ondelete='CASCADE')
        )
        op.create_index(op.f('ix_invitation_sends_id'), 'invitation_sends', ['id'], unique=False)
        op.create_index(op.f('ix_invitation_sends_invitation_id'), 'invitation_sends', ['invitation_id'], unique=False)
        op.create_index('ix_invitation_sends_inviter_sent', 'invitation_sends', ['inviter_id', 'sent_at'], unique=False)
    if _missing(tables, 'qr_codes'):
        op.create_table('qr_codes',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('code', sa.String(length=128), nullable=False),
        sa.Column('points', sa.Float(), nullable=False),
        sa.Column('title', sa.String(length=100), nullable=True),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column('qr_set_id', sa.Integer(), nullable=True),
        sa.Column('achievement_name', sa.String(length=255), nullable=True),
        sa.Column('is_achievement_only', sa.Boolean(), nullable=True),
        sa.Column('redeemed_by', sa.Integer(), nullable=True),
        sa.Column('redeemed_at_team', sa.Integer(), nullable=True),
        sa.Column('redeemed_at', sa.DateTime(), nullable=True),
        sa.Column('used', sa.Boolean(), nullable=True),
        sa.Column('max_uses', sa.Integer(), nullable=True),
        sa.Column('use_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('event_id', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['qr_set_id'], ['qr_sets.id'], ),
        sa.ForeignKeyConstraint(['redeemed_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['redeemed_at_team'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], )
        )
        op.create_index(op.f('ix_qr_codes_code'), 'qr_codes', ['code'], unique=True)
        op.create_index(op.f('ix_qr_codes_id'), 'qr_codes', ['id'], unique=False)
        op.create_index(op.f('ix_qr_codes_league_id'), 'qr_codes', ['league_id'], unique=False)
    if _missing(tables, 'team_aliases'):
        op.create_table('team_aliases',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('league_id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('name_key', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league_id', 'name_key', name='_league_alias_key_uc'),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], ),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE')
        )
        op.create_index(op.f('ix_team_aliases_id'), 'team_aliases', ['id'], unique=False)
        op.create_index(op.f('ix_team_aliases_league_id'), 'team_aliases', ['league_id'], unique=False)
        op.create_index(op.f('ix_team_aliases_team_id'), 'team_aliases', ['team_id'], unique=False)
    if _missing(tables, 'team_join_requests'):
        op.create_table('team_join_requests',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('message', sa.String(length=500), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=True),
        sa.Column('request_token', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('team_id', 'user_id', 'status', name='_team_user_request_status_uc'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], )
        )
        op.create_index(op.f('ix_team_join_requests_id'), 'team_join_requests', ['id'], unique=False)
        op.create_index(op.f('ix_team_join_requests_request_token'), 'team_join_requests', ['request_token'], unique=True)
    if _missing(tables, 'team_membership'):
        op.create_table('team_membership',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=False),
        sa.Column('is_admin', sa.Boolean(), nullable=True),
        sa.Column('is_captain', sa.Boolean(), nullable=True),
        sa.Column('joined_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'team_id', name='_user_team_uc'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], )
        )
        op.create_index(op.f('ix_team_membership_id'), 'team_membership', ['id'], unique=False)
    if _missing(tables, 'qr_redemptions'):
        op.create_table('qr_redemptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('qr_code_id', sa.Integer(), nullable=True),
        sa.Column('code', sa.String(length=128), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('team_id', sa.Integer(), nullable=True),
        sa.Column('league_id', sa.Integer(), nullable=True),
        sa.Column('points', sa.Float(), nullable=False),
        sa.Column('redeemed_at', sa.DateTime(), nullable=False),
        sa.Column('source', sa.String(length=20), nullable=False),
        sa.Column('client_ip', sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('qr_code_id', 'team_id', name='uq_qr_redemption_code_team'),
        sa.UniqueConstraint('qr_code_id', 'user_id', name='uq_qr_redemption_code_user'),
        sa.ForeignKeyConstraint(['qr_code_id'], ['qr_codes.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['league_id'], ['leagues.id'], )
        )
        op.create_index(op.f('ix_qr_redemptions_id'), 'qr_redemptions', ['id'], unique=False)
        op.create_index(op.f('ix_qr_redemptions_league_id'), 'qr_redemptions', ['league_id'], unique=False)
        op.create_index(op.f('ix_qr_redemptions_qr_code_id'), 'qr_redemptions', ['qr_code_id'], unique=False)
        op.create_index(op.f('ix_qr_redemptions_redeemed_at'), 'qr_redemptions', ['redeemed_at'], unique=False)
        op.create_index(op.f('ix_qr_redemptions_team_id'), 'qr_redemptions', ['team_id'], unique=False)
        op.create_index(op.f('ix_qr_redemptions_user_id'), 'qr_redemptions', ['user_id'], unique=False)
    if _missing(tables, 'team_achievements'):
        op.create_table('team_achievements',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('team_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('achieved_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('qr_code_id', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ),
        sa.ForeignKeyConstraint(['qr_code_id'], ['qr_codes.id'], )
        )
        op.create_index(op.f('ix_team_achievements_id'), 'team_achievements', ['id'], unique=False)

    # The old startup (ensure_default_league in app/db_migrations.py) always
    # made sure this row exists; league_context relies on it.
    leagues = sa.table(
        "leagues",
        sa.column("name", sa.String), sa.column("slug", sa.String), sa.column("description", sa.Text),
        sa.column("publisher_name", sa.String), sa.column("is_active", sa.Boolean),
    )
    exists = None
    if not offline:
        exists = bind.execute(sa.select(leagues.c.slug).where(leagues.c.slug == DEFAULT_LEAGUE["slug"])).first()
    if exists is None:
        op.bulk_insert(leagues, [DEFAULT_LEAGUE])
