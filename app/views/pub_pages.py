#!/usr/bin/env python3
"""Pub showcase (public) and the pub's social media kit (publicans, quizmasters).

Public, anonymous, read-only:

* ``GET /pubs/{slug}`` - the shop window of the pub's quiz: next dates (time,
  place, quizmaster), latest winners, league table, Instagram/Facebook.
* ``GET /pubs/{slug}/logo.png`` - the pub's logo (venue brand).
* ``GET /pubs/{slug}/next-{square|story}.png`` - announcement image of the
  next planned night (``?event=<id>`` for a later one).

For the pub's people (``/quizmaster/pubs``):

* ``GET/POST /quizmaster/pubs/{id}/edit`` - edit the showcase (publicans, admins;
  the own domain only admins).
* ``POST /quizmaster/pubs/{id}/news`` and ``.../news/{news_id}/delete`` - the
  showcase's news section (publicans, admins).
* ``GET /quizmaster/pubs/{id}/social`` - ready-made posts: winners image +
  text, announcement image + text (publicans and the pub's quizmasters).
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import admin_audit, custom_domains, tenant
from ..bookings import effective_mode
from ..db import SessionLocal
from ..i18n import request_language
from ..league_tables import build_tables, standings_window
from ..models import Event, Pub, PubNews
from ..night_report import night_rows, venue_brand
from ..quiz_results import normalize_venue
from ..seasons import STAGE_FULL
from ..share_image import (
    DEFAULT_ACCENT,
    DEFAULT_BACKGROUND,
    FORMATS,
    AnnouncementCard,
    Brand,
    render_announcement,
    valid_color,
)
from ..showcase import (
    ADDRESS_MAX,
    DESCRIPTION_MAX,
    HASHTAGS_MAX,
    MAX_FEED_POSTS,
    NEWS_BODY_MAX,
    NEWS_TITLE_MAX,
    TAGLINE_MAX,
    WEEKDAYS,
    ShowcaseError,
    active_news,
    announcement_caption,
    can_edit_showcase,
    can_post_for_pub,
    date_label,
    facebook_page_embed,
    feed_posts,
    has_time,
    house_league,
    instagram_handle,
    instagram_profile_embed,
    local_today,
    manageable_pubs,
    normalize_domain,
    normalize_facebook,
    normalize_instagram,
    parse_feed_posts,
    parse_news,
    recent_pub_nights,
    time_label,
    upcoming_pub_nights,
    winners_caption,
    winners_of,
)
from ..templates_config import templates
from .leagues import league_brand
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()
manage_router = APIRouter()
embed_router = APIRouter()

TABLE_ROWS = 10

ERRORS = {
    "csrf": "Your form has expired. Please reload the page and try again.",
    "invalid_instagram": "Please enter an Instagram profile, e.g. @irishroverhamburg or its link.",
    "invalid_facebook": "Please enter the link to a Facebook page.",
    "invalid_url": "Please enter a valid link.",
    "url_too_long": "That link is too long.",
    "invalid_post": "Please paste links to single Instagram or Facebook posts only, one per line.",
    "too_many_posts": "At most %(max)s posts.",
    "invalid_domain": "Please enter a subdomain like quiz.your-pub.de (no https://, no path).",
    "domain_taken": "This domain already belongs to another pub.",
    "news_title_missing": "Please give the news a title.",
    "news_title_too_long": "The title is too long.",
    "news_body_too_long": "The text is too long.",
    "invalid_news_date": "Please check the dates: the end cannot be before the start.",
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def pub_by_slug(db: Session, slug: str) -> Optional[Pub]:
    return db.query(Pub).filter(Pub.slug == slug.lower(), Pub.is_active == True).first()  # noqa: E712


def pub_brand(db: Session, pub: Pub):
    league = house_league(pub)
    if league is None:
        return None
    return venue_brand(db, league.id, pub.name) or league_brand(db, league)


def pub_url(request: Request, pub: Pub) -> str:
    """Public address of the showcase: the pub's own domain when it is live, else /pubs/<slug>."""
    if pub.custom_domain and pub.custom_domain_verified and custom_domains.enabled():
        return f"https://{pub.custom_domain}/"
    return f"{str(request.base_url).rstrip('/')}/pubs/{pub.slug}"


def _short_host(url: str) -> str:
    from urllib.parse import urlparse
    parsed = urlparse(url)
    return (parsed.hostname or "") + (parsed.path.rstrip("/") if parsed.path not in ("", "/") else "")


