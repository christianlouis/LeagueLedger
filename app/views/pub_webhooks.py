"""Pub webhooks: the publicans' page to manage outbound webhook receivers (#231).

/quizmaster/pubs/<id>/webhooks: add a receiver URL, see and rotate its
signing secret, pause/resume, delete, send a test message and look at the
latest deliveries (with "send again" for failed ones). Admins and the pub's
publicans only (same rule as the showcase). Sending: app/outbound_webhooks.py.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import outbound_webhooks as ow
from ..models import PubWebhook, WebhookDelivery
from ..showcase import can_edit_showcase
from ..templates_config import templates
from .pub_pages import _load, get_db
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

manage_router = APIRouter()  # /quizmaster/pubs

ERRORS = {
    "csrf": "Your form has expired. Please reload the page and try again.",
    "missing_url": "Please enter the address of the receiver.",
    "url_too_long": "The address is too long.",
    "invalid_url": "This is not a valid web address.",
    "https_only": "Only https addresses are allowed.",
    "private_address": "This address points to a private network. Use a public https address.",
    "dns_failed": "The host name of this address could not be found.",
    "too_many": "A pub can have at most %(max)s receivers.",
    "duplicate": "This address is already a receiver.",
}

MESSAGES = {
    "added": "Receiver added. Copy the signing secret into the receiving system.",
    "rotated": "New signing secret created. The old one no longer works.",
    "paused": "Receiver paused.",
    "resumed": "Receiver active again.",
    "deleted": "Receiver deleted.",
    "test_ok": "Test message delivered.",
    "test_failed": "The test message was not accepted. See the list of deliveries below.",
    "retried": "The delivery will be sent again in a moment.",
}

# Tests swap these for fakes; production resolves DNS and sends over the network.
resolver: Optional[ow.Resolver] = None
transport = None


def local_time(value: Optional[datetime]) -> str:
    """Stored UTC time as Berlin time for the page."""
    if value is None:
        return ""
    return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")


def _access(request: Request, db: Session, pub_id: int):
    user = current_user(request, db)
    if not user:
        return None, None, login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_edit_showcase(db, user, pub):
        return user, None, RedirectResponse(url="/quizmaster/", status_code=303)
    return user, pub, None


def _hooks(db: Session, pub):
    return db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id).order_by(PubWebhook.id).all()


def _page(request, db, user, pub, *, url="", error=None, message=None, status_code=200):
    hooks = _hooks(db, pub)
    return templates.TemplateResponse(
        "quizmaster/pub_webhooks.html",
        {"request": request, "user": user, "pub": pub, "hooks": hooks,
         "deliveries": ow.recent_deliveries(db, hooks), "url": url,
         "error": ERRORS.get(error) if error else None, "error_params": {"max": ow.MAX_WEBHOOKS_PER_PUB},
         "message": MESSAGES.get(message or ""), "csrf_token": csrf_token(request),
         "max_hooks": ow.MAX_WEBHOOKS_PER_PUB, "local_time": local_time, "url_max": ow.URL_MAX,
         "event_types": [ow.EVENT_PUBLISHED, ow.EVENT_UPDATED, ow.EVENT_UNPUBLISHED]},
        status_code=status_code,
    )


def _back(pub, msg: str) -> RedirectResponse:
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/webhooks?msg={msg}", status_code=303)


@manage_router.get("/{pub_id}/webhooks", response_class=HTMLResponse)
async def webhooks_page(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _access(request, db, pub_id)
    if redirect:
        return redirect
    return _page(request, db, user, pub, message=request.query_params.get("msg"))


@manage_router.post("/{pub_id}/webhooks", response_class=HTMLResponse)
async def add_webhook(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _access(request, db, pub_id)
    if redirect:
        return redirect
    form = await request.form()
    raw = (form.get("url") or "").strip()[:ow.URL_MAX + 1]
    if not csrf_valid(request, form.get("csrf_token")):
        return _page(request, db, user, pub, url=raw, error="csrf", status_code=403)
    hooks = _hooks(db, pub)
    if len(hooks) >= ow.MAX_WEBHOOKS_PER_PUB:
        return _page(request, db, user, pub, url=raw, error="too_many", status_code=400)
    try:
        url = ow.normalize_url(raw)
        await run_in_threadpool(ow.resolve_public, url, resolver)
    except ow.WebhookUrlError as exc:
        return _page(request, db, user, pub, url=raw, error=str(exc), status_code=400)
    if any(hook.url == url for hook in hooks):
        return _page(request, db, user, pub, url=raw, error="duplicate", status_code=409)
    db.add(PubWebhook(pub_id=pub.id, url=url, secret=ow.new_secret(), is_active=True, created_by=user.id))
    db.commit()
    return _back(pub, "added")


async def _hook_action(request: Request, db: Session, pub_id: int, hook_id: int):
    user, pub, redirect = _access(request, db, pub_id)
    if redirect:
        return None, None, redirect
    form = await request.form()
    hook = db.get(PubWebhook, hook_id)
    if hook is None or hook.pub_id != pub.id:
        return None, None, RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/webhooks", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return None, None, _page(request, db, user, pub, error="csrf", status_code=403)
    return pub, hook, None


@manage_router.post("/{pub_id}/webhooks/{hook_id}/rotate")
async def rotate_secret(request: Request, pub_id: int, hook_id: int, db: Session = Depends(get_db)):
    pub, hook, response = await _hook_action(request, db, pub_id, hook_id)
    if response:
        return response
    hook.secret = ow.new_secret()
    db.commit()
    return _back(pub, "rotated")


@manage_router.post("/{pub_id}/webhooks/{hook_id}/toggle")
async def toggle_webhook(request: Request, pub_id: int, hook_id: int, db: Session = Depends(get_db)):
    pub, hook, response = await _hook_action(request, db, pub_id, hook_id)
    if response:
        return response
    hook.is_active = not hook.is_active
    db.commit()
    return _back(pub, "resumed" if hook.is_active else "paused")


@manage_router.post("/{pub_id}/webhooks/{hook_id}/delete")
async def delete_webhook(request: Request, pub_id: int, hook_id: int, db: Session = Depends(get_db)):
    pub, hook, response = await _hook_action(request, db, pub_id, hook_id)
    if response:
        return response
    db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == hook.id).delete(synchronize_session=False)
    db.delete(hook)
    db.commit()
    return _back(pub, "deleted")


@manage_router.post("/{pub_id}/webhooks/{hook_id}/test")
async def test_webhook(request: Request, pub_id: int, hook_id: int, db: Session = Depends(get_db)):
    pub, hook, response = await _hook_action(request, db, pub_id, hook_id)
    if response:
        return response
    delivery = ow.queue_ping(db, hook)
    db.commit()
    ok = await run_in_threadpool(ow.send_now, db, delivery, resolver=resolver, transport=transport)
    return _back(pub, "test_ok" if ok else "test_failed")


@manage_router.post("/{pub_id}/webhooks/deliveries/{delivery_id}/retry")
async def retry_delivery(request: Request, pub_id: int, delivery_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _access(request, db, pub_id)
    if redirect:
        return redirect
    form = await request.form()
    delivery = db.get(WebhookDelivery, delivery_id)
    if delivery is None or delivery.webhook is None or delivery.webhook.pub_id != pub.id:
        return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/webhooks", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return _page(request, db, user, pub, error="csrf", status_code=403)
    if delivery.status == ow.STATUS_FAILED:
        ow.retry(db, delivery)
    return _back(pub, "retried")
