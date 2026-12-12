#!/usr/bin/env python3
"""Role matrix (#153, #154): nobody acts outside the league or pub they were given.

Two leagues A and B, each run by its own pub ("Pub Alpha", "Pub Beta"). Every
role exists once, scoped to league/pub A only:

* ``qm_a``         LeagueQuizmaster for venue "Pub Alpha" (may edit every night, may merge)
* ``qm_a_wide``    LeagueQuizmaster for all venues of league A (both rights)
* ``venue_pub_a``  VenuePublican of "Pub Alpha" in league A
* ``pub_pub_a``    PubPublican of pub A (rights for every league the pub runs)
* ``captain_a``    owner/captain/admin of a team in league A
* ``member_a``     plain member of that team
* ``outsider``     logged in, no role at all
* anonymous

Each of them hits every state-changing and every non-public read route with
B's ids (path, query string and form fields). Expected: a refusal (401/403/404
or a redirect away; anonymous users go to the login), no B data in a page that
falls back to the user's own scope, and B's data unchanged byte for byte.
The positive controls at the end show the same requests work in league A, so
the refusals are not just broken fixtures.
"""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.auth.middleware import SessionAuthBackend
from app.db import get_db as app_get_db
from app.models import (
    ApiKey,
    Base,
    Event,
    EventResult,
    Invitation,
    League,
    LeagueQuizmaster,
    Pub,
    PubNews,
    PubPublican,
    PubTable,
    PubWebhook,
    QRCode,
    QRSet,
    Season,
    TableBooking,
    Team,
    TeamMembership,
    User,
    VenueBrand,
    VenuePublican,
)
from app.quiz_results import SECRET_ENV
from app.templates_config import templates
from app.views import (
    admin,
    admin_leagues,
    admin_pubs,
    api_keys,
    bookings,
    calendar,
    checkin,
    invitations,
    leaderboard,
    leagues,
    pub_pages,
    pub_setup,
    pub_webhooks,
    public,
    qr,
    quiz_results,
    quizmaster,
    redeem,
    schedule,
)
from app.views import teams as team_views
from app.views.checkin import checkin_signature
from app.views.qr import make_admin_code

APP_DIR = Path(__file__).resolve().parents[3] / "app"
TOKEN = "csrf-test-token"
SECRET = "Beta Secret"  # in every name of league B's data: must never show up for A users
PAST = datetime(2026, 11, 2, 19, 30)
FUTURE = datetime.combine(date.today() + timedelta(days=12), datetime.min.time()).replace(hour=19, minute=30)


# --------------------------------------------------------------------------- #
# App and database
# --------------------------------------------------------------------------- #

@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    # Every module that opens its own session (views, auth middleware, helpers).
    for name, module in list(sys.modules.items()):
        if (name == "app" or name.startswith("app.")) and hasattr(module, "SessionLocal"):
            monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.setenv(SECRET_ENV, "webhook-secret-for-tests")
    return session_factory


def build_app(session_factory) -> FastAPI:
    """The routers of app/main.py in the same order (without auth/setup/static pages)."""
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(qr.router, prefix="/qr")
    app.include_router(qr.public_router, prefix="/qr")
    app.include_router(redeem.router, prefix="/redeem")
    app.include_router(team_views.router, prefix="/teams")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")
    app.include_router(admin_pubs.router, prefix="/admin/pubs")
    app.include_router(admin_pubs.groups_router, prefix="/admin/pub-groups")
    app.include_router(admin.router, prefix="/admin")
    app.include_router(admin_pubs.public_router, prefix="/leaderboard")
    app.include_router(leaderboard.router, prefix="/leaderboard")
    app.include_router(leagues.router, prefix="/leagues")
    app.include_router(pub_pages.router, prefix="/pubs")
    app.include_router(pub_pages.manage_router, prefix="/quizmaster/pubs")
    app.include_router(pub_webhooks.manage_router, prefix="/quizmaster/pubs")
    app.include_router(api_keys.router, prefix="/quizmaster/api-keys")
    app.include_router(pub_setup.router, prefix="/quizmaster/setup")
    app.include_router(bookings.router, prefix="/pubs")
    app.include_router(bookings.manage_router, prefix="/quizmaster/pubs")
    app.include_router(public.api_router, prefix="/api/public")
    app.include_router(checkin.router, prefix="/checkin")
    app.include_router(quiz_results.router, prefix="/api")
    app.include_router(schedule.router, prefix="/quizmaster/schedule")
    app.include_router(quizmaster.router, prefix="/quizmaster")
    app.include_router(calendar.router, prefix="/leagues")
    app.include_router(invitations.router, prefix="/invitations")
    app.include_router(invitations.accept_router, prefix="/invite")

    def override():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[app_get_db] = override
    app.dependency_overrides[api_keys.get_db] = override

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        # Valid form tokens for every module, so a refusal is never just a CSRF failure.
        for key in (quizmaster.CSRF_SESSION_KEY, invitations.CSRF_SESSION_KEY, admin_leagues.CSRF_SESSION_KEY):
            request.session[key] = TOKEN
        return {"ok": True}

    return app


def snapshot(session_factory) -> dict:
    """Every row of every table: a refused request must not change anything."""
    session = session_factory()
    try:
        with session.connection() as conn:
            return {
                table.name: sorted(repr(tuple(row)) for row in conn.execute(table.select()))
                for table in Base.metadata.sorted_tables
            }
    finally:
        session.close()


def diff(before: dict, after: dict) -> dict:
    return {name: {"before": sorted(set(before[name]) - set(after[name])),
                   "after": sorted(set(after[name]) - set(before[name]))}
            for name in before if before[name] != after[name]}


# --------------------------------------------------------------------------- #
# The world: league A and league B
# --------------------------------------------------------------------------- #

