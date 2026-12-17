#!/usr/bin/env python3
from fastapi.templating import Jinja2Templates
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from starlette.templating import _TemplateResponse
from datetime import datetime
from functools import lru_cache
import hashlib
from typing import Any

from jinja2 import pass_context

from .i18n import request_language, translate
from .security_headers import get_csp_nonce

BASE_DIR = Path(__file__).resolve().parent

# Create a Jinja2 Environment with the 'jinja2.ext.do' extension
class MyJinjaTemplates(Jinja2Templates):
    def __init__(self, directory: str, **kwargs: Any):
        super().__init__(directory=directory, **kwargs)
        self.env.add_extension('jinja2.ext.do')
        self.env.globals['now'] = datetime.now  # Add 'now' function

    def TemplateResponse(self, *args: Any, **kwargs: Any) -> _TemplateResponse:
        """Support existing pre-Starlette 0.29 TemplateResponse calls."""
        if args and isinstance(args[0], str):
            name = args[0]
            context = args[1] if len(args) > 1 else kwargs.pop("context", {})
            request = context.get("request") if isinstance(context, dict) else None
            if request is None:
                raise ValueError("TemplateResponse context must include request")
            _default_user(request, context)
            return super().TemplateResponse(request, name, context, *args[2:], **kwargs)

        if len(args) > 2 and isinstance(args[2], dict):
            _default_user(args[0], args[2])
        elif isinstance(kwargs.get("context"), dict):
            _default_user(kwargs.get("request") or (args[0] if args else None), kwargs["context"])
        return super().TemplateResponse(*args, **kwargs)


def _default_user(request: Any, context: dict) -> None:
    """Give the page the logged-in user unless the view chose one itself.

    The navigation and the footer read ``user`` from the context. Views that
    forgot to pass it showed "Sign in" to people who were signed in. A view
    that passes ``user`` explicitly, also ``None`` (offline copies, the
    register step of an invitation), keeps its choice.
    """
    if "user" in context or request is None:
        return
    user = getattr(getattr(request, "state", None), "user", None)
    try:
        session_user_id = request.session.get("user_id")
    except (AssertionError, AttributeError):  # no SessionMiddleware
        session_user_id = None
    # The view may have signed the user out (logout, account deleted) after the
    # middleware loaded them: only a user the session still names counts.
    signed_in = user is not None and session_user_id is not None and session_user_id == getattr(user, "id", None)
    context["user"] = user if signed_in else None

# Create templates object that can be imported elsewhere
templates = MyJinjaTemplates(directory=str(BASE_DIR / "templates"))

# Register a context processor to add current_user to all templates
templates.env.globals["get_current_user"] = lambda: None  # Will be overridden at runtime
templates.env.globals["current_user"] = None


@pass_context
def _gettext(context, message: str, **kwargs: Any) -> str:
    """``{{ _("Text") }}`` in templates, translated via app/i18n/locales/*.po."""
    if not isinstance(message, str):
        return message
    request = context.get("request")
    lang = request_language(request) if request is not None else "de"
    text = translate(message, lang)
    return text % kwargs if kwargs else text


templates.env.globals["_"] = _gettext


@pass_context
def _current_language(context) -> str:
    """Active UI language (``de``/``en``) for ``<html lang>`` and the switcher."""
    request = context.get("request")
    return request_language(request) if request is not None else "de"


templates.env.globals["current_language"] = _current_language


@pass_context
def _csp_nonce(context) -> str:
    """Per-request nonce for inline ``<script>``/``<style>`` blocks (see app/security_headers.py)."""
    return get_csp_nonce(context.get("request"))


templates.env.globals["csp_nonce"] = _csp_nonce


@lru_cache(maxsize=64)
def _static_hash(path: str) -> str:
    try:
        data = (BASE_DIR / "static" / path).read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()[:10]


@pass_context
def _static_url(context, path: str) -> str:
    """``url_for('static')`` plus a content hash, so CDN/browser caches
    (Cloudflare keeps /static for hours) pick up a new file right after a deploy."""
    url = str(context["request"].url_for("static", path=path))
    digest = _static_hash(path)
    return f"{url}?v={digest}" if digest else url


templates.env.globals["static_url"] = _static_url


@pass_context
def _current_tenant(context):
    """The pub whose look this page wears (app/tenant.py), or ``None`` for plain LeagueLedger."""
    request = context.get("request")
    state = getattr(request, "state", None) if request is not None else None
    return getattr(state, "tenant", None) if state is not None else None


templates.env.globals["current_tenant"] = _current_tenant


@pass_context
def _qr_enabled(context) -> bool:
    """QR features on this page: off in the bubble of a pub that switched them off."""
    theme = _current_tenant(context)
    return theme is None or bool(getattr(theme, "qr_enabled", True))


templates.env.globals["qr_enabled"] = _qr_enabled


@pass_context
def _brand_name(context) -> str:
    """What the player sees as the app's name: the pub's app name, else LeagueLedger."""
    theme = _current_tenant(context)
    return theme.app_name if theme is not None else "LeagueLedger"


templates.env.globals["brand_name"] = _brand_name


def _on_pub_domain(request) -> bool:
    state = getattr(request, "state", None)
    return bool(getattr(state, "pub_domain_slug", None)) if state is not None else False


@pass_context
def _tenant_home_url(context) -> str:
    """Start page of the bubble: the pub's showcase ("/" on its own domain)."""
    request = context.get("request")
    theme = _current_tenant(context)
    if theme is None:
        return "/"
    return "/" if _on_pub_domain(request) else theme.home_url


templates.env.globals["tenant_home_url"] = _tenant_home_url


@pass_context
def _leagueledger_url(context) -> str:
    """The "powered by" link: plain LeagueLedger, leaving the pub's bubble for this session."""
    request = context.get("request")
    if _on_pub_domain(request):
        from .custom_domains import canonical_base
        return canonical_base().rstrip("/") + "/?all=1"
    return "/?all=1"


templates.env.globals["leagueledger_url"] = _leagueledger_url


@pass_context
def _nav_links(context):
    """Main navigation. Inside a pub's bubble every link stays in that pub's world."""
    theme = _current_tenant(context)
    gettext = lambda message: _gettext(context, message)  # noqa: E731
    if theme is None:
        return [("/", gettext("Home")), ("/teams", gettext("Teams")),
                ("/leaderboard", gettext("Leaderboard")), ("/dashboard/scan", gettext("Scan QR Code"))]
    links = [(_tenant_home_url(context), gettext("Home"))]
    if theme.table_url:
        links.append((theme.table_url, gettext("League table")))
    links.append(("/teams", gettext("Teams")))
    links.append(("/dashboard/scan", gettext("Scan QR Code")))
    return links


templates.env.globals["nav_links"] = _nav_links


def _local_time(value) -> str:
    """A stored UTC timestamp as the pub's wall-clock time, e.g. "13.12.2026 15:12"."""
    if value is None:
        return ""
    from .localtime import from_utc

    return from_utc(value).strftime("%d.%m.%Y %H:%M")


templates.env.globals["local_time"] = _local_time


def _current_year() -> int:
    """The year for the footer, at the pub's clock."""
    from .localtime import local_today

    return local_today().year


templates.env.globals["current_year"] = _current_year


# Installed-app navigation helpers (app_tabs, app_back_url, ...). Imported last:
# app_nav uses the helpers above, and every app that renders base.html needs them.
from . import app_nav  # noqa: E402,F401
