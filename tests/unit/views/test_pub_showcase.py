#!/usr/bin/env python3
"""Pub showcase page, social media kit, announcements and the pub's own domain."""
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app import custom_domains
from app.custom_domains import CustomDomainMiddleware, DomainDirectory
from app.models import AdminAudit, Event, League, LeagueQuizmaster, Pub, PubPublican, User
from app.quiz_results import STATUS_PLANNED, ResultRow, replace_results
from app.security_headers import SecurityHeadersMiddleware, build_csp
from app.showcase import (
    ShowcaseError,
    announcement_caption,
    hashtags,
    normalize_domain,
    normalize_facebook,
    normalize_instagram,
    parse_feed_post,
    parse_feed_posts,
    parse_news,
    winners_caption,
)
from app.templates_config import templates
from app.views import leaderboard, leagues, pub_pages, quizmaster, schedule

APP_DIR = Path(__file__).resolve().parents[3] / "app"

# --------------------------------------------------------------------------- #
# Helpers (pure functions)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["@irishroverhamburg", "irishroverhamburg", "instagram.com/irishroverhamburg",
                                   "https://www.instagram.com/irishroverhamburg/?hl=de"])
def test_instagram_profile_is_normalized(value):
    assert normalize_instagram(value) == "https://www.instagram.com/irishroverhamburg/"


@pytest.mark.parametrize("value", ["https://evil.example/irishrover", "https://www.instagram.com/p/ABCDEF/",
                                   "javascript:alert(1)", "@bad handle"])
def test_bad_instagram_profiles_are_refused(value):
    with pytest.raises(ShowcaseError):
        normalize_instagram(value)


def test_facebook_page_is_normalized():
    assert normalize_facebook("https://de-de.facebook.com/IrishRoverHamburg/about") == \
        "https://www.facebook.com/IrishRoverHamburg"
    assert normalize_facebook("facebook.com/profile.php?id=1234") == "https://www.facebook.com/profile.php?id=1234"
    with pytest.raises(ShowcaseError):
        normalize_facebook("https://www.facebook.com.evil.example/x")


def test_feed_posts_become_token_free_embeds():
    insta = parse_feed_post("https://www.instagram.com/irishrover/p/C1a2B3c4D5e/?igsh=xyz")
    assert insta.network == "instagram"
    assert insta.url == "https://www.instagram.com/p/C1a2B3c4D5e/"
    assert insta.embed_url == "https://www.instagram.com/p/C1a2B3c4D5e/embed/captioned/"
    fb = parse_feed_post("https://www.facebook.com/IrishRoverHamburg/posts/pfbid0abc123")
    assert fb.embed_url.startswith("https://www.facebook.com/plugins/post.php?href=https%3A%2F%2Fwww.facebook.com")
    with pytest.raises(ShowcaseError):
        parse_feed_post("https://example.com/p/abc")
    with pytest.raises(ShowcaseError):
        parse_feed_posts("\n".join(f"https://www.instagram.com/p/AAAAA{i}/" for i in range(7)))
    # Duplicates are dropped
    assert len(parse_feed_posts("https://instagram.com/p/AAAAA1/ https://www.instagram.com/p/AAAAA1/")) == 1


@pytest.mark.parametrize("value,expected", [
    ("Quiz.Irish-Rover.de", "quiz.irish-rover.de"),
    ("https://quiz.irish-rover.de/", "quiz.irish-rover.de"),
    ("quiz.bücherstube.de", "quiz.xn--bcherstube-9db.de"),
    ("quiz.straße.de", "quiz.xn--strae-oqa.de"),  # IDNA2008 like browsers, not "strasse"
])
def test_domains_are_normalized(value, expected):
    assert normalize_domain(value) == expected


@pytest.mark.parametrize("value", ["irish-rover.de", "quiz..de", "-quiz.pub.de", "quiz.pub.123", "a b.pub.de",
                                   "www.leagueledger.net", "pubs.leagueledger.net", "app.leagueledger.net"])
def test_bad_domains_are_refused(value):
    with pytest.raises(ShowcaseError):
        normalize_domain(value)


def test_csp_allows_only_meta_frames():
    csp = build_csp("n")
    assert "frame-src 'self' https://www.instagram.com https://www.facebook.com" in csp
    assert "frame-ancestors 'none'" in csp


# --------------------------------------------------------------------------- #
# App fixtures
# --------------------------------------------------------------------------- #

