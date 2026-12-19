#!/usr/bin/env python3
"""White label (app/tenant.py): every pub is a tenant, players stay in their pub's bubble."""
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app import db as app_db
from app import tenant
from app.league_context import get_active_leagues
from app.models import Event, League, Pub, Team, TeamMembership, User, VenueBrand
from app.quiz_results import ResultRow, replace_results
from app.security_headers import SecurityHeadersMiddleware
from app.share_image import normalize_logo
from app.templates_config import templates
from app.tools import seed_demo_pubs
from app.views import auth, leaderboard, leagues, pages, pub_pages
from app.views.teams import routes as team_routes

APP_DIR = Path(__file__).resolve().parents[3] / "app"
LOGO = (APP_DIR / "static" / "images" / "demo" / "crooked-anchor.png").read_bytes()


# --------------------------------------------------------------------------- #
# Colours
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("primary,accent,paper", [
    ("#123c30", "#f5c067", "#faf6e9"),      # KDQ default
    ("#ffff00", "#ffff00", "#000000"),      # everything wrong: light header, dark background
    ("#ffffff", "#000000", "#ffffff"),
    ("#2a0f4f", "#39e5b6", "#f4f1fb"),
    ("#5a1e1b", "#d9b44a", "#fbf5e8"),
])
def test_palette_is_always_readable(primary, accent, paper):
    p = tenant.build_palette(primary, accent, paper)
    assert tenant.contrast(p.forest, p.paper) >= 4.5   # header text (paper) on header
    assert tenant.contrast(p.ink, p.paper) >= 7        # body text
    assert tenant.contrast(p.ink, p.card) >= 7
    assert tenant.contrast(p.muted, p.card) >= 4.5     # secondary text
    assert tenant.contrast(p.deep, p.gold) >= 4.5      # button text
    assert tenant.contrast(p.field, p.card) >= 3       # form borders
    assert tenant.luminance(p.paper) >= 0.75           # light theme


def test_hex_parsing():
    assert tenant.normalize_hex("#ABC") == "#aabbcc"
    assert tenant.normalize_hex("13294b") == "#13294b"
    assert tenant.normalize_hex("red") is None
    assert tenant.normalize_hex("#12345g") is None
    assert tenant.normalize_hex(None) is None


def test_theme_css_has_only_safe_characters():
    theme = tenant.PubTheme(id=1, slug="x", name="X", app_name="X", font_set="tavern")
    css = theme.css
    assert css.startswith(":root{") and "--kdq-forest-rgb:" in css and '"Playfair Display"' in css
    assert "<" not in css and "}" not in css[:-1]


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #

@pytest.fixture()
def directory(session_factory, monkeypatch):
    themes = tenant.ThemeDirectory(session_factory)
    monkeypatch.setattr(tenant, "directory", themes)
    return themes


@pytest.fixture()
def wl_client(session_factory, directory, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()

    @app.middleware("http")
    async def resolve_tenant(request: Request, call_next):
        tenant.resolve(request)
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.add_middleware(SecurityHeadersMiddleware)
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(pages.router)
    app.include_router(pub_pages.router, prefix="/pubs")
    app.include_router(leaderboard.router, prefix="/leaderboard")
    app.include_router(leagues.router, prefix="/leagues")
    app.include_router(team_routes.router, prefix="/teams")
    for dependency in (app_db.get_db, pub_pages.get_db, leaderboard.get_db, leagues.get_db, team_routes.get_db):
        app.dependency_overrides[dependency] = override_get_db

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    with TestClient(app) as client:
        yield client


def make_pub(db, slug, name, **look):
    pub = Pub(name=name, slug=slug, city="Hamburg", is_active=True, **look)
    db.add(pub)
    db.flush()
    league = League(name=f"{name} League", slug=slug, is_active=True, pub_id=pub.id)
    db.add(league)
    db.flush()
    event = Event(name="Pub Quiz", league_id=league.id, location=name, source="manual",
                  event_date=datetime.now() - timedelta(days=3), status="published")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow(f"{name} Team A", 40), ResultRow(f"{name} Team B", 30)])
    db.commit()
    return pub, league, event


