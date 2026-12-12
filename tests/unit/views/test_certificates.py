#!/usr/bin/env python3
"""Certificates for the halfway champion and the top three of a season (#230)."""
import io
from datetime import date, datetime

import pytest

from app import showcase
from app.certificates import KIND_HALFWAY, KIND_SEASON, certificate_set
from app.models import Event, League, LeagueQuizmaster, Pub, PubPublican, Season, User, VenuePublican
from app.quiz_results import ResultRow, replace_results

try:  # text extraction when available (requirements-dev), else a weaker byte check
    import pypdf
except ImportError:  # pragma: no cover
    pypdf = None


def pdf_text(content: bytes) -> str:
    if pypdf is None:  # pragma: no cover
        return content.decode("latin-1")
    reader = pypdf.PdfReader(io.BytesIO(content))
    return "\n".join(page.extract_text() for page in reader.pages)


def page_count(content: bytes) -> int:
    if pypdf is None:  # pragma: no cover
        return content.count(b"/Type /Page\n") or content.count(b"/Type /Page ")
    return len(pypdf.PdfReader(io.BytesIO(content)).pages)


def night(db, league, day, rows):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=datetime(*day, 19), status="published")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow(name, points) for name, points in rows])
    db.commit()


@pytest.fixture()
def world(db_session):
    db = db_session
    rover = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True)
    other = League(name="Shamrock", slug="shamrock", is_active=True)
    db.add_all([rover, other])
    db.commit()
    season = Season(league_id=rover.id, name="Saison 2027", start_date=date(2027, 1, 1),
                    end_date=date(2027, 12, 31))  # halfway: 30 June (default)
    db.add(season)
    users = {name: User(username=name, email=f"{name}@example.com", is_active=True)
             for name in ("admin", "dirk", "ralf", "paula", "martin", "nobody")}
    users["admin"].is_admin = True
    db.add_all(users.values())
    pub = Pub(name="Irish Rover", slug="rover-pub")
    db.add(pub)
    db.commit()
    rover.pub_id = pub.id
    db.add_all([
        LeagueQuizmaster(league_id=rover.id, user_id=users["dirk"].id, venue="Irish Rover"),
        VenuePublican(league_id=rover.id, user_id=users["ralf"].id, venue="Irish Rover"),
        PubPublican(pub_id=pub.id, user_id=users["paula"].id),
        LeagueQuizmaster(league_id=other.id, user_id=users["martin"].id, venue="Shamrock"),
    ])
    db.commit()
    # Before halfway: Alpha and Bravo share 1st place (10 points each), Charlie 3rd, Delta 4th.
    night(db, rover, (2027, 3, 5), [("Alpha", 30), ("Bravo", 30), ("Charlie", 20), ("Delta", 10)])
    # After halfway: Charlie 1st, Alpha 2nd, Bravo 3rd -> season: Alpha 18, Bravo/Charlie 16 (tie), Delta 10.
    night(db, rover, (2027, 8, 5), [("Charlie", 40), ("Alpha", 35), ("Bravo", 30), ("Delta", 5)])
    return {"rover": rover.id, "season": season.id, **{name: user.id for name, user in users.items()}}


@pytest.fixture()
def today(monkeypatch):
    def set_today(value: date):
        monkeypatch.setattr(showcase, "local_today", lambda: value)
    set_today(date(2028, 1, 10))
    return set_today


def login(client, user_id):
    client.get(f"/_test/login/{user_id}")


def placed(cert_set):
    return sorted((cert.place, cert.team) for cert in cert_set.certificates)


# --- who gets a certificate -------------------------------------------------------

def test_halfway_champions_share_first_place(db_session, world):
    league, season = db_session.get(League, world["rover"]), db_session.get(Season, world["season"])
    result = certificate_set(db_session, league, season, KIND_HALFWAY, today=date(2027, 7, 1))
    assert result.available and not result.provisional
    assert placed(result) == [(1, "Alpha"), (1, "Bravo")]
    assert result.reference_date == date(2027, 6, 30)


def test_halfway_not_available_before_the_halfway_date(db_session, world):
    league, season = db_session.get(League, world["rover"]), db_session.get(Season, world["season"])
    for day in (date(2027, 5, 1), date(2027, 6, 30)):
        result = certificate_set(db_session, league, season, KIND_HALFWAY, today=day)
        assert not result.available and not result.certificates