@pytest.fixture()
def app_factory(session_factory, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def build(domains=None):
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key="test-secret")
        app.add_middleware(SecurityHeadersMiddleware)
        if domains is not None:
            app.add_middleware(CustomDomainMiddleware, domains=domains, force_enabled=True)
        app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
        app.include_router(pub_pages.router, prefix="/pubs")
        app.include_router(pub_pages.manage_router, prefix="/quizmaster/pubs")
        app.include_router(pub_pages.embed_router)
        app.include_router(schedule.router, prefix="/quizmaster/schedule")
        app.include_router(quizmaster.router, prefix="/quizmaster")
        app.include_router(leaderboard.router, prefix="/leaderboard")
        app.include_router(leagues.router, prefix="/leagues")
        for module in (pub_pages, schedule, quizmaster, leaderboard, leagues):
            app.dependency_overrides[module.get_db] = override_get_db

        @app.get("/_test/login/{user_id}")
        async def _login(request: Request, user_id: int):
            request.session["user_id"] = user_id
            return {"ok": True}

        @app.get("/auth/login")
        async def _auth():
            return {"login": True}

        return app

    return build


@pytest.fixture()
def client(app_factory):
    with TestClient(app_factory()) as test_client:
        yield test_client


@pytest.fixture()
def rover(db_session):
    pub = Pub(name="Irish Rover", slug="irish-rover", city="Hamburg", is_active=True)
    db_session.add(pub)
    db_session.flush()
    league = League(name="Irish Rover League", slug="irish-rover", is_active=True, pub_id=pub.id)
    other_pub = Pub(name="Other Pub", slug="other-pub", is_active=True)
    ralf = User(username="ralf", email="ralf@example.com", is_active=True)
    dirk = User(username="dirk", email="dirk@example.com", is_active=True)
    bob = User(username="bob", email="bob@example.com", is_active=True)
    admin = User(username="admin", email="admin@example.com", is_active=True, is_admin=True)
    db_session.add_all([league, other_pub, ralf, dirk, bob, admin])
    db_session.flush()
    db_session.add(PubPublican(pub_id=pub.id, user_id=ralf.id))
    db_session.add(LeagueQuizmaster(league_id=league.id, user_id=dirk.id, venue="Irish Rover"))
    db_session.commit()
    return {"pub": pub, "league": league, "other_pub": other_pub, "ralf": ralf, "dirk": dirk, "bob": bob,
            "admin": admin}


def add_night(db_session, league, when, rows=None, status="published", qm=None, location="Irish Rover"):
    event = Event(name="Pub Quiz", league_id=league.id, location=location, source="manual", event_date=when,
                  quizmaster_name=qm, status=status)
    db_session.add(event)
    db_session.flush()
    if rows:
        replace_results(db_session, event, league, [ResultRow(name, points) for name, points in rows])
    db_session.commit()
    return event


def login(client, user):
    assert client.get(f"/_test/login/{user.id}").status_code == 200


def csrf(page_text):
    return re.search(r'name="csrf_token" value="([^"]+)"', page_text).group(1)


NEXT_WEEK = datetime.combine(date.today() + timedelta(days=7), datetime.min.time()).replace(hour=19)


# --------------------------------------------------------------------------- #
# Public showcase
# --------------------------------------------------------------------------- #

def test_showcase_shows_next_quiz_winners_and_table(client, db_session, rover):
    pub = rover["pub"]
    pub.address = "Grindelallee 1, 20146 Hamburg"
    pub.instagram_url = "https://www.instagram.com/irishroverhamburg/"
    pub.feed_posts = ["https://www.instagram.com/p/C1a2B3c4D5e/"]
    db_session.commit()
    add_night(db_session, rover["league"], datetime(2026, 11, 20, 19), [("Quizzly Bears", 48), ("Pub Fiction", 45)])
    planned = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, qm="Padraig")
    # A planned night at another venue of the league does not show up.
    add_night(db_session, rover["league"], NEXT_WEEK + timedelta(days=1), status=STATUS_PLANNED,
              location="Elsewhere")

    page = client.get("/pubs/irish-rover")
    assert page.status_code == 200
    text = page.text
    assert "Pub-Quiz im Irish Rover" in text
    assert NEXT_WEEK.strftime("%d.%m.%Y") in text and "19:00 Uhr" in text
    assert "Quizmaster: Padraig" in text
    assert "Grindelallee 1" in text
    assert "Quizzly Bears" in text
    assert "@irishroverhamburg" in text
    assert f"/pubs/irish-rover/next-square.png?event={planned.id}" in text  # og:image
    assert (NEXT_WEEK + timedelta(days=1)).strftime("%d.%m.%Y") not in text
    # Meta content is only a placeholder until the visitor clicks: no iframe in the HTML.
    assert 'data-embed-src="https://www.instagram.com/p/C1a2B3c4D5e/embed/captioned/"' in text
    assert "<iframe" not in text