def _lang(request: Request) -> str:
    explicit = request.query_params.get("lang")
    return "en" if (explicit or request_language(request)) == "en" else "de"


# --------------------------------------------------------------------------- #
# Public showcase
# --------------------------------------------------------------------------- #

LEAD_LANGUAGES = ("de", "en")


def use_lead_language(request: Request, pub: Pub) -> None:
    """The pub's pages speak its lead language unless the visitor chose one (quizarium#184)."""
    request.state.lead_language = pub.lead_language if pub.lead_language in LEAD_LANGUAGES else "de"


def _showcase_context(request: Request, db: Session, pub: Pub, *, user, on_own_domain: bool) -> dict:
    use_lead_language(request, pub)
    theme = tenant.directory.by_slug(pub.slug)
    league = house_league(pub)
    brand = pub_brand(db, pub)
    teams, season = [], None
    if league is not None:
        window = standings_window(db, league, "season", None, STAGE_FULL)
        teams = build_tables(db, league, window, include_players=False)["teams"][:TABLE_ROWS]
        season = window.season
    upcoming = upcoming_pub_nights(db, pub)
    recent = recent_pub_nights(db, pub)
    lang = request_language(request)
    base = str(request.base_url).rstrip("/")
    og_image = None
    if upcoming:
        og_image = f"{base}/pubs/{pub.slug}/next-square.png?event={upcoming[0].id}&lang={lang}"
    elif recent:
        og_image = f"{base}/leaderboard/nights/{recent[0].id}/share-square.png?lang={lang}"
    return {
        "request": request,
        "user": user,
        "pub": pub,
        "league": league,
        "season": season,
        "teams": teams,
        "upcoming": upcoming,
        "recent": recent,
        "winners": {event.id: ", ".join(winners_of(event)) for event in recent},
        "posts": feed_posts(pub),
        "facebook_page": facebook_page_embed(pub),
        "instagram_profile": instagram_profile_embed(pub),
        "news": active_news(pub, local_today()),
        "instagram_handle": instagram_handle(pub.instagram_url),
        # The app-wide look (white label) wins over the share-image colours.
        "brand_bg": (tenant.to_hex(theme.palette.forest) if theme is not None and pub.theme_primary
                     else (brand and valid_color(brand.background_color)) or DEFAULT_BACKGROUND),
        "brand_accent": (tenant.to_hex(theme.palette.gold) if theme is not None and pub.theme_accent
                         else (brand and valid_color(brand.accent_color)) or DEFAULT_ACCENT),
        "has_logo": brand is not None and brand.logo_png is not None,
        "page_url": pub_url(request, pub),
        "og_image": og_image,
        "date_label": lambda event: date_label(event, lang),
        "time_label": lambda event: time_label(event, lang),
        "on_own_domain": on_own_domain,
        "can_edit": can_edit_showcase(db, user, pub),
        "main_url": custom_domains.canonical_base(),
        "booking_mode": effective_mode(pub),
        # Booking forms need the session, which lives on the main address.
        "book_base": custom_domains.canonical_base().rstrip("/") if on_own_domain else "",
        "embed": False,
        "show_hero": True,
        "show_social": True,
    }


@router.get("/{slug}", response_class=HTMLResponse)
def pub_page(request: Request, slug: str, db: Session = Depends(get_db)):
    pub = pub_by_slug(db, slug)
    if pub is None:
        return Response(status_code=404)
    on_own_domain = getattr(request.state, "pub_domain_slug", None) == pub.slug
    # On the pub's own domain nobody is logged in (sessions live on the main address).
    user = None if on_own_domain or "session" not in request.scope else current_user(request, db)
    tenant.enter(request, pub, db=db, user=user)
    return templates.TemplateResponse("pub.html", _showcase_context(request, db, pub, user=user,
                                                                    on_own_domain=on_own_domain))


@embed_router.get("/embed/pubs/{slug}", response_class=HTMLResponse)
def pub_embed(request: Request, slug: str, hero: bool = True, social: bool = False,
              db: Session = Depends(get_db)):
    """The showcase for an <iframe> on the pub's own website (WordPress plugin, any CMS).

    Anonymous (no session is read, so no edit links), framable by any site via the
    /embed/ prefix (app/security_headers.py), links open in a new tab. ``hero=0`` drops
    the pub's header (the pub's site has its own), ``social=1`` adds the Instagram/
    Facebook block (off by default: the pub's site usually shows its feed already).
    """
    pub = pub_by_slug(db, slug)
    headers = {"Cache-Control": "public, max-age=60"}
    if pub is None:
        return HTMLResponse("<p>Unknown pub.</p>", status_code=404, headers=headers)
    tenant.enter(request, pub, remember=False)  # the pub's look, but no session in a foreign iframe
    context = _showcase_context(request, db, pub, user=None, on_own_domain=False)
    context.update({"embed": True, "show_hero": hero, "show_social": social})
    response = templates.TemplateResponse("pub.html", context)
    response.headers.update(headers)
    return response


