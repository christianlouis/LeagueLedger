"""The user's language choice: session, stored preference, login.

Precedence (see ``app.i18n.get_locale_from_request``): ``?lang=`` > session >
the logged-in user's ``users.language`` > Accept-Language > German.
"""
import logging
from typing import Optional

from starlette.requests import Request

from .db import SessionLocal
from .i18n import SESSION_LANGUAGE_KEY, request_language, supported_language, user_language
from .models import User

logger = logging.getLogger(__name__)

# ``?lang=`` on these only changes that one response (image, feed, widget,
# JSON); it does not switch the visitor's UI language or profile.
_NO_SWITCH_PREFIXES = ("/static/", "/api/", "/embed/", "/integrations/")
_NO_SWITCH_SUFFIXES = (".png", ".ics", ".json", ".svg", ".zip")


def is_ui_switch(request: Request) -> bool:
    path = request.url.path
    return request.method in ("GET", "HEAD") and not path.startswith(_NO_SWITCH_PREFIXES) \
        and not path.endswith(_NO_SWITCH_SUFFIXES)


def persist_language(user_id: int, lang: str) -> None:
    """Store ``lang`` as the user's preference (own DB session, used by middleware)."""
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == user_id).update({User.language: lang}, synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not store the language preference of user %s", user_id)
    finally:
        db.close()


def apply_language_switch(request: Request) -> Optional[str]:
    """``?lang=de|en`` on a page: remember it in the session and, for a
    logged-in user, as their preference. Returns the language switched to."""
    lang = supported_language(request.query_params.get("lang"))
    if lang is None or not is_ui_switch(request):
        return None
    request.session[SESSION_LANGUAGE_KEY] = lang
    user = request.scope.get("user")
    if getattr(user, "is_authenticated", False) and getattr(user, "id", None) and user_language(user) != lang:
        persist_language(user.id, lang)
        user.language = lang  # detached copy used by templates in this request
    return lang


def start_session_language(request: Request, user: User, ui_language: Optional[str]) -> None:
    """Call right after a login reset the session.

    A stored preference becomes the session language. Without one, the
    language the visitor used before logging in (``ui_language``, read before
    the reset) is kept and stored on the account. The caller commits.
    """
    lang = user_language(user)
    if lang is None:
        lang = supported_language(ui_language) or request_language(request)
        user.language = lang
    request.session[SESSION_LANGUAGE_KEY] = lang


def set_user_language(request: Request, user: User, lang: str) -> bool:
    """Profile form: store ``lang`` on the account and switch the session. The caller commits."""
    lang = supported_language(lang)
    if lang is None:
        return False
    user.language = lang
    request.session[SESSION_LANGUAGE_KEY] = lang
    return True