def test_inactive_or_unknown_pub_is_404(client, db_session, rover):
    rover["pub"].is_active = False
    db_session.commit()
    assert client.get("/pubs/irish-rover").status_code == 404
    assert client.get("/pubs/nope").status_code == 404


def test_announcement_image_for_planned_nights_only(client, db_session, rover):
    planned = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, qm="Padraig")
    past = add_night(db_session, rover["league"], datetime(2026, 11, 20, 19), [("A", 1)])
    response = client.get(f"/pubs/irish-rover/next-square.png?event={planned.id}&lang=en&download=1")
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "attachment" in response.headers["content-disposition"]
    assert client.get("/pubs/irish-rover/next-story.png").status_code == 200
    assert client.get(f"/pubs/irish-rover/next-square.png?event={past.id}").status_code == 404
    assert client.get(f"/pubs/other-pub/next-square.png?event={planned.id}").status_code == 404
    assert client.get("/pubs/irish-rover/next-poster.png").status_code == 404


def test_captions_carry_exact_data():
    pub = Pub(name="Irish Rover", slug="irish-rover", city="Hamburg", address="Grindelallee 1")
    planned = Event(name="Pub Quiz", location="Irish Rover", event_date=datetime(2026, 12, 16, 19, 0),
                    quizmaster_name="Padraig")
    text = announcement_caption(pub, planned, "https://quiz.irish-rover.de/")
    assert "Mittwoch, 16.12.2026, 19:00 Uhr" in text
    assert "Irish Rover, Grindelallee 1" in text and "Quizmaster: Padraig" in text
    assert text.endswith("#pubquiz #quiz #irishrover #hamburg")
    english = announcement_caption(pub, planned, "https://x/", lang="en")
    assert "Wednesday, 16.12.2026, 19:00" in english and "Uhr" not in english

    night = Event(name="Pub Quiz", location="Irish Rover", event_date=datetime(2026, 12, 3, 19), quizmaster_name=None)
    rows = [{"placement": 1, "team": "Quizzly Bears", "quiz_points": 48.0},
            {"placement": 2, "team": "Pub Fiction", "quiz_points": 45.5},
            {"placement": 4, "team": "Fourth", "quiz_points": 30}]
    text = winners_caption(pub, night, rows, "https://x/", planned)
    assert text.startswith("🏆 Glückwunsch, Quizzly Bears!")
    assert "🥈 Pub Fiction (45,5 Punkte)" in text and "Fourth" not in text
    assert "📅 Nächstes Quiz: Mittwoch, 16.12.2026, 19:00 Uhr" in text
    pub.hashtags = "pubquiz, #Hamburg  #pubquiz"
    assert hashtags(pub) == ["#pubquiz", "#Hamburg"]


# --------------------------------------------------------------------------- #
# Editing the showcase
# --------------------------------------------------------------------------- #

def test_publican_edits_showcase_but_not_the_domain(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit")
    assert page.status_code == 200
    response = client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "tagline": "Jeden zweiten Mittwoch", "address": "Grindelallee 1",
        "city": "Hamburg", "instagram_url": "@irishroverhamburg", "facebook_url": "facebook.com/IrishRoverHamburg",
        "show_facebook_page": "1", "feed_posts": "https://www.instagram.com/p/C1a2B3c4D5e/",
        "custom_domain": "quiz.evil.example",
    }, follow_redirects=False)
    assert response.status_code == 303, response.text
    db_session.expire_all()
    pub = db_session.get(Pub, rover["pub"].id)
    assert pub.tagline == "Jeden zweiten Mittwoch"
    assert pub.instagram_url == "https://www.instagram.com/irishroverhamburg/"
    assert pub.facebook_url == "https://www.facebook.com/IrishRoverHamburg"
    assert pub.show_facebook_page is True
    assert pub.feed_posts == ["https://www.instagram.com/p/C1a2B3c4D5e/"]
    assert pub.custom_domain is None  # only admins set the domain
    showcase = client.get("/pubs/irish-rover").text
    assert "plugins/page.php?href=https%3A%2F%2Fwww.facebook.com%2FIrishRoverHamburg" in showcase
    assert "Schaufenster bearbeiten" in showcase