def _side(db, key: str, label: str) -> dict:
    """One league with its pub, teams, nights, cards, news, booking, invitation and QR set."""
    pub = Pub(name=f"Pub {label}", slug=f"pub-{key}", city="Köln", booking_mode="reservations")
    db.add(pub)
    db.flush()
    league = League(name=f"Liga {label}", slug=f"liga-{key}", is_active=True, pub_id=pub.id)
    db.add(league)
    db.flush()
    venue = pub.name
    prefix = SECRET if key == "b" else f"{label} Visible"
    season = Season(league_id=league.id, name="2026", start_date=date(2026, 1, 1), end_date=date(2027, 12, 31))
    db.add(season)
    team1 = Team(name=f"{prefix} Team One", league_id=league.id, is_active=True, is_public=True)
    team2 = Team(name=f"{prefix} Team Two", league_id=league.id, is_active=True, is_public=True)
    team3 = Team(name=f"{prefix} Team Three", league_id=league.id, is_active=True, is_public=True)  # no nights
    db.add_all([team1, team2, team3])
    db.flush()

    def night(name, status, when, with_results=True):
        event = Event(name=name, league_id=league.id, location=venue, event_date=when, source="manual",
                      status=status)
        db.add(event)
        db.flush()
        if with_results:
            db.add(EventResult(event_id=event.id, team_id=team1.id, points=40, rank=1))
            db.add(EventResult(event_id=event.id, team_id=team2.id, points=30, rank=2))
        return event

    published = night(f"{prefix} Night", "published", PAST)
    draft = night(f"{prefix} Draft", "draft", PAST + timedelta(days=7))
    planned = night(f"{prefix} Planned", "planned", FUTURE, with_results=False)  # holds a table booking
    free = night(f"{prefix} Planned Free", "planned", FUTURE + timedelta(days=7), with_results=False)
    card = QRCode(code=f"card-{key}", points=0, league_id=league.id, event_id=published.id, prize="first",
                  bound_team_id=team1.id, title="1st place", max_uses=100)
    qr_set = QRSet(name=f"{prefix} Set", league_id=league.id)
    db.add_all([card, qr_set])
    db.flush()
    db.add(QRCode(code=f"set-code-{key}", points=5, league_id=league.id, qr_set_id=qr_set.id, title="Bonus"))
    news = PubNews(pub_id=pub.id, title=f"{prefix} News", body="", starts_on=date(2026, 1, 1))
    table = PubTable(pub_id=pub.id, label="T1", seats=6)
    db.add_all([news, table])
    db.flush()
    booking = TableBooking(event_id=planned.id, pub_table_id=table.id, slot=f"{planned.id}:{table.id}",
                           status="reserved", team_name=f"{prefix} Booker", persons=4, token_hash=f"hash-{key}",
                           email=f"booker-{key}@example.com")
    brand = VenueBrand(league_id=league.id, venue=venue, background_color="#112233", accent_color="#445566")
    webhook = PubWebhook(pub_id=pub.id, url=f"https://hooks.example.com/{key}", secret=f"whsec-{key}-" + "s" * 40)
    db.add_all([booking, brand, webhook])
    db.flush()
    return {"season": season, "webhook": webhook, "pub": pub, "league": league, "venue": venue, "team1": team1, "team2": team2, "team3": team3,
            "event": published, "draft": draft, "planned": planned, "free": free, "card": card, "qr_set": qr_set,
            "news": news, "booking": booking}


@pytest.fixture()
def world(factory):
    db = factory()
    a = _side(db, "a", "Alpha")
    b = _side(db, "b", "Beta")

    def user(name, **extra):
        row = User(username=name, email=f"{name}@example.com", hashed_password="x", is_active=True,
                   is_verified=True, **extra)
        db.add(row)
        db.flush()
        return row

    users = {name: user(name) for name in ("qm_a", "qm_a_wide", "venue_pub_a", "pub_pub_a", "captain_a",
                                           "member_a", "outsider", "qm_b", "qm_a_plain")}
    users["admin"] = user("admin_user", is_admin=True)
    la, lb = a["league"], b["league"]
    db.add_all([
        LeagueQuizmaster(league_id=la.id, user_id=users["qm_a"].id, venue=a["venue"],
                         can_edit_all_nights=True, can_merge_teams=True),
        LeagueQuizmaster(league_id=la.id, user_id=users["qm_a_wide"].id, venue=None,
                         can_edit_all_nights=True, can_merge_teams=True),
        LeagueQuizmaster(league_id=la.id, user_id=users["qm_a_plain"].id, venue=a["venue"]),  # no extra rights
        VenuePublican(league_id=la.id, user_id=users["venue_pub_a"].id, venue=a["venue"]),
        PubPublican(pub_id=a["pub"].id, user_id=users["pub_pub_a"].id),
        TeamMembership(user_id=users["captain_a"].id, team_id=a["team1"].id, is_admin=True, is_captain=True),
        TeamMembership(user_id=users["member_a"].id, team_id=a["team1"].id),
    ])
    a["team1"].owner_id = users["captain_a"].id
    grant_b = LeagueQuizmaster(league_id=lb.id, user_id=users["qm_b"].id, venue=b["venue"])
    db.add(grant_b)
    db.flush()
    invite_b = Invitation(email="new-qm@example.com", role="quizmaster", league_id=lb.id, venue=b["venue"],
                          token_hash="invite-hash-b", expires_at=datetime.utcnow() + timedelta(days=10),
                          invited_by=users["admin"].id)
    invite_pub_b = Invitation(email="new-pub@example.com", role="pub_publican", pub_id=b["pub"].id,
                              token_hash="invite-hash-pub-b", expires_at=datetime.utcnow() + timedelta(days=10),
                              invited_by=users["admin"].id)
    api_key_b = ApiKey(league_id=lb.id, user_id=users["qm_b"].id, name=f"{SECRET} Key", prefix="bkeyprefix01",
                       key_hash="k" * 64, scopes=["read"])
    db.add_all([invite_b, invite_pub_b, api_key_b])
    db.commit()
    data = {
        "a": {key: getattr(value, "id", value) for key, value in a.items()},
        "b": {key: getattr(value, "id", value) for key, value in b.items()},
        "users": {name: row.id for name, row in users.items()},
    }
    data["b"].update(grant=grant_b.id, invite=invite_b.id, invite_pub=invite_pub_b.id, api_key=api_key_b.id,
                     slug="liga-b", pub_slug="pub-b")
    data["a"].update(slug="liga-a", pub_slug="pub-a")
    db.close()
    return data