@router.get("/{slug}/logo.png")
def pub_logo(slug: str, db: Session = Depends(get_db)):
    pub = pub_by_slug(db, slug)
    brand = pub_brand(db, pub) if pub is not None else None
    if brand is None or brand.logo_png is None:
        return Response(status_code=404)
    return Response(content=brand.logo_png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


ICON_SIZES = (32, 180, 192, 512)


def pub_icon_png(logo_png: bytes, size: int, background: str) -> bytes:
    """Square app icon: the pub's logo centred on its background colour.

    The logo fills at most 72 % of the square, inside the 80 % safe zone, so the
    same file also works as a maskable (adaptive) Android icon.
    """
    from io import BytesIO

    from PIL import Image
    logo = Image.open(BytesIO(logo_png)).convert("RGBA")
    rgb = tenant.parse_hex(background) or (250, 246, 233)
    canvas = Image.new("RGBA", (size, size), rgb + (255,))
    inner = max(1, int(size * (0.72 if size >= 64 else 0.92)))
    logo.thumbnail((inner, inner), Image.LANCZOS)
    canvas.alpha_composite(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


@router.get("/{slug}/icon-{size}.png")
async def pub_icon(slug: str, size: int, db: Session = Depends(get_db)):
    """The pub's app icon (favicon, home screen, installed app)."""
    if size not in ICON_SIZES:
        return Response(status_code=404)
    pub = pub_by_slug(db, slug)
    brand = pub_brand(db, pub) if pub is not None else None
    if brand is None or brand.logo_png is None:
        return RedirectResponse(f"/static/images/favicon/android-chrome-{192 if size <= 192 else 512}x"
                                f"{192 if size <= 192 else 512}.png", status_code=302)
    theme = tenant.directory.by_slug(pub.slug)
    background = tenant.to_hex(theme.palette.paper) if theme is not None else tenant.DEFAULT_PAPER
    png = await run_in_threadpool(pub_icon_png, brand.logo_png, size, background)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/{slug}/manifest.webmanifest")
def pub_manifest(request: Request, slug: str, db: Session = Depends(get_db)):
    """Web App Manifest of the pub's own app: installed from its bubble, it is the pub's app."""
    from ..views.pwa import build_manifest
    pub = pub_by_slug(db, slug)
    theme = tenant.directory.by_slug(slug) if pub is not None else None
    if theme is None:
        return Response(status_code=404)
    use_lead_language(request, pub)
    manifest = build_manifest(request_language(request))
    on_own_domain = getattr(request.state, "pub_domain_slug", None) == pub.slug
    home = "/" if on_own_domain else theme.home_url
    manifest.update({
        "id": home,
        "name": theme.app_name,
        "short_name": theme.app_name[:12],
        "start_url": f"{home}?source=pwa" if on_own_domain else f"{home}?source=pwa&pub={theme.slug}",
        "theme_color": theme.theme_color,
        "background_color": theme.background_color,
    })
    if theme.has_logo:
        icons = []
        for size in (192, 512):
            for purpose in ("any", "maskable"):
                icons.append({"src": theme.icon_url(size), "sizes": f"{size}x{size}",
                              "type": "image/png", "purpose": purpose})
        manifest["icons"] = icons
        for shortcut in manifest.get("shortcuts", []):
            shortcut["icons"] = [{"src": theme.icon_url(192), "sizes": "192x192"}]
    for shortcut in manifest.get("shortcuts", []):
        if shortcut.get("url", "").startswith("/leaderboard") and theme.table_url:
            shortcut["url"] = f"{theme.table_url}?source=pwa"
    return Response(content=json.dumps(manifest, ensure_ascii=False),
                    media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


def announcement_card(request: Request, pub: Pub, event: Event, lang: str) -> AnnouncementCard:
    return AnnouncementCard(
        venue=event.location or pub.name,
        weekday=WEEKDAYS[lang][event.event_date.weekday()],
        date_label=event.event_date.strftime("%d.%m.%Y"),
        time_label=event.event_date.strftime("%H:%M") if has_time(event) else None,
        place=pub.address or pub.city,
        quizmaster=event.quizmaster_name,
        footer_url=_short_host(pub_url(request, pub)),
    )


def _planned_night(db: Session, pub: Pub, event_id: Optional[str]) -> Optional[Event]:
    upcoming = upcoming_pub_nights(db, pub, limit=60)
    if not event_id:
        return upcoming[0] if upcoming else None
    try:
        wanted = int(event_id)
    except ValueError:
        return None
    return next((event for event in upcoming if event.id == wanted), None)


@router.get("/{slug}/next-{fmt}.png")
async def pub_announcement_image(request: Request, slug: str, fmt: str, download: bool = False,
                                 db: Session = Depends(get_db)):
    """The next quiz night as a PNG for Instagram, Facebook or WhatsApp (public data only)."""
    if fmt not in FORMATS:
        return Response(status_code=404)
    pub = pub_by_slug(db, slug)
    if pub is None:
        return Response(status_code=404)
    event = _planned_night(db, pub, request.query_params.get("event"))
    if event is None:
        return Response(status_code=404)
    use_lead_language(request, pub)
    lang = _lang(request)
    card = announcement_card(request, pub, event, lang)
    png = await run_in_threadpool(render_announcement, card, Brand.from_venue(pub_brand(db, pub)), fmt, lang)
    explicit = request.query_params.get("lang") in ("de", "en")
    headers = {"Cache-Control": "public, max-age=300" if explicit else "private, max-age=300",
               "Vary": "Accept-Language, Cookie"}
    if download:
        headers["Content-Disposition"] = (
            f'attachment; filename="quiz-{pub.slug}-{event.event_date.strftime("%Y-%m-%d")}-{fmt}.png"')
    return Response(content=png, media_type="image/png", headers=headers)


# --------------------------------------------------------------------------- #
# Management: showcase editor and social kit
# --------------------------------------------------------------------------- #

def _load(db: Session, pub_id: int) -> Optional[Pub]:
    pub = db.get(Pub, pub_id)
    return pub if pub is not None and pub.is_active else None


@manage_router.get("", response_class=HTMLResponse)
async def my_pubs(request: Request, db: Session = Depends(get_db)):
    """"My pub": every pub the user works for, with its tools one tap away."""
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    from ..pub_setup import setup_pubs

    pubs = manageable_pubs(db, user)
    return templates.TemplateResponse(
        "quizmaster/pubs.html",
        {"request": request, "user": user, "pubs": pubs,
         "editable": {pub.id for pub in pubs if can_edit_showcase(db, user, pub)},
         "setup_ids": {pub.id for pub in setup_pubs(db, user)}},
    )


def _edit_page(request, db, user, pub, *, values=None, error=None, error_params=None, message=None,
               status_code=200):
    if values is None:
        values = {
            "tagline": pub.tagline or "", "description": pub.description or "", "address": pub.address or "",
            "city": pub.city or "", "website": pub.website or "",
            "instagram_url": pub.instagram_url or "", "facebook_url": pub.facebook_url or "",
            "feed_posts": "\n".join(pub.feed_posts or []), "show_facebook_page": bool(pub.show_facebook_page),
            "show_instagram_profile": bool(pub.show_instagram_profile),
            "hashtags": pub.hashtags or "", "custom_domain": pub.custom_domain or "",
            "custom_domain_verified": bool(pub.custom_domain_verified),
            "lead_language": pub.lead_language or "de",
            "app_name": pub.app_name or "", "theme_primary": pub.theme_primary or "",
            "theme_accent": pub.theme_accent or "", "theme_paper": pub.theme_paper or "",
            "theme_font": pub.theme_font or tenant.DEFAULT_FONT_SET,
            "qr_enabled": pub.qr_enabled is not False,
        }
    preview = tenant.build_palette(values.get("theme_primary") or tenant.DEFAULT_PRIMARY,
                                   values.get("theme_accent") or tenant.DEFAULT_ACCENT,
                                   values.get("theme_paper") or tenant.DEFAULT_PAPER)
    return templates.TemplateResponse(
        "quizmaster/pub_edit.html",
        {"request": request, "user": user, "pub": pub, "values": values, "error": error,
         "error_params": error_params or {}, "message": message, "csrf_token": csrf_token(request),
         "max_posts": MAX_FEED_POSTS, "tagline_max": TAGLINE_MAX, "address_max": ADDRESS_MAX,
         "description_max": DESCRIPTION_MAX, "hashtags_max": HASHTAGS_MAX,
         "domains_enabled": custom_domains.enabled(), "public_url": pub_url(request, pub),
         "cname_target": custom_domains.cname_target(),
         "news_items": pub.news, "news_title_max": NEWS_TITLE_MAX, "news_body_max": NEWS_BODY_MAX,
         "today": local_today(),
         "font_sets": tenant.FONT_SETS,
         "defaults": {"primary": tenant.DEFAULT_PRIMARY, "accent": tenant.DEFAULT_ACCENT,
                      "paper": tenant.DEFAULT_PAPER},
         "preview": {name: tenant.to_hex(getattr(preview, name)) for name in ("forest", "gold", "paper", "ink", "deep")},
         "main_url": custom_domains.canonical_base()},
        status_code=status_code,
    )


@manage_router.get("/{pub_id}/edit", response_class=HTMLResponse)
async def edit_showcase(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_edit_showcase(db, user, pub):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    message = {"saved": "Showcase saved.", "news": "News published.",
               "news_deleted": "News deleted."}.get(request.query_params.get("msg") or "")
    return _edit_page(request, db, user, pub, message=message)


def _text(form, name: str, limit: int) -> str:
    return " ".join((form.get(name) or "").split())[:limit]


@manage_router.post("/{pub_id}/edit", response_class=HTMLResponse)
async def save_showcase(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_edit_showcase(db, user, pub):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    form = await request.form()
    values = {
        "tagline": _text(form, "tagline", TAGLINE_MAX),
        "description": (form.get("description") or "").strip()[:DESCRIPTION_MAX],
        "address": _text(form, "address", ADDRESS_MAX),
        "city": _text(form, "city", 100),
        "website": (form.get("website") or "").strip()[:255],
        "instagram_url": (form.get("instagram_url") or "").strip()[:255],
        "facebook_url": (form.get("facebook_url") or "").strip()[:255],
        "feed_posts": (form.get("feed_posts") or "")[:4000],
        "show_facebook_page": form.get("show_facebook_page") == "1",
        "show_instagram_profile": form.get("show_instagram_profile") == "1",
        "hashtags": _text(form, "hashtags", HASHTAGS_MAX),
        "custom_domain": (form.get("custom_domain") or "").strip()[:253],
        "custom_domain_verified": form.get("custom_domain_verified") == "1",
        "lead_language": form.get("lead_language") if form.get("lead_language") in LEAD_LANGUAGES
        else (pub.lead_language or "de"),
        # White label: the whole app in the pub's look (app/tenant.py)
        "app_name": _text(form, "app_name", tenant.APP_NAME_MAX),
        "theme_primary": tenant.normalize_hex(form.get("theme_primary")),
        "theme_accent": tenant.normalize_hex(form.get("theme_accent")),
        "theme_paper": tenant.normalize_hex(form.get("theme_paper")),
        "theme_font": form.get("theme_font") if form.get("theme_font") in tenant.FONT_SETS else None,
        "qr_enabled": form.get("qr_enabled") == "1",
    }

    def fail(code: str, status_code: int = 400):
        return _edit_page(request, db, user, pub, values=values, error=ERRORS[code],
                          error_params={"max": MAX_FEED_POSTS}, status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    try:
        instagram = normalize_instagram(values["instagram_url"])
        facebook = normalize_facebook(values["facebook_url"])
        posts = parse_feed_posts(values["feed_posts"])
        website = None
        if values["website"]:
            from ..showcase import _url
            _url(values["website"])
            website = values["website"] if "://" in values["website"] else "https://" + values["website"]
        domain = normalize_domain(values["custom_domain"]) if user.is_admin else pub.custom_domain
    except ShowcaseError as exc:
        return fail(str(exc))
    if domain and db.query(Pub.id).filter(Pub.custom_domain == domain, Pub.id != pub.id).first():
        return fail("domain_taken", 409)
    pub.tagline = values["tagline"] or None
    pub.description = values["description"] or None
    pub.address = values["address"] or None
    pub.city = values["city"] or None
    pub.website = website
    pub.instagram_url = instagram
    pub.facebook_url = facebook
    pub.feed_posts = posts or None
    pub.show_facebook_page = bool(values["show_facebook_page"] and facebook)
    pub.show_instagram_profile = bool(values["show_instagram_profile"] and instagram)
    pub.hashtags = values["hashtags"] or None
    pub.lead_language = values["lead_language"]
    pub.app_name = values["app_name"] or None
    pub.theme_primary = values["theme_primary"]
    pub.theme_accent = values["theme_accent"]
    pub.theme_paper = values["theme_paper"]
    pub.theme_font = values["theme_font"]
    pub.qr_enabled = values["qr_enabled"]
    domain_before = {"custom_domain": pub.custom_domain, "custom_domain_verified": bool(pub.custom_domain_verified)}
    if user.is_admin:
        # A new or changed domain starts unverified (links keep using /pubs/<slug>);
        # the admin ticks "works" in a second save once DNS and certificate are live.
        pub.custom_domain_verified = bool(domain and values["custom_domain_verified"]
                                          and domain == pub.custom_domain)
    pub.custom_domain = domain
    domain_changes = admin_audit.diff(domain_before, {"custom_domain": pub.custom_domain,
                                                      "custom_domain_verified": bool(pub.custom_domain_verified)})
    if domain_changes:
        admin_audit.audit(db, user, admin_audit.UPDATE, pub, domain_changes)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return fail("domain_taken", 409)
    custom_domains.directory.invalidate()
    tenant.directory.invalidate()
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/edit?msg=saved", status_code=303)


async def _news_access(request: Request, db: Session, pub_id: int):
    user = current_user(request, db)
    if not user:
        return None, None, login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_edit_showcase(db, user, pub):
        return None, None, RedirectResponse(url="/quizmaster/", status_code=303)
    return user, pub, None


@manage_router.post("/{pub_id}/news", response_class=HTMLResponse)
async def add_news(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, denied = await _news_access(request, db, pub_id)
    if denied:
        return denied
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _edit_page(request, db, user, pub, error=ERRORS["csrf"], status_code=403)
    try:
        item = parse_news(form.get("news_title"), form.get("news_body"), form.get("news_starts_on"),
                          form.get("news_ends_on"), local_today())
    except ShowcaseError as exc:
        return _edit_page(request, db, user, pub, error=ERRORS[str(exc)], status_code=400)
    db.add(PubNews(pub_id=pub.id, title=item.title, body=item.body, starts_on=item.starts_on,
                   ends_on=item.ends_on, created_by=user.id))
    db.commit()
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/edit?msg=news#news", status_code=303)


@manage_router.post("/{pub_id}/news/{news_id}/delete", response_class=HTMLResponse)
async def delete_news(request: Request, pub_id: int, news_id: int, db: Session = Depends(get_db)):
    user, pub, denied = await _news_access(request, db, pub_id)
    if denied:
        return denied
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _edit_page(request, db, user, pub, error=ERRORS["csrf"], status_code=403)
    item = db.query(PubNews).filter(PubNews.id == news_id, PubNews.pub_id == pub.id).first()
    if item is not None:
        db.delete(item)
        db.commit()
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/edit?msg=news_deleted#news", status_code=303)


@manage_router.get("/{pub_id}/social", response_class=HTMLResponse)
async def social_kit(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_post_for_pub(db, user, pub):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    lang = "en" if request.query_params.get("lang") == "en" else "de"
    page_url = pub_url(request, pub)
    upcoming = upcoming_pub_nights(db, pub, limit=8)
    recent = recent_pub_nights(db, pub, limit=8)

    night = None
    wanted = request.query_params.get("night")
    if recent:
        night = next((event for event in recent if str(event.id) == wanted), recent[0])
    planned = None
    wanted = request.query_params.get("event")
    if upcoming:
        planned = next((event for event in upcoming if str(event.id) == wanted), upcoming[0])

    winners_text = None
    if night is not None:
        following = next((event for event in upcoming if event.event_date > night.event_date), None)
        winners_text = winners_caption(pub, night, night_rows(night), page_url, following, lang=lang)
    announce_text = announcement_caption(pub, planned, page_url, lang=lang) if planned is not None else None
    return templates.TemplateResponse(
        "quizmaster/pub_social.html",
        {"request": request, "user": user, "pub": pub, "lang": lang, "page_url": page_url,
         "recent": recent, "upcoming": upcoming, "night": night, "planned": planned,
         "winners_text": winners_text, "announce_text": announce_text,
         "can_edit": can_edit_showcase(db, user, pub),
         "date_label": lambda event: date_label(event, lang), "time_label": lambda event: time_label(event, lang),
         "venue_key": normalize_venue(pub.name)},
    )