def test_halfway_needs_results(db_session, world):
    db = db_session
    league = db.get(League, world["rover"])
    empty = Season(league_id=league.id, name="Saison 2029", start_date=date(2029, 1, 1), end_date=date(2029, 12, 31))
    db.add(empty)
    db.commit()
    result = certificate_set(db, league, empty, KIND_HALFWAY, today=date(2029, 8, 1))
    assert not result.available
    assert result.reason == "No results in this period yet."


def test_season_top_three_with_tie(db_session, world):
    league, season = db_session.get(League, world["rover"]), db_session.get(Season, world["season"])
    result = certificate_set(db_session, league, season, KIND_SEASON, today=date(2028, 1, 1))
    assert result.available and not result.provisional
    # Bravo and Charlie tie on 2nd place (16 league points, 60 quiz points, one win each): both get one.
    assert placed(result) == [(1, "Alpha"), (2, "Bravo"), (2, "Charlie")]
    assert result.reference_date == date(2027, 12, 31)


def test_season_is_provisional_while_running(db_session, world):
    league, season = db_session.get(League, world["rover"]), db_session.get(Season, world["season"])
    result = certificate_set(db_session, league, season, KIND_SEASON, today=date(2027, 9, 1))
    assert result.available and result.provisional
    assert placed(result) == [(1, "Alpha"), (2, "Bravo"), (2, "Charlie")]
    assert result.reference_date == date(2027, 9, 1)


def test_no_season_certificate_before_the_start(db_session, world):
    league, season = db_session.get(League, world["rover"]), db_session.get(Season, world["season"])
    assert not certificate_set(db_session, league, season, KIND_SEASON, today=date(2026, 12, 1)).available


# --- permissions -----------------------------------------------------------------