@pytest.fixture()
def two_pubs(db_session):
    rover, rover_league, rover_night = make_pub(db_session, "irish-rover", "Irish Rover", app_name="Rover Quiz",
                                                theme_primary="#0b3d2e", theme_accent="#e8b04a", theme_font="harbour")
    db_session.add(VenueBrand(league_id=rover_league.id, venue="Irish Rover", logo_png=normalize_logo(LOGO)))
    other, other_league, other_night = make_pub(db_session, "other-pub", "Other Pub", theme_primary="#5a1e1b")
    db_session.commit()
    return {"rover": rover, "rover_league": rover_league, "rover_night": rover_night,
            "other": other, "other_league": other_league, "other_night": other_night}


def test_showcase_wears_the_pubs_look_and_becomes_the_bubble(wl_client, two_pubs):
    page = wl_client.get("/pubs/irish-rover")
    assert page.status_code == 200
    assert 'data-tenant="irish-rover"' in page.text
    assert "Rover Quiz" in page.text and '"Oswald"' in page.text
    assert 'href="/pubs/irish-rover/manifest.webmanifest"' in page.text
    assert '/pubs/irish-rover/icon-180.png' in page.text
    # From now on the home page is the pub
    home = wl_client.get("/", follow_redirects=False)
    assert home.status_code == 302 and home.headers["location"] == "/pubs/irish-rover"


def test_leaving_the_bubble(wl_client, two_pubs):
    wl_client.get("/pubs/irish-rover")
    plain = wl_client.get("/?all=1")
    assert plain.status_code == 200 and "data-tenant" not in plain.text
    assert wl_client.get("/", follow_redirects=False).status_code == 200


def test_bubble_navigation_stays_inside_the_pub(wl_client, two_pubs):
    page = wl_client.get("/leagues/irish-rover")
    assert page.status_code == 200
    assert 'href="/pubs/irish-rover"' in page.text          # Home
    assert 'href="/leagues/irish-rover"' in page.text       # League table
    assert 'href="/leaderboard"' not in page.text           # no platform-wide leaderboard link
    assert "Liga und Ergebnisse mit" in page.text and 'href="/?all=1"' in page.text


def test_leaderboard_and_teams_only_show_the_bubbles_leagues(wl_client, two_pubs):
    wl_client.get("/pubs/irish-rover")
    board = wl_client.get(f"/leaderboard/?league_id={two_pubs['other_league'].id}&view=teams")
    assert board.status_code == 200
    assert "Irish Rover Team A" in board.text and "Other Pub Team A" not in board.text
    teams = wl_client.get(f"/teams/?league_id={two_pubs['other_league'].id}")
    assert "Irish Rover League" in teams.text and "Other Pub League" not in teams.text
    # Outside a bubble every league can be picked as before
    wl_client.get("/?all=1")
    board = wl_client.get(f"/leaderboard/?league_id={two_pubs['other_league'].id}&view=teams")
    assert "Other Pub Team A" in board.text


def test_a_night_page_switches_to_its_pub(wl_client, two_pubs):
    wl_client.get("/pubs/irish-rover")
    night = wl_client.get(f"/leaderboard/nights/{two_pubs['other_night'].id}")
    assert 'data-tenant="other-pub"' in night.text
    assert wl_client.get("/", follow_redirects=False).headers["location"] == "/pubs/other-pub"


def test_pub_parameter_enters_the_bubble(wl_client, two_pubs):
    page = wl_client.get("/about?pub=irish-rover")
    assert 'data-tenant="irish-rover"' in page.text
    assert wl_client.get("/about?pub=unknown").status_code == 200


def test_logged_in_player_gets_a_home_pub(wl_client, two_pubs, db_session):
    user = User(username="matin", email="matin@example.com", is_active=True)
    db_session.add(user)
    db_session.commit()
    wl_client.get(f"/_test/login/{user.id}")
    wl_client.get("/pubs/irish-rover")
    wl_client.get("/pubs/other-pub")  # only the first pub becomes the home pub
    db_session.expire_all()
    assert db_session.get(User, user.id).home_pub_id == two_pubs["rover"].id


def test_home_pub_choices_only_offer_the_players_pubs(db_session, two_pubs):
    user = User(username="ralf", email="ralf@example.com", is_active=True)
    db_session.add(user)
    db_session.flush()
    team = db_session.query(Team).filter(Team.name == "Irish Rover Team A").one()
    db_session.add(TeamMembership(user_id=user.id, team_id=team.id))
    db_session.commit()
    assert [pub.slug for pub in auth.home_pub_choices(db_session, user)] == ["irish-rover"]


