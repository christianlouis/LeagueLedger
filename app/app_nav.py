"""Navigation for the installed app (PWA in standalone mode).

An installed web app has no browser bar: no back arrow, no reload, no address
field. Every page therefore gets, only in standalone mode (see
``partials/app_bar.html`` and ``static/js/app-nav.js``):

* a top bar with "Back" and "Reload",
* a tab bar at the bottom: Start, Table, Scan, Team, and for quizmasters and
  publicans their workplace ("Quizmaster"), plus "More" for everything else.

The tabs stay the same for everybody, so a quizmaster who also plays finds the
player tabs where every player has them, plus one tab for the work.

``app_back_url()`` is the page to go to when there is no in-app history to go
back to (the app was opened from a push notification or a link): the logical
parent of the page, never a dead end.
"""
from __future__ import annotations

import re
from typing import Optional

from jinja2 import pass_context

from .db import SessionLocal
from .models import TeamMembership
from .templates_config import _current_tenant, _gettext, _tenant_home_url, templates


def _path(context) -> str:
    request = context.get("request")
    if request is None:
        return "/"
    return request.url.path or "/"


def _user(context):
    """The signed-in user, or None (some views pass Starlette's UnauthenticatedUser)."""
    user = context.get("user")
    if user is None or getattr(user, "id", None) is None:
        return None
    return user


def _my_team_id(user_id: Optional[int]) -> Optional[int]:
    """The team the user plays in (captain first), for the "Team" tab."""
    if not user_id:
        return None
    db = SessionLocal()
    try:
        row = (
            db.query(TeamMembership.team_id)
            .filter(TeamMembership.user_id == user_id)
            .order_by(TeamMembership.is_captain.desc(), TeamMembership.id)
            .first()
        )
        return row[0] if row else None
    except Exception:
        return None
    finally:
        db.close()


def _cached(context, name: str, compute):
    """One lookup per request: the tab bar, the "More" sheet and the root check share it."""
    state = getattr(context.get("request"), "state", None)
    key = f"_app_nav_{name}"
    if state is not None and hasattr(state, key):
        return getattr(state, key)
    value = compute()
    if state is not None:
        setattr(state, key, value)
    return value


def _team_id(context) -> Optional[int]:
    user = _user(context)
    if user is None:
        return None
    lookup = templates.env.globals.get("app_my_team_id", _my_team_id)
    return _cached(context, "team", lambda: lookup(user.id))


def _is_staff(context) -> bool:
    user = _user(context)
    if user is None:
        return False
    is_quizmaster = templates.env.globals.get("is_quizmaster")
    return _cached(context, "staff", lambda: bool(is_quizmaster and is_quizmaster(user.id)))


def _qr_on(context) -> bool:
    """No Scan tab in the bubble of a pub that switched QR features off."""
    theme = _current_tenant(context)
    return theme is None or bool(getattr(theme, "qr_enabled", True))


def _start_url(context) -> str:
    return "/dashboard/" if _user(context) else _tenant_home_url(context)


def _table_url(context) -> str:
    theme = _current_tenant(context)
    if theme is not None and theme.table_url:
        return theme.table_url
    return "/leaderboard/"


def _norm(path: str) -> str:
    return path if path.endswith("/") else path + "/"


@pass_context
def app_tabs(context) -> list[dict]:
    """The bottom tab bar: one dict per tab with href, label, icon and active flag."""
    gettext = lambda message: _gettext(context, message)  # noqa: E731
    user = _user(context)
    path = _norm(_path(context))
    team_id = _team_id(context)
    staff = _is_staff(context)

    table = _table_url(context)
    team_href = f"/teams/{team_id}" if team_id else "/teams/"
    tabs = [
        {"key": "start", "href": _start_url(context), "label": gettext("Overview"), "icon": "fa-house",
         "prefixes": ("/dashboard/",) if user else (_norm(_tenant_home_url(context)),)},
        {"key": "table", "href": table, "label": gettext("Table"), "icon": "fa-trophy",
         "prefixes": ("/leaderboard/", "/leagues/")},
    ]
    if _qr_on(context):
        tabs.append({"key": "scan", "href": "/dashboard/scan", "label": gettext("Scan"), "icon": "fa-qrcode",
                     "prefixes": ("/dashboard/scan/", "/redeem/", "/checkin/")})
    tabs += [
        {"key": "team", "href": team_href, "label": gettext("My team") if team_id else gettext("Teams"), "icon": "fa-users",
         "prefixes": ("/teams/",)},
    ]
    if staff:
        tabs.append({"key": "staff", "href": "/quizmaster/", "label": gettext("Quizmaster"),
                     "icon": "fa-clipboard-list", "prefixes": ("/quizmaster/", "/admin/", "/qr/")})
    active_key = None
    best = -1
    for tab in tabs:
        for prefix in tab["prefixes"]:
            if path.startswith(prefix) and len(prefix) > best:
                # "/" (the tenant-less home) only matches itself
                if prefix == "/" and path != "/":
                    continue
                active_key, best = tab["key"], len(prefix)
    for tab in tabs:
        tab["active"] = tab["key"] == active_key
        tab.pop("prefixes")
    return tabs


# (pattern, parent) - the first match wins. Parents with \1 take the group.
_PARENTS = (
    (r"^/teams/(\d+)/.+", r"/teams/\1"),
    (r"^/teams/.+", "/teams/"),
    (r"^/leaderboard/nights/(\d+)/.+", r"/leaderboard/nights/\1"),
    (r"^/leagues/([^/]+)/.+", r"/leagues/\1"),
    (r"^/quizmaster/pubs/(\d+)/.+", "/quizmaster/pubs"),
    (r"^/quizmaster/.+", "/quizmaster/"),
    (r"^/api-keys.*", "/quizmaster/"),
    (r"^/admin/([a-z_]+)/.+", r"/admin/\1"),
    (r"^/admin/.+", "/admin/"),
    (r"^/qr/.+", "/qr/"),
    (r"^/auth/profile/?$", "/dashboard/"),
    (r"^/auth/.+", "/auth/profile"),
    (r"^/pubs/([^/]+)/.+", r"/pubs/\1"),
    (r"^/mcp/.+", "/auth/profile"),
)


@pass_context
def app_back_url(context) -> str:
    """Where "Back" goes when the app has no history to go back to."""
    path = _path(context)
    user = _user(context)
    for pattern, parent in _PARENTS:
        match = re.match(pattern, path)
        if match:
            target = match.expand(parent)
            if target.startswith("/auth/") and user is None:
                break
            return target
    if path.startswith("/leaderboard/nights/") or path.startswith("/leagues/"):
        return _table_url(context)
    return _start_url(context)


@pass_context
def app_is_tab_root(context) -> bool:
    """True on the pages the tabs open: there is nothing to go back to."""
    path = _norm(_path(context))
    roots = {_norm(tab["href"].split("?")[0]) for tab in app_tabs(context)}
    roots.add(_norm(_tenant_home_url(context)))
    roots.add("/")
    return path in roots


@pass_context
def app_is_staff(context) -> bool:
    return _is_staff(context)


templates.env.globals["app_my_team_id"] = _my_team_id
templates.env.globals["app_is_staff"] = app_is_staff
templates.env.globals["app_tabs"] = app_tabs
templates.env.globals["app_back_url"] = app_back_url
templates.env.globals["app_is_tab_root"] = app_is_tab_root