@pytest.fixture()
def client(factory, world):
    with TestClient(build_app(factory), follow_redirects=False) as test_client:
        yield test_client


def login(client, user_id):
    client.cookies.clear()
    if user_id is not None:
        assert client.get(f"/_test/login/{user_id}").status_code == 200


# --------------------------------------------------------------------------- #
# Requests against league B
# --------------------------------------------------------------------------- #

def results_form(side: dict, **extra) -> dict:
    form = {"csrf_token": TOKEN, "league_id": str(side["league"]), "venue": side["venue"], "name": "Hijack",
            "event_date": "2026-11-20", "quizmaster_name": "x", "action": "publish", "confirm_new": "1",
            "team_name": ["Hijackers", "Other"], "points": ["99", "1"]}
    form.update(extra)
    return form


def b_requests(w: dict) -> list:
    """(method, path, form) for every non-public route, aimed at league B's data."""
    b, a = w["b"], w["a"]
    lb, venue = b["league"], b["venue"]
    venue_q = f"league_id={lb}&venue=Pub%20Beta"
    admin_code = make_admin_code(b["qr_set"])
    sig = checkin_signature(a["league"], a["venue"])
    return [
        # Quizmaster area
        ("POST", "/quizmaster/results/new", results_form(b)),
        ("GET", f"/quizmaster/events/{b['event']}/edit", None),
        ("GET", f"/quizmaster/events/{b['draft']}/edit", None),
        ("POST", f"/quizmaster/events/{b['event']}/edit", results_form(b)),
        ("POST", f"/quizmaster/events/{b['draft']}/edit", results_form(b)),
        ("POST", f"/quizmaster/events/{b['event']}/winner-cards", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/events/{b['event']}/winner-cards/{b['card']}/reset", {"csrf_token": TOKEN}),
        ("GET", f"/quizmaster/teams?league_id={lb}", None),
        ("POST", "/quizmaster/teams/merge", {"csrf_token": TOKEN, "source_id": str(b["team3"]),
                                             "target_id": str(b["team1"])}),
        ("GET", f"/quizmaster/venue?{venue_q}", None),
        ("POST", "/quizmaster/venue/quizmasters", {"csrf_token": TOKEN, "league_id": str(lb), "venue": venue,
                                                   "account": "outsider", "can_edit_all_nights": "1"}),
        ("POST", f"/quizmaster/venue/quizmasters/{b['grant']}", {"csrf_token": TOKEN, "league_id": str(lb),
                                                                 "venue": venue, "action": "remove"}),
        ("POST", f"/quizmaster/venue/quizmasters/{b['grant']}", {"csrf_token": TOKEN, "league_id": str(lb),
                                                                 "venue": venue, "can_edit_all_nights": "1"}),
        ("POST", "/quizmaster/venue/brand", {"csrf_token": TOKEN, "league_id": str(lb), "venue": venue,
                                             "background_color": "#000000", "accent_color": "#ffffff"}),
        ("GET", f"/quizmaster/venue/brand-preview.png?{venue_q}", None),
        # Season plan
        ("POST", "/quizmaster/schedule/series", {"csrf_token": TOKEN, "league_id": str(lb), "venue": venue,
                                                 "name": "Hijack", "start_date": FUTURE.date().isoformat(),
                                                 "start_time": "19:30", "interval_days": "7", "count": "2"}),
        ("POST", "/quizmaster/schedule/rename-venue", {"csrf_token": TOKEN, "league_id": str(lb),
                                                       "old_venue": venue, "new_venue": "Elsewhere"}),
        ("POST", f"/quizmaster/schedule/{b['free']}/move", {"csrf_token": TOKEN, "time": "20:00",
                                                            "date": (FUTURE.date() + timedelta(days=1)).isoformat()}),
        ("POST", f"/quizmaster/schedule/{b['free']}/cancel", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/schedule/{b['planned']}/restore", {"csrf_token": TOKEN}),
        # Pub management: showcase, news, social kit, bookings
        ("GET", f"/quizmaster/pubs/{b['pub']}/edit", None),
        ("POST", f"/quizmaster/pubs/{b['pub']}/edit", {"csrf_token": TOKEN, "tagline": "Hijacked"}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/news", {"csrf_token": TOKEN, "news_title": "Hijacked",
                                                      "news_starts_on": "2026-12-01"}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/news/{b['news']}/delete", {"csrf_token": TOKEN}),
        ("GET", f"/quizmaster/pubs/{b['pub']}/social", None),
        ("GET", f"/quizmaster/pubs/{b['pub']}/bookings", None),
        ("POST", f"/quizmaster/pubs/{b['pub']}/bookings", {"csrf_token": TOKEN, "booking_mode": "none"}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/bookings/{b['booking']}/cancel", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/bookings/{b['booking']}/paid-out", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/bookings/{b['booking']}/refunded", {"csrf_token": TOKEN}),
        # IDOR: A's pub in the path, B's booking / news in the path behind it
        ("POST", f"/quizmaster/pubs/{a['pub']}/bookings/{b['booking']}/cancel", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{a['pub']}/news/{b['news']}/delete", {"csrf_token": TOKEN}),
        # Invitations
        ("POST", "/invitations", {"csrf_token": TOKEN, "role": "quizmaster", "email": "x@example.com",
                                  "league_id": str(lb), "venue": venue, "return_to": "/quizmaster/"}),
        ("POST", "/invitations", {"csrf_token": TOKEN, "role": "quizmaster", "email": "x@example.com",
                                  "league_id": str(lb), "return_to": "/quizmaster/"}),
        ("POST", "/invitations", {"csrf_token": TOKEN, "role": "venue_publican", "email": "x@example.com",
                                  "league_id": str(lb), "venue": venue, "return_to": "/quizmaster/"}),
        ("POST", "/invitations", {"csrf_token": TOKEN, "role": "pub_publican", "email": "x@example.com",
                                  "pub_id": str(b["pub"]), "return_to": "/quizmaster/"}),
        ("POST", "/invitations/link", {"csrf_token": TOKEN, "role": "quizmaster", "label": "Kim",
                                       "league_id": str(lb), "venue": venue, "return_to": "/quizmaster/"}),
        ("POST", f"/invitations/{b['invite']}/resend", {"csrf_token": TOKEN, "return_to": "/quizmaster/"}),
        ("POST", f"/invitations/{b['invite']}/revoke", {"csrf_token": TOKEN, "return_to": "/quizmaster/"}),
        ("POST", f"/invitations/{b['invite_pub']}/revoke", {"csrf_token": TOKEN, "return_to": "/quizmaster/"}),
        # QR sets and codes (admin only)
        ("GET", f"/qr/?league_id={lb}", None),
        ("POST", "/qr/sets", {"name": "Hijack", "league_id": str(lb)}),
        ("GET", f"/qr/sets/{b['qr_set']}", None),
        ("POST", f"/qr/sets/{b['qr_set']}/codes", {"title": "Hijack", "points": "50"}),
        ("POST", f"/qr/generate/50?league_id={lb}", {"csrf_token": TOKEN}),
        ("GET", f"/qr/sets/{b['qr_set']}/generate-admin", None),
        ("GET", f"/qr/admin-link/{admin_code}", None),
        ("POST", f"/qr/admin-link/{admin_code}", {"event_id": str(b["event"])}),
        ("GET", f"/qr/sets/{b['qr_set']}/pdf", None),
        # CSV exports, drafts, check-in poster
        ("GET", f"/leaderboard/nights/{b['event']}/export.csv", None),
        ("GET", f"/leaderboard/nights/{b['draft']}/export.csv", None),
        ("GET", f"/leaderboard/nights/{b['draft']}", None),
        ("GET", f"/leaderboard/nights/{b['draft']}/share-square.png", None),
        ("GET", f"/leagues/{b['slug']}/export/table.csv", None),
        ("GET", f"/leagues/{b['slug']}/export/players.csv", None),
        ("GET", f"/checkin/poster?{venue_q}", None),
        # Check-in into league A while naming a team of league B
        ("POST", f"/checkin/{a['slug']}", {"csrf_token": TOKEN, "venue": a["venue"], "sig": sig,
                                           "team_id": str(b["team1"])}),
        # Teams of league B (not a member)
        ("POST", f"/teams/{b['team1']}/update", {"team_name": "Hijacked"}),
        # Outbound webhooks of pub B (#231)
        ("GET", f"/quizmaster/pubs/{b['pub']}/webhooks", None),
        ("POST", f"/quizmaster/pubs/{b['pub']}/webhooks", {"csrf_token": TOKEN,
                                                         "url": "https://hooks.example.com/hijack"}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/webhooks/{b['webhook']}/rotate", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/webhooks/{b['webhook']}/toggle", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/webhooks/{b['webhook']}/test", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/pubs/{b['pub']}/webhooks/{b['webhook']}/delete", {"csrf_token": TOKEN}),
        # Pub B's webhook addressed through pub A (the id must not be enough)
        ("POST", f"/quizmaster/pubs/{a['pub']}/webhooks/{b['webhook']}/delete", {"csrf_token": TOKEN}),
        # API keys of league B (#177)
        ("POST", "/quizmaster/api-keys", {"csrf_token": TOKEN, "league_id": str(lb), "name": "Hijack",
                                          "scopes": ["read", "nights:write"], "expires": "0"}),
        ("POST", f"/quizmaster/api-keys/{b['api_key']}/revoke", {"csrf_token": TOKEN}),
        # Certificates of league B (#230)
        ("GET", f"/quizmaster/certificates?league_id={lb}", None),
        ("GET", f"/quizmaster/certificates/{b['season']}/season.pdf", None),
        # Setup wizard of pub B (#220)
        ("GET", f"/quizmaster/setup/{b['pub']}", None),
        ("POST", "/quizmaster/setup/pub", {"csrf_token": TOKEN, "name": "Hijack Pub", "city": "Köln"}),
        ("POST", f"/quizmaster/setup/{b['pub']}/publican", {"csrf_token": TOKEN, "identifier": "outsider"}),
        ("POST", f"/quizmaster/setup/{b['pub']}/league", {"csrf_token": TOKEN, "name": "Hijack League"}),
        ("POST", f"/quizmaster/setup/{b['pub']}/season", {"csrf_token": TOKEN, "name": "Hijack Season",
                                                        "start_date": "2028-01-01", "end_date": "2028-12-31"}),
        ("POST", f"/quizmaster/setup/{b['pub']}/trial", {"csrf_token": TOKEN}),
        ("POST", f"/quizmaster/setup/{b['pub']}/trial/{b['draft']}/delete", {"csrf_token": TOKEN}),
        # Admin area
        ("GET", "/admin/", None),
        ("GET", "/admin/models", None),
        ("GET", "/admin/team", None),
        ("GET", f"/admin/team/{b['team1']}", None),
        ("POST", f"/admin/team/{b['team1']}", {"name": "Hijacked"}),
        ("POST", "/admin/team/new", {"name": "Hijacked", "league_id": str(lb)}),
        ("POST", f"/admin/team/{b['team1']}/delete", {"csrf_token": TOKEN}),
        ("POST", f"/admin/league_quizmaster/{b['grant']}/delete", {"csrf_token": TOKEN}),
        ("GET", "/admin/leagues", None),
        ("GET", f"/admin/leagues/{lb}", None),
        ("POST", "/admin/leagues/new", {"csrf_token": TOKEN, "name": "Hijack League", "slug": "hijack"}),
        ("POST", f"/admin/leagues/{lb}", {"csrf_token": TOKEN, "name": "Hijacked", "slug": "liga-b"}),
        ("POST", f"/admin/leagues/{lb}/archive", {"csrf_token": TOKEN}),
        ("POST", f"/admin/leagues/{lb}/delete", {"csrf_token": TOKEN}),
        ("POST", f"/admin/leagues/{lb}/seasons", {"csrf_token": TOKEN, "name": "X", "start_date": "2028-01-01",
                                                  "end_date": "2028-12-31"}),
        ("GET", "/admin/pubs", None),
        ("GET", f"/admin/pubs/{b['pub']}", None),
        ("POST", "/admin/pubs/new", {"csrf_token": TOKEN, "name": "Hijack Pub", "slug": "hijack"}),
        ("POST", f"/admin/pubs/{b['pub']}", {"csrf_token": TOKEN, "name": "Hijacked", "slug": "pub-b"}),
        ("POST", f"/admin/pubs/{b['pub']}/publicans", {"csrf_token": TOKEN, "identifier": "outsider"}),
        ("POST", f"/admin/pubs/{b['pub']}/leagues", {"csrf_token": TOKEN, "league_id": str(a["league"])}),
        ("POST", f"/admin/pubs/{b['pub']}/leagues/{lb}/unlink", {"csrf_token": TOKEN}),
        ("POST", f"/admin/pubs/{b['pub']}/house-league", {"csrf_token": TOKEN}),
        ("GET", "/admin/pub-groups", None),
        ("POST", "/admin/pub-groups/new", {"csrf_token": TOKEN, "name": "Hijack Group", "slug": "hijack"}),
        # Result webhook without a signature
        ("POST", "/api/v1/results", None),
    ]


A_ROLES = ["qm_a", "qm_a_wide", "qm_a_plain", "venue_pub_a", "pub_pub_a", "captain_a", "member_a", "outsider"]
DENIED_STATUS = {401, 403, 404}


def _send(client, method, path, form):
    if method == "GET":
        return client.get(path)
    if form is None:
        return client.post(path, content=b"{}", headers={"Content-Type": "application/json"})
    return client.post(path, data=form)


def side_markers(b: dict) -> list:
    """URL fragments that point at one league's data (``world["a"]`` or ``world["b"]``):
    a redirect there is not a refusal."""
    events = [b[k] for k in ("event", "draft", "planned", "free")]
    teams = [b[k] for k in ("team1", "team2", "team3")]
    markers = [f"/{b['slug']}", f"/{b['pub_slug']}", f"league_id={b['league']}", f"pub_id={b['pub']}",
               f"/leagues/{b['league']}", f"/pubs/{b['pub']}", f"/sets/{b['qr_set']}",
               f"qr_set_id={b['qr_set']}", f"/bookings/{b['booking']}", f"/news/{b['news']}",
               f"/winner-cards/{b['card']}"]
    markers += [f"/quizmasters/{b['grant']}"] if "grant" in b else []
    markers += [f"/invitations/{b[k]}" for k in ("invite", "invite_pub") if k in b]
    for event in events:
        markers += [f"/events/{event}", f"/nights/{event}", f"/schedule/{event}", f"event_id={event}"]
    for team in teams:
        markers += [f"/teams/{team}", f"/team/{team}", f"team_id={team}"]
    return markers


def _points_at(location: str, markers: list) -> bool:
    """True if ``location`` names one of the markers (a whole id, not just its first digits)."""
    for marker in markers:
        start = location.find(marker)
        while start != -1:
            end = start + len(marker)
            if end == len(location) or not location[end].isalnum() and location[end] != "-":
                return True
            start = location.find(marker, start + 1)
    return False


def _refused(response, anonymous: bool, markers: list = ()) -> bool:
    if response.status_code in DENIED_STATUS:
        return True
    if response.status_code in (302, 303, 307):
        location = response.headers.get("location", "")
        if anonymous:
            return "/auth/login" in location
        # A redirect to league B's own pages means the request went through.
        return not _points_at(location, list(markers))
    # Form pages that re-render with an error (no change; the snapshot proves it).
    return response.status_code == 400


@pytest.mark.parametrize("role", A_ROLES + ["anonymous"])
def test_a_scoped_roles_cannot_touch_league_b(client, factory, world, role):
    anonymous = role == "anonymous"
    login(client, None if anonymous else world["users"][role])
    markers = side_markers(world["b"])
    problems = []
    for method, path, form in b_requests(world):
        before = snapshot(factory)
        response = _send(client, method, path, form)
        changed = diff(before, snapshot(factory))
        if changed:
            problems.append(f"{method} {path}: changed data {changed}")
        if not _refused(response, anonymous, markers):
            location = response.headers.get("location", "")
            problems.append(f"{method} {path}: not refused ({response.status_code} {location})".rstrip())
        if SECRET in response.text:
            problems.append(f"{method} {path}: shows league B data ({response.status_code})")
    assert not problems, "\n".join(problems)


# Pages that fall back to the user's own scope instead of refusing: they must
# not leak anything of league B even when asked for it.
OWN_SCOPE_PAGES = [
    "/quizmaster/",
    "/quizmaster/results/new?league_id={lb}&venue=Pub%20Beta",
    "/quizmaster/schedule?league_id={lb}",
    "/quizmaster/pubs",
    "/quizmaster/api-keys?league_id={lb}",
]


@pytest.mark.parametrize("role", ["qm_a", "qm_a_wide", "venue_pub_a", "pub_pub_a"])
def test_own_scope_pages_never_show_league_b(client, world, role):
    login(client, world["users"][role])
    for template in OWN_SCOPE_PAGES:
        path = template.format(lb=world["b"]["league"])
        response = client.get(path)
        assert response.status_code in (200, 303), (path, response.status_code)
        assert SECRET not in response.text, path
        # (The results form may echo the venue typed into the URL for a league-wide
        # quizmaster of league A: any venue name is theirs to use in league A.)
        if "/results/new" not in path:
            assert "Pub Beta" not in response.text, path


def test_league_b_quizmaster_is_refused_in_league_a(client, factory, world):
    """The matrix is symmetric: B's own quizmaster gets nothing in A either."""
    login(client, world["users"]["qm_b"])
    a = world["a"]
    before = snapshot(factory)
    for method, path, form in [
        ("POST", "/quizmaster/results/new", results_form(a)),
        ("POST", f"/quizmaster/events/{a['event']}/edit", results_form(a)),
        ("POST", "/quizmaster/teams/merge", {"csrf_token": TOKEN, "source_id": str(a["team3"]),
                                             "target_id": str(a["team1"])}),
        ("POST", f"/quizmaster/schedule/{a['free']}/cancel", {"csrf_token": TOKEN}),
        ("GET", f"/leagues/{a['slug']}/export/table.csv", None),
    ]:
        assert _refused(_send(client, method, path, form), False, side_markers(a)), path
    assert diff(before, snapshot(factory)) == {}


# --------------------------------------------------------------------------- #
# IDOR through form fields: A's rights, B's ids in the form
# --------------------------------------------------------------------------- #

def test_editing_own_night_cannot_move_it_into_league_b(client, factory, world):
    login(client, world["users"]["qm_a"])
    a, b = world["a"], world["b"]
    before = snapshot(factory)
    response = client.post(f"/quizmaster/events/{a['event']}/edit",
                           data=results_form(a, league_id=str(b["league"]), venue=b["venue"]))
    assert response.status_code == 403
    assert diff(before, snapshot(factory)) == {}


def test_editing_own_night_cannot_move_it_to_a_foreign_venue(client, factory, world):
    login(client, world["users"]["qm_a"])
    a = world["a"]
    before = snapshot(factory)
    response = client.post(f"/quizmaster/events/{a['event']}/edit", data=results_form(a, venue="Pub Beta"))
    assert response.status_code == 403
    assert diff(before, snapshot(factory)) == {}


@pytest.mark.parametrize("pair", ["b_into_a", "a_into_b"])
def test_merge_cannot_mix_leagues(client, factory, world, pair):
    login(client, world["users"]["qm_a"])
    a, b = world["a"], world["b"]
    source, target = (b["team3"], a["team1"]) if pair == "b_into_a" else (a["team3"], b["team1"])
    before = snapshot(factory)
    response = client.post("/quizmaster/teams/merge",
                           data={"csrf_token": TOKEN, "source_id": str(source), "target_id": str(target)})
    assert response.status_code in (303, 400)
    assert diff(before, snapshot(factory)) == {}


def test_venue_grant_of_league_b_cannot_be_changed_through_league_a(client, factory, world):
    login(client, world["users"]["venue_pub_a"])
    a, b = world["a"], world["b"]
    before = snapshot(factory)
    for action in ("remove", "update"):
        response = client.post(f"/quizmaster/venue/quizmasters/{b['grant']}",
                               data={"csrf_token": TOKEN, "league_id": str(a["league"]), "venue": a["venue"],
                                     "action": action, "can_edit_all_nights": "1"})
        assert response.status_code == 303
        assert response.headers["location"] == "/quizmaster/"
    assert diff(before, snapshot(factory)) == {}


def test_winner_card_of_league_b_cannot_be_reset_through_own_night(client, factory, world):
    login(client, world["users"]["qm_a"])
    a, b = world["a"], world["b"]
    before = snapshot(factory)
    response = client.post(f"/quizmaster/events/{a['event']}/winner-cards/{b['card']}/reset",
                           data={"csrf_token": TOKEN})
    assert response.status_code == 404
    assert diff(before, snapshot(factory)) == {}


def test_publican_cannot_invite_for_league_b_or_league_wide(client, factory, world):
    login(client, world["users"]["venue_pub_a"])
    a, b = world["a"], world["b"]
    before = snapshot(factory)
    for form in (
        {"role": "quizmaster", "league_id": str(b["league"]), "venue": a["venue"]},  # A's venue name, B's league
        {"role": "quizmaster", "league_id": str(a["league"])},                        # league-wide: admins only
        {"role": "venue_publican", "league_id": str(a["league"]), "venue": a["venue"]},
        {"role": "pub_publican", "pub_id": str(a["pub"])},
        {"role": "quizmaster", "league_id": str(a["league"]), "venue": a["venue"], "pub_id": str(b["pub"])},
    ):
        response = client.post("/invitations", data={"csrf_token": TOKEN, "email": "x@example.com",
                                                     "return_to": "/quizmaster/", **form})
        assert response.status_code == 303
    assert diff(before, snapshot(factory)) == {}


def test_results_with_league_b_team_names_stay_in_league_a(client, factory, world):
    """Team names are resolved inside the posted (allowed) league: B's team is never booked."""
    login(client, world["users"]["qm_a"])
    a = world["a"]
    form = results_form(a, team_name=[f"{SECRET} Team One", "Alpha Visible Team One"], points=["10", "5"])
    response = client.post("/quizmaster/results/new", data=form)
    assert response.status_code == 303
    db = factory()
    try:
        event = db.query(Event).filter(Event.name == "Hijack").one()
        assert event.league_id == a["league"]
        assert {result.team.league_id for result in event.results} == {a["league"]}
        assert db.get(Team, world["b"]["team1"]).league_id == world["b"]["league"]
    finally:
        db.close()


@pytest.mark.parametrize("role", ["captain_a", "member_a", "qm_a_plain"])
def test_roles_without_rights_cannot_manage_league_a(client, factory, world, role):
    """Inside their own league: players and a quizmaster without extra rights
    neither correct other people's nights nor merge teams nor touch the pub."""
    login(client, world["users"][role])
    a = world["a"]
    before = snapshot(factory)
    for method, path, form in [
        ("POST", f"/quizmaster/events/{a['event']}/edit", results_form(a)),  # entered by someone else
        ("POST", "/quizmaster/teams/merge", {"csrf_token": TOKEN, "source_id": str(a["team3"]),
                                             "target_id": str(a["team1"])}),
        ("POST", "/quizmaster/venue/quizmasters", {"csrf_token": TOKEN, "league_id": str(a["league"]),
                                                   "venue": a["venue"], "account": "outsider"}),
        ("POST", f"/quizmaster/pubs/{a['pub']}/edit", {"csrf_token": TOKEN, "tagline": "Hijacked"}),
        ("POST", f"/quizmaster/pubs/{a['pub']}/bookings/{a['booking']}/cancel", {"csrf_token": TOKEN}),
        ("POST", "/invitations", {"csrf_token": TOKEN, "role": "quizmaster", "email": "x@example.com",
                                  "league_id": str(a["league"]), "venue": a["venue"], "return_to": "/quizmaster/"}),
    ]:
        # These roles may see A's pages, so a no-op redirect back to them is fine;
        # the snapshot below proves nothing changed.
        assert _refused(_send(client, method, path, form), False), path
    assert diff(before, snapshot(factory)) == {}


def test_table_of_pub_b_cannot_be_booked_through_pub_a(client, factory, world):
    login(client, world["users"]["outsider"])
    a, b = world["a"], world["b"]
    db = factory()
    try:
        table_b = db.query(PubTable).filter(PubTable.pub_id == b["pub"]).first().id
    finally:
        db.close()
    before = snapshot(factory)
    form = {"csrf_token": TOKEN, "privacy": "1", "team_name": "Hijack", "email": "h@example.com", "persons": "2"}
    response = client.post(f"/pubs/{a['pub_slug']}/book/{a['free']}", data={**form, "table_id": str(table_b)})
    assert response.status_code == 400
    response = client.post(f"/pubs/{a['pub_slug']}/book/{b['free']}", data={**form, "table_id": str(table_b)})
    assert response.status_code == 404
    assert diff(before, snapshot(factory)) == {}


# --------------------------------------------------------------------------- #
# Positive controls: the same requests work in the user's own league
# --------------------------------------------------------------------------- #

def _changed(client, factory, method, path, form):
    before = snapshot(factory)
    response = _send(client, method, path, form)
    return response, diff(before, snapshot(factory))


@pytest.mark.parametrize("role", ["qm_a", "qm_a_wide", "venue_pub_a", "pub_pub_a"])
def test_a_roles_can_work_in_league_a(client, factory, world, role):
    login(client, world["users"][role])
    a = world["a"]
    response, changed = _changed(client, factory, "POST", f"/quizmaster/events/{a['event']}/edit", results_form(a))
    assert response.status_code == 303 and "event_results" in changed
    response, changed = _changed(client, factory, "POST", f"/quizmaster/schedule/{a['free']}/move",
                                 {"csrf_token": TOKEN, "time": "20:00",
                                  "date": (FUTURE.date() + timedelta(days=1)).isoformat()})
    assert response.status_code == 303 and "events" in changed
    response = client.get(f"/leaderboard/nights/{a['event']}/export.csv")
    assert response.status_code == 200
    assert client.get(f"/leagues/{a['slug']}/export/table.csv").status_code == 200
    response, changed = _changed(client, factory, "POST", "/quizmaster/teams/merge",
                                 {"csrf_token": TOKEN, "source_id": str(a["team3"]), "target_id": str(a["team1"])})
    assert response.status_code == 303 and "teams" in changed


@pytest.mark.parametrize("role", ["venue_pub_a", "pub_pub_a"])
def test_a_publicans_manage_pub_a(client, factory, world, role):
    login(client, world["users"][role])
    a = world["a"]
    response, changed = _changed(client, factory, "POST", f"/quizmaster/pubs/{a['pub']}/news",
                                 {"csrf_token": TOKEN, "news_title": "Neu", "news_starts_on": "2026-12-01"})
    assert response.status_code == 303 and "pub_news" in changed
    response, changed = _changed(client, factory, "POST", f"/quizmaster/pubs/{a['pub']}/bookings/{a['booking']}/cancel",
                                 {"csrf_token": TOKEN})
    assert response.status_code == 303 and "table_bookings" in changed
    if role == "pub_pub_a":  # webhooks belong to the pub's own publicans
        response, changed = _changed(client, factory, "POST", f"/quizmaster/pubs/{a['pub']}/webhooks/{a['webhook']}/toggle",
                                     {"csrf_token": TOKEN})
        assert response.status_code == 303 and "pub_webhooks" in changed
        assert client.get(f"/quizmaster/setup/{a['pub']}").status_code == 200


def test_venue_publican_manages_own_venue(client, factory, world):
    login(client, world["users"]["venue_pub_a"])
    a = world["a"]
    response, changed = _changed(client, factory, "POST", "/quizmaster/venue/quizmasters",
                                 {"csrf_token": TOKEN, "league_id": str(a["league"]), "venue": a["venue"],
                                  "account": "outsider"})
    assert response.status_code == 303 and "league_quizmasters" in changed
    response, changed = _changed(client, factory, "POST", "/invitations",
                                 {"csrf_token": TOKEN, "role": "quizmaster", "email": "kim@example.com",
                                  "league_id": str(a["league"]), "venue": a["venue"], "return_to": "/quizmaster/"})
    assert response.status_code == 303 and "invitations" in changed


def test_admin_reaches_league_b(client, factory, world):
    login(client, world["users"]["admin"])
    b = world["b"]
    response, changed = _changed(client, factory, "POST", f"/quizmaster/events/{b['event']}/edit", results_form(b))
    assert response.status_code == 303 and "event_results" in changed
    assert client.get(f"/admin/leagues/{b['league']}").status_code == 200
    assert client.get(f"/qr/sets/{b['qr_set']}").status_code == 200
    assert client.get(f"/leagues/{b['slug']}/export/players.csv").status_code == 200
    # The routes added to the matrix later exist and open for the admin (so the
    # refusals above are refusals, not typos in a path).
    for path in (f"/quizmaster/pubs/{b['pub']}/webhooks", f"/quizmaster/certificates?league_id={b['league']}",
                 f"/quizmaster/setup/{b['pub']}", f"/quizmaster/api-keys?league_id={b['league']}"):
        assert client.get(path).status_code == 200, path
    response, changed = _changed(client, factory, "POST", f"/quizmaster/pubs/{b['pub']}/webhooks/{b['webhook']}/toggle",
                                 {"csrf_token": TOKEN})
    assert response.status_code == 303 and "pub_webhooks" in changed
    response, changed = _changed(client, factory, "POST", f"/quizmaster/api-keys/{b['api_key']}/revoke",
                                 {"csrf_token": TOKEN})
    assert response.status_code == 303 and "api_keys" in changed
    pdf = client.get(f"/quizmaster/certificates/{b['season']}/season.pdf")
    assert pdf.status_code in (200, 404) and pdf.text != "Not allowed"


# --------------------------------------------------------------------------- #
# Deactivated accounts
# --------------------------------------------------------------------------- #

def _deactivate(factory, user_id):
    db = factory()
    try:
        db.get(User, user_id).is_active = False
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("role", ["qm_a", "venue_pub_a", "pub_pub_a"])
def test_deactivated_account_loses_its_rights_in_open_sessions(client, factory, world, role):
    """An admin deactivates an account (or it was deleted on another device): the
    session that is still open must not keep the roles."""
    login(client, world["users"][role])
    a = world["a"]
    assert client.get(f"/quizmaster/events/{a['event']}/edit").status_code == 200
    _deactivate(factory, world["users"][role])
    before = snapshot(factory)
    response = client.post(f"/quizmaster/events/{a['event']}/edit", data=results_form(a))
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/login")
    assert client.get(f"/leagues/{a['slug']}/export/players.csv").status_code == 403
    assert diff(before, snapshot(factory)) == {}


def test_deactivated_admin_loses_admin_scope(client, factory, world):
    login(client, world["users"]["admin"])
    assert client.get("/admin/leagues").status_code == 200
    _deactivate(factory, world["users"]["admin"])
    assert client.get("/admin/leagues").status_code == 401
    assert client.get(f"/qr/sets/{world['b']['qr_set']}").status_code == 401
    before = snapshot(factory)
    response = client.post(f"/admin/leagues/{world['b']['league']}/archive", data={"csrf_token": TOKEN})
    assert response.status_code == 401
    assert diff(before, snapshot(factory)) == {}


def _delete_user(factory, user_id):
    db = factory()
    try:
        db.delete(db.get(User, user_id))
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("role", ["qm_a", "pub_pub_a"])
def test_deleted_account_loses_its_rights_in_open_sessions(client, factory, world, role):
    """The user row is gone, but the session cookie still names its id (and the role
    rows may still exist): the session is cleared and nothing goes through."""
    login(client, world["users"][role])
    a = world["a"]
    assert client.get(f"/quizmaster/events/{a['event']}/edit").status_code == 200
    _delete_user(factory, world["users"][role])
    before = snapshot(factory)
    response = client.post(f"/quizmaster/events/{a['event']}/edit", data=results_form(a))
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/login")
    assert client.get(f"/leagues/{a['slug']}/export/players.csv").status_code == 403
    assert diff(before, snapshot(factory)) == {}


def test_deleted_user_session_is_cleared():
    import asyncio

    from app.auth import middleware

    class FakeQuery:
        def filter(self, *args):
            return self

        def first(self):
            return None

    class FakeDB:
        def query(self, model):
            return FakeQuery()

        def close(self):
            pass

    class FakeRequest:
        session = {"user_id": 999, "oauth_provider": "x", "csrf_token": "t"}

    request = FakeRequest()
    original = middleware.SessionLocal
    middleware.SessionLocal = FakeDB
    try:
        assert asyncio.run(SessionAuthBackend().authenticate(request)) is None
    finally:
        middleware.SessionLocal = original
    assert request.session == {}


class _Redirect:
    def __init__(self, location):
        self.status_code = 303
        self.headers = {"location": location}


def test_redirect_into_league_b_does_not_count_as_refusal(world):
    b, a = world["b"], world["a"]
    markers = side_markers(b)
    for location in (f"/quizmaster/events/{b['event']}/edit", f"/leagues/{b['slug']}", f"/pubs/{b['pub_slug']}",
                     f"/quizmaster/pubs/{b['pub']}/edit?msg=saved", f"/quizmaster/teams?league_id={b['league']}"):
        assert not _refused(_Redirect(location), False, markers), location
    for location in ("/quizmaster/", f"/quizmaster/pubs/{a['pub']}/bookings", f"/leagues/{a['slug']}",
                     f"/quizmaster/events/{b['event']}0/edit", "/auth/login?next=/x"):
        assert _refused(_Redirect(location), False, markers), location


# --------------------------------------------------------------------------- #
# Admin actions that change data are POST + CSRF only (no GET links)
# --------------------------------------------------------------------------- #

def test_admin_delete_and_qr_generate_refuse_get_and_forged_posts(client, factory, world):
    login(client, world["users"]["admin"])
    b = world["b"]
    before = snapshot(factory)
    for path in (f"/admin/team/{b['team1']}/delete", f"/admin/league_quizmaster/{b['grant']}/delete",
                 f"/qr/generate/50?league_id={b['league']}"):
        assert client.get(path).status_code == 405, path
        assert client.post(path, data={}).status_code == 403, path
        assert client.post(path, data={"csrf_token": "forged"}).status_code == 403, path
    assert diff(before, snapshot(factory)) == {}


def test_admin_delete_and_qr_generate_work_with_token(client, factory, world):
    login(client, world["users"]["admin"])
    b = world["b"]
    response, changed = _changed(client, factory, "POST", f"/admin/league_quizmaster/{b['grant']}/delete",
                                 {"csrf_token": TOKEN})
    assert response.status_code == 303 and "league_quizmasters" in changed
    response, changed = _changed(client, factory, "POST", f"/qr/generate/50?league_id={b['league']}",
                                 {"csrf_token": TOKEN})
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    assert "qr_codes" in changed


def test_admin_pages_render_post_forms_with_token(client, world):
    login(client, world["users"]["admin"])
    page = client.get("/admin/team").text
    assert f'action="/admin/team/{world["a"]["team1"]}/delete"' in page
    assert 'method="post"' in page and f'value="{TOKEN}"' in page
    assert f'href="/admin/team/{world["a"]["team1"]}/delete"' not in page
    index = client.get("/admin/models").text
    assert 'action="/qr/generate/10"' in index and 'href="/qr/generate/' not in index
    dashboard = client.get("/qr/").text
    assert f'value="{TOKEN}"' in dashboard and 'src="/qr/generate/' not in dashboard