def test_instagram_profile_embed_is_click_to_load(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit")
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "instagram_url": "@irishroverhh", "show_instagram_profile": "1",
        "address": "Großneumarkt 8, 20459 Hamburg"}, follow_redirects=False)
    db_session.expire_all()
    assert db_session.get(Pub, rover["pub"].id).show_instagram_profile is True
    showcase = client.get("/pubs/irish-rover").text
    assert 'data-embed-src="https://www.instagram.com/irishroverhh/embed/"' in showcase
    assert "<iframe" not in showcase  # nothing from Meta before the click
    assert "Großneumarkt 8, 20459 Hamburg" in showcase
    # Without a profile the flag does nothing.
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "show_instagram_profile": "1"}, follow_redirects=False)
    db_session.expire_all()
    assert db_session.get(Pub, rover["pub"].id).show_instagram_profile is False


def test_parse_news_rules():
    today = date(2026, 12, 11)
    item = parse_news("  Quiz  starts at 7pm  ", "Line 1\r\nLine 2", "", "2027-01-31", today)
    assert item.title == "Quiz starts at 7pm" and item.body == "Line 1\nLine 2"
    assert item.starts_on == today and item.ends_on == date(2027, 1, 31)
    for args in (("", None, "", ""), ("x" * 121, None, "", ""), ("T", "x" * 1001, "", ""),
                 ("T", None, "2027-01-02", "2027-01-01"), ("T", None, "31.12.2026", "")):
        with pytest.raises(ShowcaseError):
            parse_news(*args, today)


def test_publican_publishes_and_deletes_news(client, db_session, rover):
    login(client, rover["ralf"])
    url = f"/quizmaster/pubs/{rover['pub'].id}"
    tok = csrf(client.get(f"{url}/edit").text)
    today = date.today()
    response = client.post(f"{url}/news", data={
        "csrf_token": tok, "news_title": "Quiz starting 7pm again from January 2027",
        "news_body": "Special prize: a Guinness Xmas tree ornament for each member of the winning team.",
        "news_starts_on": today.isoformat(), "news_ends_on": ""}, follow_redirects=False)
    assert response.status_code == 303
    client.post(f"{url}/news", data={"csrf_token": tok, "news_title": "Later",
                                     "news_starts_on": (today + timedelta(days=3)).isoformat()})
    client.post(f"{url}/news", data={"csrf_token": tok, "news_title": "Old",
                                     "news_starts_on": (today - timedelta(days=9)).isoformat(),
                                     "news_ends_on": (today - timedelta(days=1)).isoformat()})
    showcase = client.get("/pubs/irish-rover").text
    assert "Quiz starting 7pm again from January 2027" in showcase and "Guinness Xmas tree ornament" in showcase
    assert "Later" not in showcase and ">Old<" not in showcase
    editor = client.get(f"{url}/edit").text
    assert "geplant" in editor and "abgelaufen" in editor
    assert client.post(f"{url}/news", data={"csrf_token": tok, "news_title": ""}).status_code == 400
    assert client.post(f"{url}/news", data={"csrf_token": "x", "news_title": "T"}).status_code == 403
    from app.models import PubNews
    news_id = db_session.query(PubNews).filter(PubNews.title.like("Quiz starting%")).one().id
    client.post(f"{url}/news/{news_id}/delete", data={"csrf_token": tok}, follow_redirects=False)
    assert "Guinness Xmas tree ornament" not in client.get("/pubs/irish-rover").text


def test_quizmasters_and_other_pubs_cannot_touch_news(client, db_session, rover):
    from app.models import PubNews
    db_session.add(PubNews(pub_id=rover["pub"].id, title="Keep me", starts_on=date.today()))
    db_session.commit()
    news_id = db_session.query(PubNews).one().id
    login(client, rover["dirk"])
    tok = csrf(client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text)
    assert client.post(f"/quizmaster/pubs/{rover['pub'].id}/news", data={"csrf_token": tok, "news_title": "X"},
                       follow_redirects=False).status_code == 303
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/news/{news_id}/delete", data={"csrf_token": tok})
    # A publican of another pub cannot delete it through their own pub either.
    login(client, rover["admin"])
    tok = csrf(client.get(f"/quizmaster/pubs/{rover['other_pub'].id}/edit").text)
    client.post(f"/quizmaster/pubs/{rover['other_pub'].id}/news/{news_id}/delete", data={"csrf_token": tok})
    db_session.expire_all()
    assert [n.title for n in db_session.query(PubNews).all()] == ["Keep me"]


