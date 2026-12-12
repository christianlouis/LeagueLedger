"""Three demo pubs that show the white label (app/tenant.py) with clearly different looks.

    python -m app.tools.seed_demo_pubs            # create or refresh the demo pubs
    python -m app.tools.seed_demo_pubs --remove   # switch them off again (hidden everywhere)

Each demo pub gets its own name, logo, colours, fonts and lead language, a house
league with a running season, played nights with results, planned nights and a
news item. Everything is marked as a demo: ``Pub.is_demo`` (hidden from public
lists, ``noindex``), leagues and teams carry a ``demo-`` slug/prefix. Real pubs
such as the Irish Rover are never touched: the script only ever works on the
slugs below. Idempotent: a second run refreshes the look and adds nothing twice.
"""
from __future__ import annotations

import argparse
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import List, Tuple

from sqlalchemy.orm import Session

from ..models import Event, League, Pub, PubNews, Season, VenueBrand
from ..quiz_results import STATUS_PLANNED, ResultRow, replace_results

LOGO_DIR = Path(__file__).resolve().parent.parent / "static" / "images" / "demo"


@dataclass(frozen=True)
class DemoPub:
    slug: str
    name: str
    app_name: str
    city: str
    address: str
    tagline: str
    description: str
    primary: str
    accent: str
    paper: str
    font: str
    lead_language: str
    weekday: int  # 0 = Monday
    start: time
    quizmaster: str
    logo: str
    teams: Tuple[str, ...]
    news: Tuple[str, str]


DEMO_PUBS: Tuple[DemoPub, ...] = (
    DemoPub(
        slug="demo-crooked-anchor", name="The Crooked Anchor", app_name="Anchor Quiz",
        city="Hamburg", address="Am Sandtorkai 7, 20457 Hamburg (Demo)",
        tagline="Harbour pub quiz, every Tuesday at 8.",
        description="Six rounds, one music round, a picture round and the famous anchor estimate. "
                    "Teams of up to six. Demo pub of LeagueLedger.",
        primary="#13294b", accent="#f2a541", paper="#f3efe6", font="harbour", lead_language="en",
        weekday=1, start=time(20, 0), quizmaster="Captain Morgan", logo="crooked-anchor.png",
        teams=("Quizzy McQuizface", "The Deckhands", "Knot Our Problem", "Fish & Quips", "Salty Sea Dogs",
               "Lost at Sea", "The Lighthouse Keepers", "Ship Happens"),
        news=("Christmas special on 22 December", "Mince pies for every team and a bottle of rum for the winners."),
    ),
    DemoPub(
        slug="demo-goldener-hirsch", name="Zum Goldenen Hirsch", app_name="Hirsch-Quiz",
        city="München", address="Hirschgasse 12, 80331 München (Demo)",
        tagline="Das Wirtshaus-Quiz seit 1897. Fast.",
        description="Jeden Mittwoch um 19 Uhr in der Stube: fünf Runden, eine Schätzfrage, "
                    "eine Maß für die Sieger. Demo-Pub von LeagueLedger.",
        primary="#5a1e1b", accent="#d9b44a", paper="#fbf5e8", font="tavern", lead_language="de",
        weekday=2, start=time(19, 0), quizmaster="Resi", logo="goldener-hirsch.png",
        teams=("Die Weißwurstfrühstücker", "Brezn-Bande", "Obazda Allstars", "Die Gamsbärte",
               "Weißbier Wissen", "Hirsch und Hase", "Die Stammtischbrüder"),
        news=("Wiesn-Quiz im September", "Sonderrunde nur zum Oktoberfest, Tische vorher reservieren."),
    ),
    DemoPub(
        slug="demo-pixel-and-pint", name="Pixel & Pint", app_name="Pixel Quiz League",
        city="Berlin", address="Warschauer Str. 42, 10243 Berlin (Demo)",
        tagline="Craft beer, retro games and the nerdiest quiz in Friedrichshain.",
        description="Every Thursday at 8 pm: gaming, sci-fi, internet culture and a boss round. "
                    "Demo pub of LeagueLedger.",
        primary="#2a0f4f", accent="#39e5b6", paper="#f4f1fb", font="arcade", lead_language="de",
        weekday=3, start=time(20, 0), quizmaster="Player One", logo="pixel-and-pint.png",
        teams=("Ctrl Alt Defeat", "404 Team Not Found", "The Respawners", "Pint Pong", "Git Gud",
               "Loading...", "Bit Happens", "Hoppy Gilmore"),
        news=("Boss round on 18 December", "Double points in round six, bring your best gamer."),
    ),
)

PLAYED_NIGHTS = 8
PLANNED_NIGHTS = 4


def _night_dates(weekday: int, start: time, today: date) -> Tuple[List[datetime], List[datetime]]:
    offset = (today.weekday() - weekday) % 7 or 7
    last = today - timedelta(days=offset)
    played = [datetime.combine(last - timedelta(weeks=week), start) for week in reversed(range(PLAYED_NIGHTS))]
    first_next = last + timedelta(weeks=1)
    planned = [datetime.combine(first_next + timedelta(weeks=week), start) for week in range(PLANNED_NIGHTS)]
    return played, planned


