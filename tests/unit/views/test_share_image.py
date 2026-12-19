#!/usr/bin/env python3
"""Winners image of a quiz night for social media, in the venue's colours and logo."""
import io
import re
from datetime import date, datetime

import pytest
from PIL import Image

from app.models import Event, League, Season, User, VenueBrand, VenuePublican
from app.quiz_results import ResultRow, replace_results
from app.share_image import Brand, NightCard, format_points, normalize_logo, printable, render_night


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2)
    ralf = User(username="ralf", email="ralf@example.com")
    stranger = User(username="stranger", email="s@example.com")
    db_session.add_all([league, ralf, stranger])
    db_session.commit()
    db_session.add(Season(league_id=league.id, name="Saison 2027", start_date=date(2027, 1, 1),
                          end_date=date(2027, 12, 31)))
    db_session.add(VenuePublican(league_id=league.id, user_id=ralf.id, venue="Irish Rover"))
    db_session.commit()
    return {"league": league, "ralf": ralf, "stranger": stranger}


def night(db_session, league, status="published"):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=datetime(2027, 1, 7, 19), quizmaster_name="Dirk", status=status)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [
        ResultRow("Quizzly Bears", None, round_scores=[9, 9]), ResultRow("Pub Fiction", None, round_scores=[8, 8]),
        ResultRow("Brainiacs", None, round_scores=[5, 5]), ResultRow("Newbies", None, round_scores=[1, 1])])
    db_session.commit()
    return event


def png_size(content):
    return Image.open(io.BytesIO(content)).size


def logo_bytes(fmt="PNG", size=(1200, 800)):
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format=fmt)
    return out.getvalue()


def test_night_image_square_and_story(client, db_session, rover):
    event = night(db_session, rover["league"])
    square = client.get(f"/leaderboard/nights/{event.id}/share-square.png")
    assert square.status_code == 200 and square.headers["content-type"] == "image/png"
    assert png_size(square.content) == (1080, 1080)
    story = client.get(f"/leaderboard/nights/{event.id}/share-story.png?download=1")
    assert png_size(story.content) == (1080, 1920)
    assert 'filename="sieger-irish-rover-2027-01-07-story.png"' in story.headers["content-disposition"]
    assert client.get(f"/leaderboard/nights/{event.id}/share-poster.png").status_code == 404


def test_night_page_links_the_image(client, db_session, rover):
    event = night(db_session, rover["league"])
    page = client.get(f"/leaderboard/nights/{event.id}?lang=de")
    assert f"/leaderboard/nights/{event.id}/share-story.png" in page.text
    assert "Siegerbild für Social Media" in page.text


def test_draft_image_only_for_editors(client, db_session, rover):
    event = night(db_session, rover["league"], status="draft")
    assert client.get(f"/leaderboard/nights/{event.id}/share-square.png").status_code == 404
    client.get(f"/_test/login/{rover['ralf'].id}")
    response = client.get(f"/leaderboard/nights/{event.id}/share-square.png")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]


def test_publican_sets_colours_and_logo(client, db_session, rover):
    night(db_session, rover["league"])
    client.get(f"/_test/login/{rover['ralf'].id}")
    league_id = rover["league"].id
    page = client.get(f"/quizmaster/venue?league_id={league_id}&venue=Irish+Rover")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text.split('id="share-look"')[1]).group(1)
    response = client.post("/quizmaster/venue/brand", data={
        "csrf_token": token, "league_id": league_id, "venue": "Irish Rover",
        "background_color": "#0B3D2E", "accent_color": "#e8b04a"},
        files={"logo": ("rover.jpg", logo_bytes("JPEG"), "image/jpeg")}, follow_redirects=False)
    assert response.status_code == 303
    brand = db_session.query(VenueBrand).one()
    db_session.refresh(brand)
    assert brand.background_color == "#0b3d2e" and brand.accent_color == "#e8b04a"
    assert max(Image.open(io.BytesIO(brand.logo_png)).size) == 600
    preview = client.get(f"/quizmaster/venue/brand-preview.png?league_id={league_id}&venue=Irish%20Rover")
    assert preview.status_code == 200 and png_size(preview.content) == (1080, 1080)
    # The brand colour is used as the background of the image
    image = Image.open(io.BytesIO(preview.content)).convert("RGB")
    assert image.getpixel((540, 1070)) == (11, 61, 46)

    bad = client.post("/quizmaster/venue/brand", data={
        "csrf_token": token, "league_id": league_id, "venue": "Irish Rover",
        "background_color": "#0B3D2E", "accent_color": "#e8b04a"},
        files={"logo": ("x.png", b"not an image", "image/png")})
    assert bad.status_code == 400