def test_bad_links_are_rejected_with_a_message(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit")
    response = client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "feed_posts": "https://evil.example/p/xyz"})
    assert response.status_code == 400
    assert "einzelnen Instagram- oder Facebook-Beiträgen" in response.text
    assert client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={"csrf_token": "x"}).status_code == 403


def test_outsiders_and_quizmasters_cannot_edit(client, db_session, rover):
    for user in (rover["bob"], rover["dirk"]):
        login(client, user)
        response = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/quizmaster/"
    login(client, rover["bob"])
    assert client.get(f"/quizmaster/pubs/{rover['pub'].id}/social", follow_redirects=False).status_code == 303


def test_admin_sets_unique_domain(client, db_session, rover):
    login(client, rover["admin"])
    tok = csrf(client.get(f"/quizmaster/pubs/{rover['other_pub'].id}/edit").text)
    assert client.post(f"/quizmaster/pubs/{rover['other_pub'].id}/edit",
                       data={"csrf_token": tok, "custom_domain": "quiz.other.de"},
                       follow_redirects=False).status_code == 303
    response = client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit",
                           data={"csrf_token": tok, "custom_domain": "https://Quiz.Other.de/"})
    assert response.status_code == 409 and "gehört schon zu einem anderen Pub" in response.text
    assert client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit",
                       data={"csrf_token": tok, "custom_domain": "irish-rover.de"}).status_code == 400
    assert client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit",
                       data={"csrf_token": tok, "custom_domain": "quiz.irish-rover.de"},
                       follow_redirects=False).status_code == 303
    db_session.expire_all()
    pub = db_session.get(Pub, rover["pub"].id)
    assert pub.custom_domain == "quiz.irish-rover.de" and not pub.custom_domain_verified


def test_links_use_the_domain_only_once_verified(client, db_session, rover, monkeypatch):
    monkeypatch.setenv("CUSTOM_DOMAINS_ENABLED", "1")
    login(client, rover["admin"])
    url = f"/quizmaster/pubs/{rover['pub'].id}/edit"
    tok = csrf(client.get(url).text)
    data = {"csrf_token": tok, "custom_domain": "quiz.irish-rover.de", "custom_domain_verified": "1"}
    client.post(url, data=data, follow_redirects=False)
    db_session.expire_all()
    assert not db_session.get(Pub, rover["pub"].id).custom_domain_verified  # new domain: not yet
    assert "https://quiz.irish-rover.de/" not in client.get("/pubs/irish-rover").text
    client.post(url, data=data, follow_redirects=False)
    db_session.expire_all()
    assert db_session.get(Pub, rover["pub"].id).custom_domain_verified
    assert "https://quiz.irish-rover.de/" in client.get("/pubs/irish-rover").text
    # Changing the domain resets the check.
    client.post(url, data={**data, "custom_domain": "quiz2.irish-rover.de"}, follow_redirects=False)
    db_session.expire_all()
    assert not db_session.get(Pub, rover["pub"].id).custom_domain_verified
    # Admin audit log (#64): every domain change, nothing for unchanged saves
    changes = [row.changes for row in db_session.query(AdminAudit).filter_by(
        action="update", target_model="pubs", target_id=rover["pub"].id).order_by(AdminAudit.id)]
    assert changes == [
        {"custom_domain": [None, "quiz.irish-rover.de"]},
        {"custom_domain_verified": [False, True]},
        {"custom_domain": ["quiz.irish-rover.de", "quiz2.irish-rover.de"], "custom_domain_verified": [True, False]},
    ]


# --------------------------------------------------------------------------- #
# Social media kit
# --------------------------------------------------------------------------- #

