"""A few rows in the main tables, for the database copy tests (#183).

Covers the types that differ between MySQL, PostgreSQL and SQLite: booleans,
JSON, dates/datetimes, floats, binary data, umlauts.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.models import (
    Event,
    EventResult,
    League,
    Pub,
    PubTable,
    QRCode,
    QRRedemption,
    Team,
    TeamMembership,
    User,
    VenueBrand,
)

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))


def seed(engine) -> dict:
    """Insert sample rows (next to the migrations' default league). Returns row counts per table."""
    with Session(engine) as db:
        pub = Pub(name="The Irish Rover", slug="irish-rover", is_active=True, booking_mode="none")
        db.add(pub)
        db.flush()
        league = League(name="Rover Liga", slug="rover", pub_id=pub.id, qr_points_tiebreaker=True,
                        placement_points=[10, 8, 6])
        db.add(league)
        db.flush()
        users = [
            User(username="Christian", email="Christian@Example.org", is_admin=True, night_mail_opt_in=True,
                 privacy_settings={"email": "private", "teams": "public"}),
            User(username="jörg", email="joerg@example.org", is_active=False),
        ]
        db.add_all(users)
        db.flush()
        teams = [Team(name="Quizzy McQuizface", league_id=league.id), Team(name="Die Schlaumeier", league_id=league.id)]
        db.add_all(teams)
        db.flush()
        db.add(TeamMembership(user_id=users[0].id, team_id=teams[0].id, is_captain=True))
        event = Event(name="Quiz 11.12.", event_date=datetime(2026, 12, 11, 20, 0), league_id=league.id,
                      location="Irish Rover", status="published")
        db.add(event)
        db.flush()
        db.add_all([
            EventResult(event_id=event.id, team_id=teams[0].id, points=41.5, rank=1, round_scores=[7, 8.5, 6]),
            EventResult(event_id=event.id, team_id=teams[1].id, points=38.0, rank=2),
        ])
        code = QRCode(code="sample-code-1", points=5.0, league_id=league.id, used=True, use_count=1)
        db.add(code)
        db.flush()
        db.add(QRRedemption(qr_code_id=code.id, team_id=teams[0].id, user_id=users[0].id, code=code.code,
                            points=5.0, redeemed_at=datetime(2026, 12, 11, 21, 30)))
        db.add(PubTable(pub_id=pub.id, label="Tisch 1", seats=6))
        db.add(VenueBrand(league_id=league.id, venue="Irish Rover", logo_png=PNG))
        db.commit()
    return {"pubs": 1, "leagues": 2, "users": 2, "teams": 2, "team_membership": 1, "events": 1,
            "event_results": 2, "qr_codes": 1, "qr_redemptions": 1, "pub_tables": 1, "venue_brands": 1}
