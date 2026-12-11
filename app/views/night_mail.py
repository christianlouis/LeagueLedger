"""Unsubscribe from the mail after the quiz night (#229), without logging in.

``GET /mail/unsubscribe?token=...`` shows a confirmation button (mail
scanners that open links must not unsubscribe anybody), ``POST`` switches the
mail off. The POST is also the RFC 8058 one-click target of the
``List-Unsubscribe`` header: mail providers post ``List-Unsubscribe=One-Click``
to the same URL, server to server and without cookies.

The signed token only identifies the user for this one switch; it never logs
anybody in and shows nothing about the account.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models import User
from ..night_mail import set_opt_in, user_id_from_token
from ..templates_config import templates

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _page(request: Request, db: Session, state: str, token: str = "", status_code: int = 200):
    try:
        user_id = request.session.get("user_id")
    except AssertionError:  # no SessionMiddleware
        user_id = None
    session_user = db.get(User, user_id) if user_id else None
    return templates.TemplateResponse(
        "night_mail/unsubscribe.html",
        {"request": request, "state": state, "token": token, "user": session_user},
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def _user(db: Session, token: Optional[str]) -> Optional[User]:
    user_id = user_id_from_token(token)
    return db.get(User, user_id) if user_id is not None else None


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_page(request: Request, token: str = Query("", max_length=200), db: Session = Depends(get_db)):
    user = _user(db, token)
    if user is None:
        return _page(request, db, "invalid", status_code=400)
    return _page(request, db, "confirm" if user.night_mail_opt_in else "done", token=token)


@router.post("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe(request: Request, token: str = Query("", max_length=200), db: Session = Depends(get_db)):
    if not token:
        form = await request.form()
        token = str(form.get("token") or "")[:200]
    user = _user(db, token)
    if user is None:
        return _page(request, db, "invalid", status_code=400)
    if user.night_mail_opt_in:
        set_opt_in(user, False)
        db.commit()
    return _page(request, db, "done")