@pytest.mark.parametrize("who", ["admin", "dirk", "ralf", "paula"])
def test_authorised_people_get_the_pdf_and_the_page(client, world, today, who):
    login(client, world[who])
    response = client.get(f"/quizmaster/certificates/{world['season']}/season.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert "attachment" in response.headers["content-disposition"]
    page = client.get(f"/quizmaster/certificates?league_id={world['rover']}")
    assert page.status_code == 200
    assert "Alpha" in page.text and "Charlie" in page.text


@pytest.mark.parametrize("who", [None, "nobody", "martin"])
def test_everyone_else_gets_403(client, world, today, who):
    if who:
        login(client, world[who])
    for kind in ("season", "halfway"):
        assert client.get(f"/quizmaster/certificates/{world['season']}/{kind}.pdf").status_code == 403
    if who:
        refused = client.get(f"/quizmaster/certificates?league_id={world['rover']}")
        assert refused.status_code == 403
        # A page with a message and a way back, not a bare line of English text.
        assert 'data-blocked="forbidden"' in refused.text and 'href="/quizmaster/"' in refused.text
        assert "Das gehört zu einer anderen Liga" in refused.text


def test_page_redirects_anonymous_visitors_to_login(client, world):
    response = client.get(f"/quizmaster/certificates?league_id={world['rover']}", follow_redirects=False)
    assert response.status_code == 303 and "/auth/login" in response.headers["location"]


def test_unknown_season_kind_or_team(client, world, today):
    login(client, world["admin"])
    assert client.get("/quizmaster/certificates/9999/season.pdf").status_code == 403
    assert client.get(f"/quizmaster/certificates/{world['season']}/other.pdf").status_code == 404
    assert client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?team=9999").status_code == 404


# --- PDF content -----------------------------------------------------------------

def test_combined_pdf_has_one_page_per_team(client, world, today):
    login(client, world["dirk"])
    response = client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?lang=de")
    assert page_count(response.content) == 3
    text = pdf_text(response.content)
    assert "SAISONSIEGER" in text and "2. PLATZ" in text
    for name in ("Alpha", "Bravo", "Charlie", "Urkunde", "Irish Rover Quiz League", "Saison 2027",
                 "2. Platz", "Quizmaster"):
        assert name in text, name
    assert "Delta" not in text
    assert "VORLÄUFIG" not in text


def test_single_team_pdf_in_english(client, world, db_session, today):
    from app.models import Team

    charlie = db_session.query(Team).filter(Team.name == "Charlie").one()
    login(client, world["ralf"])
    response = client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?team={charlie.id}&lang=en")
    assert response.status_code == 200
    assert page_count(response.content) == 1
    text = pdf_text(response.content)
    assert "Charlie" in text and "Alpha" not in text
    assert "Certificate" in text and "2nd place" in text and "16 league points" in text
    assert "charlie" in response.headers["content-disposition"]


def test_halfway_pdf(client, world, today):
    today(date(2027, 7, 15))
    login(client, world["dirk"])
    response = client.get(f"/quizmaster/certificates/{world['season']}/halfway.pdf?lang=de")
    assert response.status_code == 200
    text = pdf_text(response.content)
    assert "HALBZEITMEISTER" in text and "Alpha" in text and "Bravo" in text and "Charlie" not in text
    assert "30.06.2027" in text


def test_halfway_pdf_is_404_before_the_halfway_date(client, world, today):
    today(date(2027, 6, 1))
    login(client, world["dirk"])
    assert client.get(f"/quizmaster/certificates/{world['season']}/halfway.pdf").status_code == 404


def test_provisional_watermark_before_the_end(client, world, today):
    today(date(2027, 9, 1))
    login(client, world["dirk"])
    response = client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?lang=de")
    assert response.status_code == 200
    text = pdf_text(response.content)
    assert "VORLÄUFIG" in text and "Vorschau" in text
    page = client.get(f"/quizmaster/certificates?league_id={world['rover']}&lang=de")
    assert "Vorläufig" in page.text
    english = pdf_text(client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?lang=en").content)
    assert "PROVISIONAL" in english


def test_quizmaster_home_links_to_the_certificates(client, world, today):
    login(client, world["dirk"])
    page = client.get("/quizmaster/")
    assert f"/quizmaster/certificates?league_id={world['rover']}" in page.text
    login(client, world["martin"])
    assert f"/quizmaster/certificates?league_id={world['rover']}" not in client.get("/quizmaster/").text


# --- team names outside the certificate font --------------------------------------

@pytest.mark.parametrize("stored,printed", [
    ("Łódź Quizzers", "Lódz Quizzers"),   # ł has no NFKD base: hand map; ź -> z via NFKD
    ("Ölçek", "Ölçek"),                   # in the font: unchanged
    ("Ölçek", "Ölçek"),       # decomposed input is NFC-normalised first
    ("Ğazi", "Gazi"),
    ("İstanbul Şahin 🍺", "Istanbul Sahin"),
])
def test_printable_spells_missing_letters_with_their_base_letter(stored, printed):
    from app.share_image import printable

    for kind in ("bold", "sans", "serif"):
        assert printable(stored, kind) == printed


def _rename(db, names):
    from app.models import Team

    for old, new in names.items():
        db.query(Team).filter(Team.name == old).one().name = new
    db.commit()


def test_pdf_and_page_with_names_outside_the_font(client, world, db_session, today):
    _rename(db_session, {"Alpha": "Łódź Quizzers", "Bravo": "Ölçek", "Charlie": "Ğazi"})
    login(client, world["dirk"])
    text = pdf_text(client.get(f"/quizmaster/certificates/{world['season']}/season.pdf?lang=en").content)
    for name in ("Lódz Quizzers", "Ölçek", "Gazi"):
        assert name in text, name
    assert "ód Quizzers" not in text.replace("Lódz Quizzers", "")
    page = client.get(f"/quizmaster/certificates?league_id={world['rover']}&lang=en").text
    assert "Łódź Quizzers" in page and "Ğazi" in page  # the stored names stay on the page
    # Notes for Łódź (halfway + season) and Ğazi (season), never for Ölçek.
    assert page.count("data-printed-name") == 3
    assert "Printed as “Ölçek”" not in page
    assert "Printed as “Lódz Quizzers”" in page and "Printed as “Gazi”" in page
    german = client.get(f"/quizmaster/certificates?league_id={world['rover']}&lang=de").text
    assert "Gedruckt als „Gazi“" in german
