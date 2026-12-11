#!/usr/bin/env python3
"""``GET /leagues/{slug}/calendar.ics``: a league's quiz nights to subscribe to (issue #213).

Public and read-only like the embed widget: active leagues only, planned
nights (cancelled ones flagged ``STATUS:CANCELLED`` so subscribed calendars
drop them) and the nights of the last weeks that already have published
results. Drafts and quizmaster or player data never appear.
"""
import re
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..calendar_feed import build_calendar, public_base_url, sequence_of, uid_host
from ..db import SessionLocal
from ..i18n import request_language, translate
from ..models import Event, League
from ..quiz_results import STATUS_CANCELLED, STATUS_PLANNED, published_only
from ..schedule import has_time, today_start

router = APIRouter()

PAST_DAYS = 60
FUTURE_DAYS = 2 * 366
MAX_EVENTS = 500
FEED_CACHE = "public, max-age=300"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def feed_events(db: Session, league: League):
    start = today_start() - timedelta(days=PAST_DAYS)
    planned = Event.status.in_([STATUS_PLANNED, STATUS_CANCELLED])
    played = published_only() & Event.results.any()
    return (
        db.query(Event)
        .filter(Event.league_id == league.id, Event.event_date >= start,
                Event.event_date < today_start() + timedelta(days=FUTURE_DAYS),
                planned | played)
        .order_by(Event.event_date, Event.id)
        .limit(MAX_EVENTS)
        .all()
    )


@router.get("/{slug}/calendar.ics")
def league_calendar(request: Request, slug: str, db: Session = Depends(get_db)):
    league = db.query(League).filter(League.slug == slug.lower(), League.is_active == True,  # noqa: E712
                                     League.pub_group_id.is_(None)).first()
    if league is None:
        return Response("Unknown league.", status_code=404, media_type="text/plain")
    lang = request_language(request)
    base = public_base_url(request)
    host = uid_host(base)
    items = []
    for event in feed_events(db, league):
        cancelled = event.status == STATUS_CANCELLED
        summary = event.name or league.name
        if cancelled:
            summary = translate("Cancelled: %(name)s", lang) % {"name": summary}
        has_results = event.status not in (STATUS_PLANNED, STATUS_CANCELLED)
        url = (f"{base}/leaderboard/nights/{event.id}" if has_results
               else f"{base}/leaderboard/?league_id={league.id}")
        items.append({
            "uid": f"night-{event.id}@{host}",
            "start": event.event_date,
            "all_day": not has_time(event),
            "summary": summary,
            "location": event.location,
            "description": f"{league.name}\n{url}",
            "url": url,
            "cancelled": cancelled,
            "last_modified": event.updated_at or event.created_at,
            "sequence": sequence_of(event.created_at, event.updated_at),
        })
    body = build_calendar(league.name, items)
    return Response(
        body,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Cache-Control": FEED_CACHE,
            "Content-Disposition": f'inline; filename="{re.sub(r"[^A-Za-z0-9_-]", "", league.slug) or "league"}.ics"',
            "X-Content-Type-Options": "nosniff",
        },
    )
