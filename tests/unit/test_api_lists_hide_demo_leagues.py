#!/usr/bin/env python3
"""League lists of the API and the MCP server leave out the sales demo pubs."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import public_api
from app.models import Base, League, Pub


def test_demo_leagues_are_reachable_by_slug_but_not_listed():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    demo = Pub(name="The Crooked Anchor", slug="demo-crooked-anchor", is_demo=True)
    real = Pub(name="Irish Rover", slug="irish-rover")
    db.add_all([demo, real])
    db.flush()
    db.add_all([
        League(name="Anchor Quiz (Demo)", slug="demo-crooked-anchor", is_active=True, pub_id=demo.id),
        League(name="Rover League", slug="rover", is_active=True, pub_id=real.id),
        League(name="No pub", slug="no-pub", is_active=True),
    ])
    db.commit()

    listed = [league["slug"] for league in public_api.list_leagues(db)["leagues"]]

    assert listed == ["no-pub", "rover"]
    assert public_api.get_league(db, "demo-crooked-anchor").name == "Anchor Quiz (Demo)"