def test_manifest_and_icons(wl_client, two_pubs):
    manifest = wl_client.get("/pubs/irish-rover/manifest.webmanifest").json()
    assert manifest["name"] == "Rover Quiz"
    assert manifest["start_url"].startswith("/pubs/irish-rover?source=pwa")
    assert manifest["icons"][0]["src"] == "/pubs/irish-rover/icon-192.png"
    icon = wl_client.get("/pubs/irish-rover/icon-192.png")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png"
    assert wl_client.get("/pubs/irish-rover/icon-77.png").status_code == 404
    # Without a logo: the LeagueLedger icon
    fallback = wl_client.get("/pubs/other-pub/icon-192.png", follow_redirects=False)
    assert fallback.status_code == 302
    assert wl_client.get("/pubs/unknown/manifest.webmanifest").status_code == 404


def test_cache_refreshes_after_a_change(db_session, two_pubs, directory):
    assert directory.by_slug("irish-rover").app_name == "Rover Quiz"
    pub = db_session.get(Pub, two_pubs["rover"].id)
    pub.app_name = "Rover Pub Quiz"
    db_session.commit()
    assert directory.by_slug("irish-rover").app_name == "Rover Pub Quiz"


# --------------------------------------------------------------------------- #
# Demo pubs
# --------------------------------------------------------------------------- #

def test_demo_pubs_are_seeded_idempotently_and_hidden_from_lists(db_session, two_pubs):
    today = date(2026, 12, 12)
    seed_demo_pubs.seed(db_session, today=today)
    nights = db_session.query(Event).count()
    seed_demo_pubs.seed(db_session, today=today)
    assert db_session.query(Event).count() == nights
    demo = db_session.query(Pub).filter(Pub.is_demo == True).all()  # noqa: E712
    assert {pub.slug for pub in demo} == {spec.slug for spec in seed_demo_pubs.DEMO_PUBS}
    assert {pub.theme_font for pub in demo} == {"harbour", "tavern", "arcade"}
    public = {league.slug for league in get_active_leagues(db_session)}
    assert "irish-rover" in public and not public & {spec.slug for spec in seed_demo_pubs.DEMO_PUBS}
    seed_demo_pubs.remove(db_session)
    assert not db_session.query(Pub).filter(Pub.is_demo == True, Pub.is_active == True).count()  # noqa: E712


def test_seed_never_touches_a_real_pub(db_session):
    db_session.add(Pub(name="Somebody", slug=seed_demo_pubs.DEMO_PUBS[0].slug, is_active=True))
    db_session.commit()
    with pytest.raises(SystemExit):
        seed_demo_pubs.seed(db_session)


def test_demo_pub_never_becomes_a_home_pub(wl_client, db_session):
    seed_demo_pubs.seed(db_session)
    user = User(username="visitor", email="visitor@example.com", is_active=True)
    db_session.add(user)
    db_session.commit()
    wl_client.get(f"/_test/login/{user.id}")
    page = wl_client.get("/pubs/demo-pixel-and-pint")
    assert page.status_code == 200 and 'name="robots" content="noindex"' in page.text
    db_session.expire_all()
    assert db_session.get(User, user.id).home_pub_id is None


def test_admin_area_stays_neutral_inside_a_bubble(wl_client, two_pubs):
    """#336: /admin never wears a pub's look; the bubble itself survives the visit."""
    from types import SimpleNamespace

    wl_client.get("/pubs/irish-rover")
    assert 'data-tenant="irish-rover"' in wl_client.get("/teams/").text
    for path in ("/admin", "/admin/", "/admin/user"):
        request = SimpleNamespace(state=SimpleNamespace(), scope={"session": {tenant.SESSION_KEY: "irish-rover"}},
                                  url=SimpleNamespace(path=path), query_params={})
        assert tenant.resolve(request) is None and request.state.tenant is None, path
        assert request.scope["session"] == {tenant.SESSION_KEY: "irish-rover"}
    # A path that only starts like it is not the admin area.
    request = SimpleNamespace(state=SimpleNamespace(), scope={"session": {tenant.SESSION_KEY: "irish-rover"}},
                              url=SimpleNamespace(path="/administration"), query_params={}, path_params={})
    assert tenant.resolve(request) is not None