def test_strangers_cannot_change_the_look(client, db_session, rover):
    client.get(f"/_test/login/{rover['stranger'].id}")
    league_id = rover["league"].id
    assert client.get(f"/quizmaster/venue/brand-preview.png?league_id={league_id}&venue=Irish+Rover").status_code == 404
    response = client.post("/quizmaster/venue/brand", data={
        "league_id": league_id, "venue": "Irish Rover", "background_color": "#000000", "accent_color": "#ffffff"},
        follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(VenueBrand).count() == 0


def test_renderer_handles_emoji_ties_and_light_colours():
    winners = [{"placement": 1, "team": "Quizzly Bears 🐻", "quiz_points": 40},
               {"placement": 1, "team": "A" * 120, "quiz_points": 40},
               {"placement": 3, "team": "C", "quiz_points": 30.5},
               {"placement": 3, "team": "D", "quiz_points": 30.5},
               {"placement": 3, "team": "E", "quiz_points": 30.5}]
    card = NightCard("Irish Rover", "07.01.2027", None, None, winners)
    for fmt, size in (("square", (1080, 1080)), ("story", (1080, 1920))):
        assert png_size(render_night(card, Brand(background="#ffffff", accent="#9c3d2b"), fmt, "en")) == size
    assert printable("Quizzly Bears 🐻") == "Quizzly Bears"
    assert printable("🐻") == "?"
    assert format_points(30.5, "de") == "30,5" and format_points(30.0, "en") == "30"


def test_normalize_logo_rejects_garbage():
    with pytest.raises(ValueError):
        normalize_logo(b"<svg></svg>")
    assert Image.open(io.BytesIO(normalize_logo(logo_bytes(size=(100, 50))))).size == (100, 50)


def test_every_name_line_fits():
    from PIL import ImageDraw

    from app.share_image import _fit
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font, lines = _fit(draw, "W" * 90 + " Club", "bold", 66, 600, max_lines=2, min_size=24)
    assert lines and all(draw.textlength(line, font=font) <= 600 for line in lines)


def test_brand_matches_venue_like_the_rights(db_session, rover):
    from app.night_report import venue_brand
    db_session.add(VenueBrand(league_id=rover["league"].id, venue="Große Freiheit", background_color="#000000"))
    db_session.commit()
    assert venue_brand(db_session, rover["league"].id, "GROSSE  FREIHEIT") is not None


def test_image_without_explicit_language_is_not_shared_cached(client, db_session, rover):
    event = night(db_session, rover["league"])
    assert "public" in client.get(f"/leaderboard/nights/{event.id}/share-square.png?lang=en").headers["cache-control"]
    assert "private" in client.get(f"/leaderboard/nights/{event.id}/share-square.png").headers["cache-control"]


def test_preview_finds_the_venue_night_behind_other_venues(db_session, rover):
    from app.views.quizmaster import _latest_night
    rover_night = night(db_session, rover["league"])
    for day in range(1, 60):
        other = Event(name="Pub Quiz", league_id=rover["league"].id, location="Elsewhere", source="manual",
                      event_date=datetime(2027, 3, 1, 19), status="published")
        db_session.add(other)
        db_session.flush()
        replace_results(db_session, other, rover["league"], [ResultRow(f"T{day}", None, round_scores=[1, 1])])
    db_session.commit()
    assert _latest_night(db_session, rover["league"].id, "irish rover").id == rover_night.id


def test_wide_wordmark_logo_uses_the_width():
    from app.share_image import _logo_image
    wide = io.BytesIO()
    Image.new("RGBA", (400, 95), (255, 255, 255, 0)).save(wide, format="PNG")
    logo = _logo_image(Brand(logo_png=wide.getvalue()), 190, max_width=880)
    assert logo.width > 700 and logo.height <= 190
    square = _logo_image(Brand(logo_png=wide.getvalue()), 190)
    assert square.width <= 190
