#!/usr/bin/env python3
"""A pub's outgoing results webhook (#231), for its publicans, quizmasters and admins.

* ``GET  /quizmaster/pubs/{pub_id}/webhook`` - receiver URL, state, delivery log.
* ``POST /quizmaster/pubs/{pub_id}/webhook`` - save the URL (first save creates the
  secret and shows it once).
* ``POST .../webhook/secret`` - new secret (shown once; the old one stops working).
* ``POST .../webhook/test`` - send a signed "ping" right away and show the result.
* ``POST .../webhook/toggle`` - pause or resume deliveries.
* ``POST .../webhook/delete`` - remove the receiver and its log.

Every POST needs the form CSRF token of the quizmaster area.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import outgoing_webhooks as hooks
from ..db import SessionLocal
from ..models import Event, Pub, PubWebhook, WebhookDelivery
from ..showcase import can_post_for_pub
from ..templates_config import templates
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()

LOG_ROWS = 30
ERRORS = {
    "csrf": "Your session has expired. Please try again.",
    "missing_url": "Please enter the address of your receiver.",
    "url_too_long": "The address is too long.",
    "https_required": "The address must start with https://.",
    "credentials_in_url": "Please do not put a user name or password into the address.",
    "invalid_url": "This is not a valid web address.",
    "private_address": "This address points into a private or internal network. Please use a public HTTPS address.",
    "unresolvable_host": "This host name could not be found.",
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _pub_for(request: Request, db: Session, pub_id: int):
    user = current_user(request, db)
    if user is None:
        return None, None, login_redirect(request)
    pub = db.get(Pub, pub_id)
    if pub is None or not pub.is_active or not can_post_for_pub(db, user, pub):
        return user, None, RedirectResponse("/quizmaster/pubs", status_code=303)
    return user, pub, None


def _page(request: Request, db: Session, pub: Pub, secret: Optional[str] = None, error: Optional[str] = None,
          notice: Optional[str] = None, test: Optional[WebhookDelivery] = None, status_code: int = 200,
          url: Optional[str] = None):
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    deliveries = []
    nights = {}
    if hook is not None:
        deliveries = (db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == hook.id)
                      .order_by(WebhookDelivery.id.desc()).limit(LOG_ROWS).all())
        event_ids = {row.event_id for row in deliveries if row.event_id}
        if event_ids:
            nights = {event.id: event for event in db.query(Event).filter(Event.id.in_(event_ids))}
    response = templates.TemplateResponse("quizmaster/pub_webhook.html", {
        "request": request,
        "pub": pub,
        "hook": hook,
        "url": url if url is not None else (hook.url if hook else ""),
        "deliveries": deliveries,
        "nights": nights,
        "secret": secret,
        "error": ERRORS.get(error, error) if error else None,
        "notice": notice,
        "test": test,
        "csrf_token": csrf_token(request),
        "signature_header": hooks.SIGNATURE_HEADER,
        "timestamp_header": hooks.TIMESTAMP_HEADER,
    }, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/{pub_id}/webhook", response_class=HTMLResponse)
async def webhook_page(request: Request, pub_id: int, db: Session = Depends(get_db)):
    _user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    return _page(request, db, pub)


async def _checked_form(request: Request):
    form = await request.form()
    return form, csrf_valid(request, form.get("csrf_token"))


@router.post("/{pub_id}/webhook", response_class=HTMLResponse)
async def webhook_save(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    form, ok = await _checked_form(request)
    raw = (form.get("url") or "").strip()
    if not ok:
        return _page(request, db, pub, error="csrf", status_code=403, url=raw)
    try:
        url = hooks.validate_url(raw)
        await run_in_threadpool(hooks.public_addresses, url)
    except hooks.WebhookError as exc:
        return _page(request, db, pub, error=str(exc), status_code=400, url=raw)
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    secret = None
    if hook is None:
        hook = PubWebhook(pub_id=pub.id, url=url, secret_salt=hooks.new_salt(), is_active=True,
                          created_by=user.id, secret_rotated_at=hooks.utcnow())
        db.add(hook)
        db.flush()
        secret = hooks.webhook_secret(hook)
    else:
        hook.url = url
    db.commit()
    return _page(request, db, pub, secret=secret, notice="saved")


@router.post("/{pub_id}/webhook/secret", response_class=HTMLResponse)
async def webhook_new_secret(request: Request, pub_id: int, db: Session = Depends(get_db)):
    _user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    _form, ok = await _checked_form(request)
    if not ok:
        return _page(request, db, pub, error="csrf", status_code=403)
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    if hook is None:
        return RedirectResponse(f"/quizmaster/pubs/{pub.id}/webhook", status_code=303)
    hook.secret_salt = hooks.new_salt()
    hook.secret_rotated_at = hooks.utcnow()
    db.commit()
    return _page(request, db, pub, secret=hooks.webhook_secret(hook), notice="secret")


@router.post("/{pub_id}/webhook/test", response_class=HTMLResponse)
async def webhook_test(request: Request, pub_id: int, db: Session = Depends(get_db)):
    _user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    _form, ok = await _checked_form(request)
    if not ok:
        return _page(request, db, pub, error="csrf", status_code=403)
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    if hook is None or not hook.is_active:
        return RedirectResponse(f"/quizmaster/pubs/{pub.id}/webhook", status_code=303)
    delivery = hooks.queue_ping(db, hook)
    db.commit()
    db.info.pop(hooks.PENDING_KEY, None)
    delivery_id = delivery.id
    result = await run_in_threadpool(hooks.deliver, db, delivery_id)
    return _page(request, db, pub, test=result or db.get(WebhookDelivery, delivery_id))


@router.post("/{pub_id}/webhook/toggle")
async def webhook_toggle(request: Request, pub_id: int, db: Session = Depends(get_db)):
    _user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    _form, ok = await _checked_form(request)
    if not ok:
        return _page(request, db, pub, error="csrf", status_code=403)
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    if hook is not None:
        hook.is_active = not hook.is_active
        db.commit()
    return RedirectResponse(f"/quizmaster/pubs/{pub.id}/webhook", status_code=303)


@router.post("/{pub_id}/webhook/delete")
async def webhook_delete(request: Request, pub_id: int, db: Session = Depends(get_db)):
    _user, pub, redirect = _pub_for(request, db, pub_id)
    if redirect is not None:
        return redirect
    _form, ok = await _checked_form(request)
    if not ok:
        return _page(request, db, pub, error="csrf", status_code=403)
    hook = db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).first()
    if hook is not None:
        db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == hook.id).delete(synchronize_session=False)
        db.delete(hook)
        db.commit()
    return RedirectResponse(f"/quizmaster/pubs/{pub.id}/webhook", status_code=303)
