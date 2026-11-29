"""Tests for the team create / join / approve / leave flows in app/views/teams/actions.py.

The route functions are called directly with an in-memory SQLite session, a
minimal request stand-in and a template stub, so no web server, mail server
or MySQL instance is needed.
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.league_context import get_default_league
from app.models import Base, League, Team, TeamJoinRequest, TeamMembership, User
from app.views.teams import actions


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def rendered(monkeypatch):
    """Replace template rendering with a recorder and return the recorded calls."""
    calls = []

    def fake_template_response(name, context, *args, **kwargs):
        calls.append((name, context))
        return SimpleNamespace(template=name, context=context)

    monkeypatch.setattr(actions.templates, "TemplateResponse", fake_template_response)
    return calls


@pytest.fixture()
def sent_mail(monkeypatch):
    """Capture outgoing notification mails instead of sending them."""
    sent = []

    async def fake_join_notification(**kwargs):
        sent.append(("join_request", kwargs))

    async def fake_join_response(**kwargs):
        sent.append(("join_response", kwargs))

    monkeypatch.setattr(actions, "send_team_join_request_notification", fake_join_notification)
    monkeypatch.setattr(actions, "send_join_request_response", fake_join_response)
    return sent


def make_request(user_id=None):
    session = {"user_id": user_id} if user_id else {}
    return SimpleNamespace(session=session)


def make_user(db, username):
    user = User(username=username, email=f"{username}@example.com", hashed_password="hash", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def make_team(db, name="Quizzly Bears", is_open=False, owner=None, captain=None):
    league = get_default_league(db)
    team = Team(name=name, league_id=league.id, is_open=is_open, owner_id=owner.id if owner else None)
    db.add(team)
    db.commit()
    db.refresh(team)
    if captain:
        db.add(TeamMembership(team_id=team.id, user_id=captain.id, is_admin=False, is_captain=True))
        db.commit()
    return team


def run(coro):
    return asyncio.run(coro)


def join(db, team, user, message=""):
    return run(
        actions.join_team_request(
            request=make_request(user.id),
            team_id=team.id,
            background_tasks=BackgroundTasks(),
            message=message,
            db=db,
            current_user=user,
        )
    )


def membership(db, team, user):
    return db.query(TeamMembership).filter_by(team_id=team.id, user_id=user.id).first()


# --- create -----------------------------------------------------------------


def test_create_team_makes_creator_admin_and_captain(db_session):
    creator = make_user(db_session, "creator")

    response = run(
        actions.create_team_post(
            request=make_request(creator.id),
            name="Pub Pundits",
            description="We know things",
            logo_url="",
            is_open=True,
            league_id=None,
            db=db_session,
            current_user=creator,
        )
    )

    team = db_session.query(Team).filter_by(name="Pub Pundits").one()
    assert response.status_code == 303
    assert team.owner_id == creator.id
    assert team.league_id == get_default_league(db_session).id
    assert team.is_open is True
    member = membership(db_session, team, creator)
    assert member.is_admin is True
    assert member.is_captain is True


def test_create_team_rejects_duplicate_name_in_same_league(db_session):
    creator = make_user(db_session, "creator")
    make_team(db_session, name="Pub Pundits")

    response = run(
        actions.create_team_post(
            request=make_request(creator.id),
            name="Pub Pundits",
            league_id=None,
            db=db_session,
            current_user=creator,
        )
    )

    assert response.status_code == 303
    assert "error=Team+name+already+exists" in response.headers["location"]
    assert db_session.query(Team).filter_by(name="Pub Pundits").count() == 1


def test_create_team_allows_same_name_in_another_league(db_session):
    creator = make_user(db_session, "creator")
    make_team(db_session, name="Pub Pundits")
    other = League(name="Tuesday League", slug="tuesday", is_active=True)
    db_session.add(other)
    db_session.commit()

    run(
        actions.create_team_post(
            request=make_request(creator.id),
            name="Pub Pundits",
            description="",
            logo_url="",
            is_open=False,
            league_id=other.id,
            db=db_session,
            current_user=creator,
        )
    )

    league_ids = {t.league_id for t in db_session.query(Team).filter_by(name="Pub Pundits")}
    assert league_ids == {get_default_league(db_session).id, other.id}


def test_create_team_requires_login(db_session):
    response = run(
        actions.create_team_post(request=make_request(), name="Nobody's Team", db=db_session, current_user=None)
    )

    assert response.headers["location"] == "/auth/login"
    assert db_session.query(Team).count() == 0


# --- join -------------------------------------------------------------------


def test_join_open_team_adds_member_directly(db_session, sent_mail):
    player = make_user(db_session, "player")
    team = make_team(db_session, is_open=True)

    response = join(db_session, team, player)

    assert "joined+the+team+successfully" in response.headers["location"]
    member = membership(db_session, team, player)
    assert member is not None
    assert member.is_admin is False
    assert member.is_captain is False
    assert db_session.query(TeamJoinRequest).count() == 0
    assert sent_mail == []


def test_join_closed_team_creates_pending_request_and_notifies_captain(db_session, sent_mail):
    captain = make_user(db_session, "captain")
    player = make_user(db_session, "player")
    team = make_team(db_session, is_open=False, captain=captain)

    response = join(db_session, team, player, message="Let me in")

    assert "submitted+for+approval" in response.headers["location"]
    assert membership(db_session, team, player) is None
    join_request = db_session.query(TeamJoinRequest).one()
    assert join_request.status == "pending"
    assert join_request.message == "Let me in"
    assert len(join_request.request_token) >= 32
    assert [(kind, mail["captain_email"]) for kind, mail in sent_mail] == [("join_request", "captain@example.com")]
    assert sent_mail[0][1]["approval_token"] == join_request.request_token


def test_join_closed_team_twice_keeps_single_pending_request(db_session, sent_mail):
    player = make_user(db_session, "player")
    team = make_team(db_session, is_open=False)

    join(db_session, team, player)
    response = join(db_session, team, player)

    assert "pending+approval" in response.headers["location"]
    assert db_session.query(TeamJoinRequest).count() == 1


def test_join_when_already_member_changes_nothing(db_session, sent_mail):
    player = make_user(db_session, "player")
    team = make_team(db_session, is_open=False)
    db_session.add(TeamMembership(team_id=team.id, user_id=player.id))
    db_session.commit()

    response = join(db_session, team, player)

    assert response.headers["location"] == f"/teams/{team.id}"
    assert db_session.query(TeamJoinRequest).count() == 0
    assert db_session.query(TeamMembership).filter_by(team_id=team.id).count() == 1


def test_join_inactive_team_is_not_found(db_session, rendered, sent_mail):
    player = make_user(db_session, "player")
    team = make_team(db_session, is_open=True)
    team.is_active = False
    db_session.commit()

    join(db_session, team, player)

    assert rendered == [("error.html", {"request": rendered[0][1]["request"], "error": "Team not found"})]
    assert membership(db_session, team, player) is None


def test_direct_join_redirects_closed_team_to_request_page(db_session):
    player = make_user(db_session, "player")
    closed = make_team(db_session, name="Closed Shop", is_open=False)
    open_team = make_team(db_session, name="Open House", is_open=True)

    closed_response = actions.direct_join_team(make_request(player.id), closed.id, db=db_session)
    open_response = actions.direct_join_team(make_request(player.id), open_team.id, db=db_session)

    assert closed_response.headers["location"] == f"/teams/{closed.id}/join"
    assert membership(db_session, closed, player) is None
    assert open_response.headers["location"] == f"/teams/{open_team.id}"
    assert membership(db_session, open_team, player) is not None


# --- approve / deny ---------------------------------------------------------


def pending_request(db, team, user, token="token-123"):
    join_request = TeamJoinRequest(team_id=team.id, user_id=user.id, request_token=token)
    db.add(join_request)
    db.commit()
    return join_request


def test_captain_approves_join_request(db_session, rendered, sent_mail):
    captain = make_user(db_session, "captain")
    player = make_user(db_session, "player")
    team = make_team(db_session, captain=captain)
    join_request = pending_request(db_session, team, player)

    run(actions.approve_join_request(make_request(captain.id), join_request.request_token, db=db_session))

    db_session.refresh(join_request)
    assert join_request.status == "approved"
    assert membership(db_session, team, player) is not None
    assert rendered[0][0] == "teams/request_processed.html"
    assert sent_mail[0][0] == "join_response"
    assert sent_mail[0][1]["approved"] is True


def test_outsider_cannot_approve_join_request(db_session, rendered, sent_mail):
    outsider = make_user(db_session, "outsider")
    player = make_user(db_session, "player")
    team = make_team(db_session)
    join_request = pending_request(db_session, team, player)

    run(actions.approve_join_request(make_request(outsider.id), join_request.request_token, db=db_session))

    db_session.refresh(join_request)
    assert join_request.status == "pending"
    assert membership(db_session, team, player) is None
    assert rendered[0][0] == "error.html"
    assert "permission" in rendered[0][1]["error"]
    assert sent_mail == []


def test_processed_request_cannot_be_approved_again(db_session, rendered, sent_mail):
    owner = make_user(db_session, "owner")
    player = make_user(db_session, "player")
    team = make_team(db_session, owner=owner)
    join_request = pending_request(db_session, team, player)

    run(actions.deny_join_request(make_request(owner.id), join_request.request_token, db=db_session))
    run(actions.approve_join_request(make_request(owner.id), join_request.request_token, db=db_session))

    db_session.refresh(join_request)
    assert join_request.status == "denied"
    assert membership(db_session, team, player) is None
    assert rendered[1] == (
        "error.html",
        {"request": rendered[1][1]["request"], "error": "This request has already been processed"},
    )


# --- leave ------------------------------------------------------------------


def test_member_can_leave_but_owner_cannot(db_session):
    owner = make_user(db_session, "owner")
    player = make_user(db_session, "player")
    team = make_team(db_session, owner=owner)
    db_session.add_all(
        [
            TeamMembership(team_id=team.id, user_id=owner.id, is_admin=True, is_captain=True),
            TeamMembership(team_id=team.id, user_id=player.id),
        ]
    )
    db_session.commit()

    owner_response = actions.leave_team(make_request(owner.id), team.id, db=db_session)
    player_response = actions.leave_team(make_request(player.id), team.id, db=db_session)

    assert "owner+cannot+leave" in owner_response.headers["location"]
    assert membership(db_session, team, owner) is not None
    assert "Successfully+left" in player_response.headers["location"]
    assert membership(db_session, team, player) is None
