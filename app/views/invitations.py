"""Invitations by e-mail to the quizmaster and publican roles (#214).

* ``router`` (mounted at ``/invitations``): send, resend and revoke. The forms
  live on the pages that already manage these roles (``/admin/pubs/<id>``,
  ``/admin/leagues/<id>``, ``/quizmaster/venue``); each page builds its panel
  with :func:`invitation_panel`.
* ``accept_router`` (mounted at ``/invite``): the link from the mail. It
  creates the account (or uses the logged-in one) and grants the role in one
  step. Every unusable link gets the same page, so it reveals nothing.
"""
from __future__ import annotations

import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import invitations as inv
from ..db import get_db
from ..i18n import mail_language, request_language, supported_language, translate
from ..language import start_session_language
from ..models import Invitation, League, Pub, User
from ..security import get_password_hash
from ..security_config import safe_next_url
from ..templates_config import templates
from ..utils import mail
from ..utils.rate_limit import RateLimiter

logger = logging.getLogger(__name__)

router = APIRouter()
accept_router = APIRouter()

CSRF_SESSION_KEY = "invite_csrf"
FLASH_SESSION_KEY = "invite_flash"
# The token of the invitation being accepted across a login (never in the login URL).
PENDING_INVITE_KEY = "pending_invite"  # same key as app.views.auth.PENDING_INVITE_KEY
CONTINUE_URL = "/invite/continue"
RETURN_PREFIXES = ("/admin/pubs/", "/admin/leagues/", "/quizmaster/venue", "/quizmaster/setup/")
USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{3,30}$")
PASSWORD_MAX_LENGTH = 128

# Opening and submitting invitation links, per client IP.
accept_limiter = RateLimiter(max_requests=30, window_seconds=300)


def _t(request: Request, message: str, **kwargs) -> str:
    text = translate(message, request_language(request))
    return text % kwargs if kwargs else text


def csrf_token(request: Request) -> str:
    token = request.session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[CSRF_SESSION_KEY] = token
    return token


def _csrf_valid(request: Request, submitted) -> bool:
    expected = request.session.get(CSRF_SESSION_KEY)
    return bool(expected and submitted and hmac.compare_digest(str(expected), str(submitted)))


def _current_user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.is_active is not False else None


def _flash(request: Request, message: str, kind: str = "success", **kwargs) -> None:
    request.session[FLASH_SESSION_KEY] = {"message": _t(request, message, **kwargs), "kind": kind}


def _return_url(value) -> str:
    url = safe_next_url(str(value or ""), "/quizmaster/")
    return url if url.startswith(RETURN_PREFIXES) else "/quizmaster/"


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _int_or_none(value) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def invite_url(token: str) -> str:
    return f"{mail.APP_BASE_URL.rstrip('/')}/invite/{token}"


def invitation_language(db: Session, invitation: Invitation) -> str:
    """The invitee's own preference if they already have an account, else the
    language picked when inviting, else German."""
    if inv.is_link(invitation):
        return supported_language(invitation.language) or "de"
    account = db.query(User).filter(func.lower(User.email) == invitation.email).first()
    return mail_language(account) if account is not None and account.language else \
        (supported_language(invitation.language) or "de")


async def _send_mail(db: Session, invitation: Invitation, token: str, inviter: User,
                     background_tasks: BackgroundTasks) -> None:
    await mail.send_invitation_email(
        email_to=invitation.email,
        invite_url=invite_url(token),
        role=inv.role_label(invitation.role),
        place=inv.place_name(invitation),
        league_wide=inv.is_league_wide(invitation),
        inviter_name=inviter.first_name or inviter.username,
        expires_at=invitation.expires_at,
        background_tasks=background_tasks,
        lang=invitation_language(db, invitation),
    )


# --------------------------------------------------------------------------- #
# Panel on the management pages
# --------------------------------------------------------------------------- #

