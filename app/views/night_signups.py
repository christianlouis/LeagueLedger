"""Team page actions: sign up for a quiz night, and a captain's news to the team's passes.

    POST /teams/{team_id}/nights/{event_id}/signup     "we will probably come" (members)
    POST /teams/{team_id}/nights/{event_id}/withdraw   take the sign-up back (members)
    POST /teams/{team_id}/news                         one line to the team's wallet passes (captains)

All forms carry the CSRF token of the team page. Unknown teams/nights and
missing rights end on the team page with an error flag, never with details.
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .. import night_signups
from ..db import SessionLocal
from ..models import Event, Team
from ..utils.rate_limit import RateLimiter, client_key
from .quizmaster import csrf_valid, current_user

router = APIRouter()

action_limiter = RateLimiter(max_requests=30, window_seconds=60)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _back(team_id: int, flag: str) -> RedirectResponse:
    return RedirectResponse(url=f"/teams/{team_id}?nights={flag}#nights", status_code=303)


async def _checked(request: Request, db: Session, team_id: int):
    user = current_user(request, db)
    if user is None:
        return None, None, None, RedirectResponse(url=f"/auth/login?next=/teams/{team_id}", status_code=303)
    form = await request.form()
    team = db.get(Team, team_id)
    if team is None or not csrf_valid(request, form.get("csrf_token")) \
            or not action_limiter.allow(client_key(request)):
        return None, None, None, _back(team_id, "error")
    return user, team, form, None


async def _signup(request: Request, db: Session, team_id: int, event_id: int, on: bool):
    user, team, _form, refusal = await _checked(request, db, team_id)
    if refusal is not None:
        return refusal
    event = db.get(Event, event_id)
    if not night_signups.is_member(db, user, team) or not night_signups.can_sign_up(event, team):
        return _back(team_id, "error")
    if on:
        night_signups.sign_up(db, team, event, user)
    else:
        night_signups.withdraw(db, team, event)
    db.commit()
    return _back(team_id, "signed" if on else "withdrawn")


@router.post("/{team_id}/nights/{event_id}/signup")
async def sign_up(request: Request, team_id: int, event_id: int, db: Session = Depends(get_db)):
    return await _signup(request, db, team_id, event_id, True)


@router.post("/{team_id}/nights/{event_id}/withdraw")
async def withdraw(request: Request, team_id: int, event_id: int, db: Session = Depends(get_db)):
    return await _signup(request, db, team_id, event_id, False)


@router.post("/{team_id}/news")
async def team_news(request: Request, team_id: int, background_tasks: BackgroundTasks,
                    db: Session = Depends(get_db)):
    user, team, form, refusal = await _checked(request, db, team_id)
    if refusal is not None:
        return refusal
    if not night_signups.can_lead_team(db, user, team) or not team.league_id:
        return _back(team_id, "error")
    text = night_signups.clean_text(form.get("text"))
    if not text:
        return _back(team_id, "empty")
    news = night_signups.post_team_news(db, team, user, text)
    if news is None:
        return _back(team_id, "limit")
    db.commit()
    background_tasks.add_task(night_signups.push_news_later, news.id)
    return _back(team_id, "sent")