def _upsert_pub(db: Session, spec: DemoPub) -> Pub:
    pub = db.query(Pub).filter(Pub.slug == spec.slug).first()
    if pub is None:
        pub = Pub(slug=spec.slug, name=spec.name)
        db.add(pub)
    elif not pub.is_demo:
        raise SystemExit(f"Pub {spec.slug!r} exists and is not a demo pub: refusing to touch it.")
    pub.name = spec.name
    pub.is_demo = True
    pub.is_active = True
    pub.city, pub.address = spec.city, spec.address
    pub.tagline, pub.description = spec.tagline, spec.description
    pub.app_name = spec.app_name
    pub.theme_primary, pub.theme_accent, pub.theme_paper = spec.primary, spec.accent, spec.paper
    pub.theme_font = spec.font
    pub.lead_language = spec.lead_language
    db.flush()
    return pub


def _league(db: Session, pub: Pub, spec: DemoPub) -> League:
    league = db.query(League).filter(League.slug == spec.slug).first()
    if league is None:
        league = League(slug=spec.slug, name=f"{spec.app_name} (Demo)", is_active=True,
                        publisher_name=spec.name, pub_id=pub.id, result_rounds=6)
        db.add(league)
        db.flush()
    league.pub_id = pub.id
    return league


def _brand(db: Session, league: League, spec: DemoPub) -> None:
    from ..share_image import normalize_logo
    brand = db.query(VenueBrand).filter(VenueBrand.league_id == league.id, VenueBrand.venue == spec.name).first()
    if brand is None:
        brand = VenueBrand(league_id=league.id, venue=spec.name)
        db.add(brand)
    brand.background_color = spec.primary
    brand.accent_color = spec.accent
    brand.logo_png = normalize_logo((LOGO_DIR / spec.logo).read_bytes())


def _season(db: Session, league: League, spec: DemoPub, today: date) -> None:
    year = today.year
    label = "Saison" if spec.lead_language == "de" else "Season"
    if not db.query(Season).filter(Season.league_id == league.id).first():
        db.add(Season(league_id=league.id, name=f"{label} {year}/{year + 1}",
                      start_date=today - timedelta(weeks=PLAYED_NIGHTS + 1),
                      end_date=today + timedelta(weeks=40)))


def _nights(db: Session, league: League, spec: DemoPub, today: date) -> None:
    if db.query(Event.id).filter(Event.league_id == league.id).first() is not None:
        return  # nights exist: a re-run (e.g. at every start) adds nothing
    existing = set()
    played, planned = _night_dates(spec.weekday, spec.start, today)
    rng = random.Random(spec.slug)
    strength = {team: rng.uniform(30, 52) for team in spec.teams}
    for when in played:
        if when in existing:
            continue
        event = Event(name="Pub Quiz", league_id=league.id, location=spec.name, event_date=when,
                      source="manual", quizmaster_name=spec.quizmaster, status="published")
        db.add(event)
        db.flush()
        present = [team for team in spec.teams if rng.random() > 0.15]
        rows = [ResultRow(team, round(min(60, max(10, strength[team] + rng.uniform(-8, 8))))) for team in present]
        replace_results(db, event, league, rows)
    for when in planned:
        if when not in existing:
            db.add(Event(name="Pub Quiz", league_id=league.id, location=spec.name, event_date=when,
                         source="manual", quizmaster_name=spec.quizmaster, status=STATUS_PLANNED))


def _news(db: Session, pub: Pub, spec: DemoPub, today: date) -> None:
    title, body = spec.news
    if not db.query(PubNews).filter(PubNews.pub_id == pub.id, PubNews.title == title).first():
        db.add(PubNews(pub_id=pub.id, title=title, body=body, starts_on=today - timedelta(days=3),
                       ends_on=today + timedelta(days=60)))


def seed(db: Session, today: date | None = None) -> List[Pub]:
    today = today or date.today()
    pubs = []
    for spec in DEMO_PUBS:
        pub = _upsert_pub(db, spec)
        league = _league(db, pub, spec)
        _brand(db, league, spec)
        _season(db, league, spec, today)
        _nights(db, league, spec, today)
        _news(db, pub, spec, today)
        pubs.append(pub)
    db.commit()
    return pubs


def remove(db: Session) -> int:
    """Switch the demo pubs and their leagues off (hidden everywhere, history kept)."""
    count = 0
    for spec in DEMO_PUBS:
        pub = db.query(Pub).filter(Pub.slug == spec.slug, Pub.is_demo == True).first()  # noqa: E712
        if pub is None:
            continue
        for league in pub.leagues:
            if league.slug == spec.slug:
                league.is_active = False
        pub.is_active = False
        count += 1
    db.commit()
    return count


def enabled() -> bool:
    """``DEMO_PUBS_ENABLED``: create/refresh the demo pubs at every start (app/main.py)."""
    import os
    return os.getenv("DEMO_PUBS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def seed_at_startup() -> None:
    from ..db import SessionLocal
    db = SessionLocal()
    try:
        seed(db)
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--remove", action="store_true", help="delete the demo pubs again")
    args = parser.parse_args()
    from ..db import SessionLocal
    db = SessionLocal()
    try:
        if args.remove:
            print(f"Removed {remove(db)} demo pubs.")
        else:
            for pub in seed(db):
                print(f"Demo pub {pub.name}: /pubs/{pub.slug}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