def test_quizmaster_gets_ready_made_posts(client, db_session, rover):
    night = add_night(db_session, rover["league"], datetime(2026, 11, 20, 19),
                      [("Quizzly Bears", 48), ("Pub Fiction", 45), ("Brainiacs", 41)], qm="Dirk")
    planned = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, qm="Padraig")
    login(client, rover["dirk"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/social")
    assert page.status_code == 200
    text = page.text
    assert "Glückwunsch, Quizzly Bears!" in text
    assert f"/leaderboard/nights/{night.id}/share-square.png?lang=de&amp;download=1" in text
    assert f"/pubs/irish-rover/next-story.png?event={planned.id}&amp;lang=de&amp;download=1" in text
    assert "🎤 Quizmaster: Padraig" in text
    assert "Schaufenster bearbeiten" not in text  # quizmasters post, publicans edit
    english = client.get(f"/quizmaster/pubs/{rover['pub'].id}/social?lang=en").text
    assert "Congratulations, Quizzly Bears!" in english


def test_my_pub_page_offers_every_tool_of_the_pub(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get("/quizmaster/pubs", follow_redirects=False)
    pub_id = rover["pub"].id
    assert page.status_code == 200 and "Mein Pub" in page.text
    for path in ("social", "bookings", "edit", "webhooks"):
        assert f'href="/quizmaster/pubs/{pub_id}/{path}"' in page.text
    assert f'href="/quizmaster/setup/{pub_id}"' in page.text
    assert 'href="/pubs/irish-rover"' in page.text
    login(client, rover["admin"])
    page = client.get("/quizmaster/pubs")
    assert page.status_code == 200 and "Irish Rover" in page.text and "Other Pub" in page.text


# --------------------------------------------------------------------------- #
# Season plan: public quizmaster name
# --------------------------------------------------------------------------- #

def test_season_plan_takes_a_public_quizmaster_name(client, db_session, rover):
    login(client, rover["dirk"])
    tok = csrf(client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text)
    response = client.post("/quizmaster/schedule/series", data={
        "csrf_token": tok, "league_id": str(rover["league"].id), "venue": "Irish Rover", "name": "Pub Quiz",
        "start_date": NEXT_WEEK.date().isoformat(), "start_time": "19:00", "interval_days": "14", "count": "2",
        "quizmaster": "  Padraig  "}, follow_redirects=False)
    assert response.status_code == 303, response.text
    events = db_session.query(Event).order_by(Event.event_date).all()
    assert [e.quizmaster_name for e in events] == ["Padraig", "Padraig"]
    response = client.post(f"/quizmaster/schedule/{events[1].id}/move", data={
        "csrf_token": tok, "date": events[1].event_date.date().isoformat(), "time": "19:30", "quizmaster": "Martin"},
        follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    moved = db_session.get(Event, events[1].id)
    assert moved.quizmaster_name == "Martin" and moved.event_date.minute == 30


# --------------------------------------------------------------------------- #
# Own domain
# --------------------------------------------------------------------------- #

@pytest.fixture()
def domain_client(app_factory, session_factory, db_session, rover, monkeypatch):
    rover["pub"].custom_domain = "quiz.irish-rover.de"
    db_session.commit()
    monkeypatch.setattr(custom_domains, "canonical_base", lambda: "https://app.leagueledger.net")
    monkeypatch.setattr(custom_domains, "canonical_host", lambda: "app.leagueledger.net")
    monkeypatch.delenv("CUSTOM_DOMAIN_PROXY_SECRET", raising=False)
    with TestClient(app_factory(DomainDirectory(session_factory))) as test_client:
        yield test_client


def test_own_domain_root_shows_the_showcase(domain_client):
    page = domain_client.get("/", headers={"host": "quiz.irish-rover.de"})
    assert page.status_code == 200
    assert "Pub-Quiz im Irish Rover" in page.text
    assert "https://app.leagueledger.net/impressum" in page.text


def test_own_domain_via_worker_header_uses_the_pub_host(domain_client, monkeypatch):
    headers = {"host": "app.leagueledger.net", "x-ll-pub-host": "quiz.irish-rover.de"}
    # Without a configured secret the header is never trusted (spoofing).
    assert domain_client.get("/", headers=headers).status_code == 404
    monkeypatch.setenv("CUSTOM_DOMAIN_PROXY_SECRET", "s3cret")
    plain = domain_client.get("/pubs/irish-rover", headers={**headers, "x-ll-proxy-secret": "wrong"})
    assert plain.status_code == 200 and "Für den Pub" in plain.text  # served as the main site
    ok = domain_client.get("/", headers={**headers, "x-ll-proxy-secret": "s3cret"})
    assert "Pub-Quiz im Irish Rover" in ok.text and "Für den Pub" not in ok.text


def test_own_domain_redirects_private_paths_to_the_main_address(domain_client):
    host = {"host": "quiz.irish-rover.de"}
    response = domain_client.get("/quizmaster/schedule?x=1", headers=host, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "https://app.leagueledger.net/quizmaster/schedule?x=1&pub=irish-rover"
    response = domain_client.post("/pubs/irish-rover", headers=host, follow_redirects=False)
    assert response.status_code == 302
    assert domain_client.get("/leagues/irish-rover", headers=host).status_code == 200
    # Other pubs and leagues never show under this pub's domain.
    other = domain_client.get("/pubs/other-pub", headers=host, follow_redirects=False)
    assert other.status_code == 302 and other.headers["location"] == "https://app.leagueledger.net/pubs/other-pub"
    assert domain_client.get("/leagues/someone-else", headers=host, follow_redirects=False).status_code == 302
    assert domain_client.get("/teams/1/join", headers=host, follow_redirects=False).status_code == 302
    assert custom_domains.is_public_path("/teams/12") and not custom_domains.is_public_path("/teams/approve-request/x")


def test_unknown_hosts_are_left_alone(domain_client):
    assert domain_client.get("/", headers={"host": "quiz.unknown.de"}).status_code == 404
    assert domain_client.get("/pubs/irish-rover", headers={"host": "app.leagueledger.net"}).status_code == 200


def test_domain_middleware_is_off_without_flag(session_factory, monkeypatch):
    monkeypatch.delenv("CUSTOM_DOMAINS_ENABLED", raising=False)
    calls = []

    async def inner(scope, receive, send):
        calls.append(scope["path"])

    middleware = CustomDomainMiddleware(inner, domains=DomainDirectory(session_factory))
    import asyncio
    asyncio.run(middleware({"type": "http", "path": "/", "method": "GET", "headers": [(b"host", b"x.y.de")]},
                           None, None))
    assert calls == ["/"]


def test_local_today_uses_hamburg_time(monkeypatch):
    from datetime import timezone

    from app import localtime, schedule, showcase

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            # 23:30 UTC on 10 Dec is already 11 Dec in Hamburg.
            return datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.delenv("TZ_LOCAL", raising=False)
    monkeypatch.setattr(localtime, "datetime", FakeDatetime)
    assert showcase.local_today() == date(2026, 12, 11)
    # The season plan and "upcoming nights" use the same clock (#299).
    assert schedule.today_start() == datetime(2026, 12, 11)
    assert localtime.zone_name() == "Europe/Berlin"

    # TZ_LOCAL moves the day boundary; a misspelt zone falls back to Berlin.
    monkeypatch.setenv("TZ_LOCAL", "America/New_York")
    assert localtime.local_today() == date(2026, 12, 10)
    monkeypatch.setenv("TZ_LOCAL", "Mars/Olympus")
    assert localtime.zone_name() == "Europe/Berlin"
    assert localtime.local_today() == date(2026, 12, 11)


# --------------------------------------------------------------------------- #
# Season plan: venue must be the pub's name
# --------------------------------------------------------------------------- #

def test_admin_renames_a_venue_with_an_address_so_the_showcase_finds_the_nights(client, db_session, rover):
    wrong = "The Irish Rover, Großneumarkt 8, Hamburg"
    nights = [add_night(db_session, rover["league"], NEXT_WEEK + timedelta(days=7 * i), status=STATUS_PLANNED,
                        location=wrong) for i in range(3)]
    assert "Die nächsten Termine stehen bald hier" in client.get("/pubs/irish-rover").text
    login(client, rover["admin"])
    page = client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text
    assert "Ort umbenennen" in page and f'value="{wrong}"' in page
    # A venue-only quizmaster may not rename.
    login(client, rover["dirk"])
    tok = csrf(client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text)
    assert client.post("/quizmaster/schedule/rename-venue", data={
        "csrf_token": tok, "league_id": str(rover["league"].id), "old_venue": wrong,
        "new_venue": "Irish Rover"}).status_code == 403
    login(client, rover["admin"])
    tok = csrf(client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text)
    response = client.post("/quizmaster/schedule/rename-venue", data={
        "csrf_token": tok, "league_id": str(rover["league"].id), "old_venue": wrong,
        "new_venue": " Irish  Rover "}, follow_redirects=False)
    assert response.status_code == 303 and "done=renamed" in response.headers["location"]
    db_session.expire_all()
    assert {db_session.get(Event, n.id).location for n in nights} == {"Irish Rover"}
    showcase = client.get("/pubs/irish-rover").text
    assert "Die nächsten Termine stehen bald hier" not in showcase


def test_rename_refuses_to_create_two_nights_on_one_day(client, db_session, rover):
    add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, location="Irish Rover")
    add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, location="Irish Rover Pub")
    login(client, rover["admin"])
    tok = csrf(client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text)
    response = client.post("/quizmaster/schedule/rename-venue", data={
        "csrf_token": tok, "league_id": str(rover["league"].id), "old_venue": "Irish Rover Pub",
        "new_venue": "Irish Rover"})
    assert response.status_code == 409
    db_session.expire_all()
    assert sorted(e.location for e in db_session.query(Event).all()) == ["Irish Rover", "Irish Rover Pub"]


def test_series_form_suggests_the_pub_name(client, db_session, rover):
    login(client, rover["admin"])
    page = client.get(f"/quizmaster/schedule?league_id={rover['league'].id}").text
    assert 'name="venue" value="Irish Rover"' in page


def test_admin_cannot_plan_a_pub_league_somewhere_else(client, db_session, rover):
    default = League(name="Default League", slug="default", is_active=True)
    db_session.add(default)
    db_session.commit()
    login(client, rover["admin"])
    # Without a league in the address the plan opens on the pub's league, not "Default League".
    page = client.get("/quizmaster/schedule").text
    assert f'name="league_id" value="{rover["league"].id}"' in page
    assert 'name="venue" value="Irish Rover" readonly' in page
    tok = csrf(page)
    response = client.post("/quizmaster/schedule/series", data={
        "csrf_token": tok, "league_id": str(rover["league"].id), "venue": "The Irish Rover, Großneumarkt 8",
        "name": "Pub Quiz", "start_date": NEXT_WEEK.date().isoformat(), "start_time": "19:00",
        "interval_days": "7", "count": "2"}, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert {e.location for e in db_session.query(Event).all()} == {"Irish Rover"}


def test_showcase_embed_is_anonymous_and_frameable(client, db_session, rover):
    rover["pub"].instagram_url = "https://www.instagram.com/irishroverhh/"
    rover["pub"].show_instagram_profile = True
    db_session.commit()
    add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, qm="Padraig")
    login(client, rover["ralf"])  # a logged-in publican still gets no edit links in the widget
    page = client.get("/embed/pubs/irish-rover")
    assert page.status_code == 200
    assert "frame-ancestors *" in page.headers["content-security-policy"]
    text = page.text
    assert "Quizmaster: Padraig" in text and "data-embed-resize" in text and '<base target="_blank">' in text
    assert "/quizmaster/pubs/" not in text and 'name="robots" content="noindex"' in text
    assert "data-embed-consent" not in text  # social block only with ?social=1
    assert "data-embed-consent" in client.get("/embed/pubs/irish-rover?social=1").text
    assert "<header" not in client.get("/embed/pubs/irish-rover?hero=0").text
    # The normal showcase still refuses framing.
    assert "frame-ancestors 'none'" in client.get("/pubs/irish-rover").headers["content-security-policy"]
    assert client.get("/embed/pubs/nope").status_code == 404


def test_edit_page_offers_embed_snippets(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit").text
    assert '[leagueledger pub="irish-rover"]' in page
    assert "/embed/pubs/irish-rover" in page


# --------------------------------------------------------------------------- #
# Lead language per pub (quizarium#184)
# --------------------------------------------------------------------------- #

def test_pub_page_speaks_the_lead_language_unless_the_visitor_chose_one(client, db_session, rover):
    rover["pub"].lead_language = "en"
    db_session.commit()
    german_browser = {"Accept-Language": "de-DE,de;q=0.9"}
    assert '<html lang="en">' in client.get("/pubs/irish-rover", headers=german_browser).text
    assert '<html lang="de">' in client.get("/pubs/irish-rover?lang=de", headers=german_browser).text
    assert '<html lang="de">' in client.get("/pubs/other-pub", headers=german_browser).text


def test_publican_sets_the_lead_language(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit")
    assert 'name="lead_language"' in page.text
    response = client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "lead_language": "en",
    }, follow_redirects=False)
    assert response.status_code == 303, response.text
    db_session.expire_all()
    assert db_session.get(Pub, rover["pub"].id).lead_language == "en"
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/edit")
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/edit", data={
        "csrf_token": csrf(page.text), "lead_language": "fr",
    }, follow_redirects=False)
    db_session.expire_all()
    assert db_session.get(Pub, rover["pub"].id).lead_language == "en"  # unknown values keep the old one