def invitation_panel(request: Request, db: Session, user: Optional[User], *, return_to: str,
                     league: Optional[League] = None, venue: Optional[str] = None,
                     pub: Optional[Pub] = None) -> Optional[dict]:
    """Context for ``partials/invitations.html``, or None if ``user`` may invite nobody here.

    * pub page: publicans of the pub (admins only);
    * league page: league quizmasters, or quizmasters / publicans of a venue typed in (admins);
    * venue page: quizmasters of the venue (publicans and admins), publicans (admins).
    """
    if user is None:
        return None
    if pub is not None:
        roles = [inv.ROLE_PUB_PUBLICAN] if inv.can_invite(db, user, inv.ROLE_PUB_PUBLICAN, pub_id=pub.id) else []
        rows = inv.open_invitations(db, pub_id=pub.id)
    elif venue:
        roles = [role for role in (inv.ROLE_QUIZMASTER, inv.ROLE_VENUE_PUBLICAN)
                 if inv.can_invite(db, user, role, league.id, venue)]
        rows = inv.open_invitations(db, league_id=league.id, venue=venue,
                                    roles=(inv.ROLE_QUIZMASTER, inv.ROLE_VENUE_PUBLICAN))
    else:
        # League page: a league-wide quizmaster or anyone for a venue typed in (admins only).
        allowed = user.is_admin and inv.can_invite(db, user, inv.ROLE_QUIZMASTER, league.id)
        roles = [inv.ROLE_QUIZMASTER, inv.ROLE_VENUE_PUBLICAN] if allowed else []
        rows = inv.open_invitations(db, league_id=league.id, roles=(inv.ROLE_QUIZMASTER, inv.ROLE_VENUE_PUBLICAN))
    if not roles:
        return None
    at = inv.now()
    pending: List[dict] = []
    for row in rows:
        if not inv.can_manage(db, user, row):
            continue
        pending.append({
            "id": row.id, "email": inv.recipient(row), "is_link": inv.is_link(row), "role": inv.role_label(row.role),
            "place": None if pub is not None or venue else (row.venue or ""),
            "expired": row.expires_at <= at, "expires_at": row.expires_at, "sent_at": row.last_sent_at,
            "send_count": row.send_count or 1,
        })
    return {
        "csrf_token": csrf_token(request),
        "flash": request.session.pop(FLASH_SESSION_KEY, None),
        "roles": roles,
        "league_id": league.id if league is not None else None,
        "venue": venue,
        "pub_id": pub.id if pub is not None else None,
        "ask_venue": pub is None and venue is None,
        "return_to": return_to,
        "pending": pending,
    }


# --------------------------------------------------------------------------- #
# Send, resend, revoke
# --------------------------------------------------------------------------- #

@router.post("")
async def create_invitation(request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    form = await request.form()
    return_to = _return_url(form.get("return_to"))
    user = _current_user(request, db)
    if user is None:
        return _redirect("/auth/login")
    if not _csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your session has expired. Please try again.", "error")
        return _redirect(return_to)
    role = str(form.get("role") or "")
    try:
        sent = inv.invite(
            db, user, str(form.get("email") or "")[:200], role,
            league_id=_int_or_none(form.get("league_id")), venue=str(form.get("venue") or "")[:400],
            pub_id=_int_or_none(form.get("pub_id")),
            can_edit_all_nights=form.get("can_edit_all_nights") == "1",
            can_merge_teams=form.get("can_merge_teams") == "1",
            language=supported_language(form.get("language")) or request_language(request),
        )
        db.commit()
    except inv.InvitationError as error:
        db.rollback()
        _flash(request, error.message, "error")
        return _redirect(return_to)
    await _send_mail(db, sent.invitation, sent.token, user, background_tasks)
    message = "Invitation sent again to %(email)s. The previous link no longer works." if sent.resent \
        else "Invitation sent to %(email)s."
    _flash(request, message, email=sent.invitation.email)
    return _redirect(return_to)


WHATSAPP_TEXT = {
    "de": {
        "venue": "Hi %(name)s! %(inviter)s lädt Dich als %(role)s für %(place)s bei LeagueLedger ein. "
                 "Hier legst Du Dein Konto an (Link gilt einmal, bis %(date)s): %(url)s",
        "league": "Hi %(name)s! %(inviter)s lädt Dich als %(role)s für alle Orte der Liga %(place)s bei LeagueLedger ein. "
                  "Hier legst Du Dein Konto an (Link gilt einmal, bis %(date)s): %(url)s",
    },
    "en": {
        "venue": "Hi %(name)s! %(inviter)s invites you as %(role)s at %(place)s on LeagueLedger. "
                 "Create your account here (the link works once, until %(date)s): %(url)s",
        "league": "Hi %(name)s! %(inviter)s invites you as %(role)s for every venue of the league %(place)s on "
                  "LeagueLedger. Create your account here (the link works once, until %(date)s): %(url)s",
    },
}


def share_text(invitation: Invitation, url: str, inviter: User) -> str:
    """The message to paste into WhatsApp, in the invitation's language."""
    lang = supported_language(invitation.language) or "de"
    key = "league" if inv.is_league_wide(invitation) else "venue"
    return WHATSAPP_TEXT[lang][key] % {
        "name": invitation.label or "", "inviter": inviter.first_name or inviter.username,
        "role": translate(inv.role_label(invitation.role), lang), "place": inv.place_name(invitation),
        "date": invitation.expires_at.strftime("%d.%m.%Y"), "url": url,
    }


def _link_page(request: Request, invitation: Invitation, token: str, inviter: User, return_to: str,
               renewed: bool = False) -> HTMLResponse:
    """The new link, shown once (only its hash is stored), with WhatsApp and copy buttons."""
    url = invite_url(token)
    text = share_text(invitation, url, inviter)
    response = templates.TemplateResponse("invitation_link.html", {
        "request": request, "url": url, "text": text,
        "whatsapp_url": "https://wa.me/?text=" + quote(text, safe=""),
        "label": invitation.label, "role": inv.role_label(invitation.role), "place": inv.place_name(invitation),
        "league_wide": inv.is_league_wide(invitation), "expires_at": invitation.expires_at,
        "return_to": return_to, "renewed": renewed,
    })
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/link")
async def create_link_invitation(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    return_to = _return_url(form.get("return_to"))
    user = _current_user(request, db)
    if user is None:
        return _redirect("/auth/login")
    if not _csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your session has expired. Please try again.", "error")
        return _redirect(return_to)
    try:
        sent = inv.create_link(
            db, user, str(form.get("label") or "")[:300], str(form.get("role") or ""),
            league_id=_int_or_none(form.get("league_id")), venue=str(form.get("venue") or "")[:400],
            pub_id=_int_or_none(form.get("pub_id")),
            can_edit_all_nights=form.get("can_edit_all_nights") == "1",
            can_merge_teams=form.get("can_merge_teams") == "1",
            language=supported_language(form.get("language")) or request_language(request),
        )
        db.commit()
    except inv.InvitationError as error:
        db.rollback()
        _flash(request, error.message, "error")
        return _redirect(return_to)
    return _link_page(request, sent.invitation, sent.token, user, return_to)


def _managed_invitation(request: Request, db: Session, invitation_id: int):
    user = _current_user(request, db)
    invitation = db.get(Invitation, invitation_id)
    if user is None or invitation is None or not inv.can_manage(db, user, invitation):
        return user, None
    return user, invitation


@router.post("/{invitation_id:int}/resend")
async def resend_invitation(request: Request, invitation_id: int, background_tasks: BackgroundTasks,
                            db: Session = Depends(get_db)):
    form = await request.form()
    return_to = _return_url(form.get("return_to"))
    user, invitation = _managed_invitation(request, db, invitation_id)
    if user is None:
        return _redirect("/auth/login")
    if invitation is None:
        _flash(request, "You may not send this invitation.", "error")
        return _redirect(return_to)
    if not _csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your session has expired. Please try again.", "error")
        return _redirect(return_to)
    try:
        token = inv.resend(db, user, invitation)
        db.commit()
    except inv.InvitationError as error:
        db.rollback()
        _flash(request, error.message, "error")
        return _redirect(return_to)
    if inv.is_link(invitation):
        return _link_page(request, invitation, token, user, return_to, renewed=True)
    await _send_mail(db, invitation, token, user, background_tasks)
    _flash(request, "Invitation sent again to %(email)s. The previous link no longer works.", email=invitation.email)
    return _redirect(return_to)


@router.post("/{invitation_id:int}/revoke")
async def revoke_invitation(request: Request, invitation_id: int, db: Session = Depends(get_db)):
    form = await request.form()
    return_to = _return_url(form.get("return_to"))
    user, invitation = _managed_invitation(request, db, invitation_id)
    if user is None:
        return _redirect("/auth/login")
    if invitation is None:
        _flash(request, "You may not send this invitation.", "error")
        return _redirect(return_to)
    if not _csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your session has expired. Please try again.", "error")
        return _redirect(return_to)
    inv.revoke(db, user, invitation)
    db.commit()
    _flash(request, "Invitation to %(email)s revoked.", email=inv.recipient(invitation))
    return _redirect(return_to)


# --------------------------------------------------------------------------- #
# Accept (link from the mail)
# --------------------------------------------------------------------------- #

def _page(request: Request, context: dict, status_code: int = 200) -> HTMLResponse:
    response = templates.TemplateResponse("auth/invitation.html", {"request": request, **context},
                                          status_code=status_code)
    # The token is in the URL: never send it on to other sites, never cache the page.
    # "same-origin" (not "no-referrer") so our own form posts keep a real Origin
    # header; with no-referrer browsers send Origin: null and the CSRF check fails.
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    return response


def _invalid(request: Request) -> HTMLResponse:
    return _page(request, {"state": "invalid"}, status_code=404)


def _invite_context(invitation: Invitation, token: str) -> dict:
    return {
        "token": token,
        "email": invitation.email,
        "is_link": inv.is_link(invitation),
        "role": inv.role_label(invitation.role),
        "place": inv.place_name(invitation),
        "league_wide": inv.is_league_wide(invitation),
        "inviter": (invitation.inviter.first_name or invitation.inviter.username) if invitation.inviter else "",
    }


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _open_page(request: Request, db: Session, invitation: Invitation, token: str) -> HTMLResponse:
    user = _current_user(request, db)
    if user is None:
        # "Log in and accept" goes through the login with only CONTINUE_URL as next.
        request.session[PENDING_INVITE_KEY] = token
    return _page(request, {"state": "open", "user": user, "values": {}, "continue_url": CONTINUE_URL,
                           **_invite_context(invitation, token)})


@accept_router.get("/continue", response_class=HTMLResponse)
async def continue_invitation(request: Request, db: Session = Depends(get_db)):
    """Back from the login: the invitation whose token the session holds."""
    if not accept_limiter.allow(f"ip:{_client_ip(request)}"):
        return _page(request, {"state": "invalid", "error": "Too many attempts. Please wait a few minutes."}, 429)
    token = request.session.get(PENDING_INVITE_KEY)
    invitation = inv.usable_invitation(db, str(token)) if token else None
    if invitation is None:
        request.session.pop(PENDING_INVITE_KEY, None)
        return _invalid(request)
    if _current_user(request, db) is not None:
        request.session.pop(PENDING_INVITE_KEY, None)  # the accept form carries it from here
    return _open_page(request, db, invitation, str(token))


@accept_router.get("/{token}", response_class=HTMLResponse)
async def invitation_page(request: Request, token: str, db: Session = Depends(get_db)):
    if not accept_limiter.allow(f"ip:{_client_ip(request)}"):
        return _page(request, {"state": "invalid", "error": "Too many attempts. Please wait a few minutes."}, 429)
    invitation = inv.usable_invitation(db, token)
    if invitation is None:
        return _invalid(request)
    return _open_page(request, db, invitation, token)


def _log_in(request: Request, user: User) -> None:
    """Same session as a password login (fresh session, no pre-login state)."""
    ui_language = request_language(request)
    request.session.clear()
    start_session_language(request, user, ui_language)
    request.session["user_id"] = user.id
    request.session["username"] = user.username
    request.session["is_authenticated"] = True
    request.session["is_admin"] = bool(user.is_admin)


def _validate_registration(username: str, password: str, confirm: str) -> Optional[str]:
    from .auth import validate_password_strength

    if not USERNAME_PATTERN.match(username):
        return "Usernames have 3 to 30 characters: letters, numbers, underscores and hyphens."
    if len(password) > PASSWORD_MAX_LENGTH:
        return "The password is too long."
    if password != confirm:
        return "Passwords do not match"
    return validate_password_strength(password)


@accept_router.post("/{token}", response_class=HTMLResponse)
async def accept_invitation(request: Request, token: str, background_tasks: BackgroundTasks,
                            db: Session = Depends(get_db)):
    if not accept_limiter.allow(f"ip:{_client_ip(request)}"):
        return _page(request, {"state": "invalid", "error": "Too many attempts. Please wait a few minutes."}, 429)
    invitation = inv.usable_invitation(db, token)
    if invitation is None:
        return _invalid(request)
    form = await request.form()
    context = _invite_context(invitation, token)
    user = _current_user(request, db)

    if user is not None:
        # Logged in: the role goes to this account (whoever got the link decides).
        granted = inv.redeem(db, invitation, user)
        if granted is None:
            db.rollback()
            return _invalid(request)
        db.commit()
        request.session.pop(PENDING_INVITE_KEY, None)
        return _page(request, {"state": "done", "user": user, "granted": granted, **context})

    if inv.is_link(invitation):
        return await _accept_link(request, db, invitation, token, form, context, background_tasks)

    username = " ".join(str(form.get("username") or "").split())[:60]
    password = str(form.get("password") or "")
    confirm = str(form.get("confirm_password") or "")
    values = {"username": username}
    existing = db.query(User).filter(func.lower(User.email) == invitation.email).first()
    if existing is not None and existing.is_active is False:
        return _invalid(request)
    if existing is not None and existing.is_verified:
        # A proven account: the role only after logging in to it, never on the link alone.
        request.session[PENDING_INVITE_KEY] = token
        return _page(request, {"state": "login_required", "continue_url": CONTINUE_URL, **context})

    error = _validate_registration(username, password, confirm)
    if error is None:
        taken = db.query(User.id).filter(func.lower(User.username) == username.lower())
        if existing is not None:
            taken = taken.filter(User.id != existing.id)
        if taken.first():
            error = "Username already taken"
    if error:
        return _page(request, {"state": "open", "user": None, "error": error, "values": values,
                               "continue_url": CONTINUE_URL, **context}, 400)

    if existing is not None:
        # Unverified account with this address: nobody ever proved it, so the
        # link holder is its owner. Whatever whoever pre-registered it set up
        # (password, pending verification / reset links, unproven logins) goes.
        account = existing
        account.username = username
        account.hashed_password = get_password_hash(password)
        account.verification_token = None
        account.verification_token_expires_at = None
        account.reset_token = None
        account.reset_token_expires_at = None
        account.oauth_provider = None
        account.oauth_id = None
        account.additional_oauth_providers = None
        account.is_oauth_user = False
        account.is_verified = True
    else:
        account = User(username=username, email=invitation.email, hashed_password=get_password_hash(password),
                       is_active=True, is_verified=True)
        db.add(account)
    if not account.language:
        account.language = request_language(request)
    try:
        db.flush()
        granted = inv.redeem(db, invitation, account)
        if granted is None:
            db.rollback()
            return _invalid(request)
        db.commit()
    except IntegrityError:
        db.rollback()
        # Somebody registered this address meanwhile: the link no longer creates an account.
        email_taken = existing is None and \
            db.query(User.id).filter(func.lower(User.email) == invitation.email).first() is not None
        if email_taken or inv.usable_invitation(db, token) is None:
            return _invalid(request)
        return _page(request, {"state": "open", "user": None, "error": "Username already taken", "values": values,
                               "continue_url": CONTINUE_URL, **context}, 400)
    _log_in(request, account)
    return _page(request, {"state": "done", "user": account, "granted": granted, **context})


VERIFICATION_TTL = timedelta(hours=24)


async def _accept_link(request: Request, db: Session, invitation: Invitation, token: str, form,
                       context: dict, background_tasks: BackgroundTasks) -> HTMLResponse:
    """Not logged in, link invitation: register a new account with the address typed in.

    The link proves no address. An address that already has an account (verified
    or not) only gets the role after logging in to it, and the new account must
    confirm its address by mail before its next password login.
    """
    username = " ".join(str(form.get("username") or "").split())[:60]
    email = inv.normalize_email(str(form.get("email") or "")[:200])
    password = str(form.get("password") or "")
    confirm = str(form.get("confirm_password") or "")
    values = {"username": username, "email": email}

    def again(error: str) -> HTMLResponse:
        return _page(request, {"state": "open", "user": None, "error": error, "values": values,
                               "continue_url": CONTINUE_URL, **context}, 400)

    if len(email) > inv.EMAIL_MAX_LENGTH or not inv.EMAIL_PATTERN.match(email):
        return again("Please enter a valid e-mail address.")
    if db.query(User.id).filter(func.lower(User.email) == email).first():
        request.session[PENDING_INVITE_KEY] = token
        return _page(request, {"state": "login_required", "continue_url": CONTINUE_URL,
                               **{**context, "email": email}})
    error = _validate_registration(username, password, confirm)
    if error is None and db.query(User.id).filter(func.lower(User.username) == username.lower()).first():
        error = "Username already taken"
    if error:
        return again(error)

    at = datetime.utcnow()
    verification_token = secrets.token_urlsafe(32)
    account = User(username=username, email=email, hashed_password=get_password_hash(password),
                   is_active=True, is_verified=False, verification_token=verification_token,
                   verification_token_expires_at=at + VERIFICATION_TTL, last_verification_email_sent=at,
                   language=request_language(request))
    db.add(account)
    try:
        db.flush()
        granted = inv.redeem(db, invitation, account)
        if granted is None:
            db.rollback()
            return _invalid(request)
        db.commit()
    except IntegrityError:
        db.rollback()
        if inv.usable_invitation(db, token) is None:
            return _invalid(request)
        if db.query(User.id).filter(func.lower(User.email) == email).first():
            request.session[PENDING_INVITE_KEY] = token
            return _page(request, {"state": "login_required", "continue_url": CONTINUE_URL,
                                   **{**context, "email": email}})
        return again("Username already taken")
    try:
        await mail.send_verification_email(email=email, username=username, verification_token=verification_token,
                                           background_tasks=background_tasks, lang=mail_language(account, request))
    except Exception:  # noqa: BLE001 - the account and role exist; the mail can be re-sent from the login page
        logger.exception("Could not send the verification mail after a link invitation")
    _log_in(request, account)
    return _page(request, {"state": "done", "user": account, "granted": granted, "verify_email": email, **context})
