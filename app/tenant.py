"""White label: every pub is a tenant, players see their home pub, not LeagueLedger.

LeagueLedger itself stays in the background ("powered by" in the footer). A
visitor who belongs to a pub sees the whole app in that pub's look: name, logo,
colours, fonts, home page, navigation, installed app (PWA) and favicon.

Which pub a request belongs to (first match wins):

1. the pub's own domain (``request.state.pub_domain_slug``, app/custom_domains.py),
2. a page of a pub: its showcase, one of its leagues or quiz nights
   (the view calls :func:`enter`, which also makes it the visitor's bubble),
3. ``?pub=<slug>`` (links from the pub's own domain, QR posters, the PWA),
4. the bubble stored in the session (``SESSION_KEY``),
5. the logged-in player's home pub (``User.home_pub_id``).

``/?all=1`` leaves the bubble for this session (the "powered by" link).

The pub's look is stored on the pub (``Pub.theme_*``, ``Pub.app_name``); its
logo is the venue logo that also brands the share images. All colours are
derived from three picks (header, buttons, background) and corrected until
every text/background pair the templates use passes WCAG AA, so a publican
cannot make the app unreadable.
"""
from __future__ import annotations

import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, FrozenSet, Optional, Tuple

SESSION_KEY = "home_pub"
CACHE_SECONDS = 60

# Font sets a pub can pick: key -> (label, display font, body font). Self-hosted,
# SIL OFL (app/static/fonts/OFL-*.txt); @font-face rules in static/css/styles.css.
FONT_SETS: Dict[str, Tuple[str, str, str]] = {
    "classic": ("DM Serif Text + DM Sans", '"DM Serif Text"', '"DM Sans"'),
    "harbour": ("Oswald + Source Sans", '"Oswald"', '"Source Sans 3"'),
    "tavern": ("Playfair Display + Lora", '"Playfair Display"', '"Lora"'),
    "arcade": ("Space Grotesk", '"Space Grotesk"', '"Space Grotesk"'),
    "modern": ("Oswald + DM Sans", '"Oswald"', '"DM Sans"'),
}
FONT_FILES = {
    '"DM Serif Text"': "fonts/dm-serif-text-latin.woff2",
    '"DM Sans"': "fonts/dm-sans-latin.woff2",
    '"Oswald"': "fonts/oswald-latin.woff2",
    '"Source Sans 3"': "fonts/source-sans-3-latin.woff2",
    '"Playfair Display"': "fonts/playfair-display-latin.woff2",
    '"Lora"': "fonts/lora-latin.woff2",
    '"Space Grotesk"': "fonts/space-grotesk-latin.woff2",
}
DEFAULT_FONT_SET = "classic"
SERIF_FALLBACK = 'Georgia, "Times New Roman", serif'
SANS_FALLBACK = 'system-ui, -apple-system, "Segoe UI", sans-serif'

# KDQ defaults (app/static/css/styles.css)
DEFAULT_PRIMARY = "#123c30"
DEFAULT_ACCENT = "#f5c067"
DEFAULT_PAPER = "#faf6e9"
APP_NAME_MAX = 40

RGB = Tuple[int, int, int]


# --------------------------------------------------------------------------- #
# Colours
# --------------------------------------------------------------------------- #

def parse_hex(value: Optional[str]) -> Optional[RGB]:
    value = (value or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        return None
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except ValueError:
        return None


def normalize_hex(value: Optional[str]) -> Optional[str]:
    rgb = parse_hex(value)
    return to_hex(rgb) if rgb else None


def to_hex(rgb: RGB) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def luminance(rgb: RGB) -> float:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: RGB, b: RGB) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mix(a: RGB, b: RGB, amount: float) -> RGB:
    """``amount`` of ``b`` mixed into ``a`` (0 = a, 1 = b)."""
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


BLACK: RGB = (0, 0, 0)
WHITE: RGB = (255, 255, 255)


def _until(color: RGB, towards: RGB, ok) -> RGB:
    """Move ``color`` towards black/white in small steps until ``ok(color)``."""
    for step in range(0, 21):
        candidate = mix(color, towards, step / 20)
        if ok(candidate):
            return candidate
    return towards


@dataclass(frozen=True)
class Palette:
    forest: RGB
    deep: RGB
    ink: RGB
    muted: RGB
    paper: RGB
    card: RGB
    sage: RGB
    gold: RGB
    gold_hover: RGB
    rule: RGB
    field: RGB

    def css(self) -> str:
        names = {
            "forest": self.forest, "deep": self.deep, "ink": self.ink, "muted": self.muted,
            "paper": self.paper, "card": self.card, "sage": self.sage, "gold": self.gold,
            "gold-hover": self.gold_hover, "rule": self.rule, "field": self.field,
        }
        return "".join(f"--kdq-{name}-rgb:{r} {g} {b};" for name, (r, g, b) in names.items())


@lru_cache(maxsize=256)
def build_palette(primary: str, accent: str, paper: str) -> Palette:
    """The full token set from three picks, corrected to WCAG AA.

    Templates put paper-coloured text on the header colour, deep text on the
    button colour, ink/muted text on paper and card. Each pair is checked.
    """
    p = parse_hex(paper) or parse_hex(DEFAULT_PAPER)
    # The app is a light theme: the background must stay light.
    p = _until(p, WHITE, lambda c: luminance(c) >= 0.75)
    card = mix(p, WHITE, 0.55)
    f = parse_hex(primary) or parse_hex(DEFAULT_PRIMARY)
    f = _until(f, BLACK, lambda c: contrast(c, p) >= 7 and contrast(c, card) >= 7)
    deep = mix(f, BLACK, 0.35)
    ink = _until(mix(f, BLACK, 0.1), BLACK, lambda c: contrast(c, p) >= 9 and contrast(c, card) >= 9)
    muted = _until(mix(ink, p, 0.35), BLACK, lambda c: contrast(c, p) >= 4.6 and contrast(c, card) >= 4.6)
    sage = mix(p, f, 0.07)
    rule = mix(p, ink, 0.22)
    field_ = _until(mix(p, ink, 0.45), BLACK, lambda c: contrast(c, card) >= 3)
    a = parse_hex(accent) or parse_hex(DEFAULT_ACCENT)
    # Deep text on the buttons; the accent is also text on the dark header/footer.
    a = _until(a, WHITE, lambda c: contrast(c, deep) >= 4.6 and contrast(c, f) >= 3)
    gold_hover = mix(a, WHITE, 0.2)
    return Palette(forest=f, deep=deep, ink=ink, muted=muted, paper=p, card=card, sage=sage,
                   gold=a, gold_hover=gold_hover, rule=rule, field=field_)


# --------------------------------------------------------------------------- #
# Tenant
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class PubTheme:
    id: int
    slug: str
    name: str
    app_name: str
    city: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None
    instagram_url: Optional[str] = None
    facebook_url: Optional[str] = None
    primary: str = DEFAULT_PRIMARY
    accent: str = DEFAULT_ACCENT
    paper: str = DEFAULT_PAPER
    font_set: str = DEFAULT_FONT_SET
    has_logo: bool = False
    house_league_slug: Optional[str] = None
    league_ids: FrozenSet[int] = field(default_factory=frozenset)
    custom_domain: Optional[str] = None
    is_demo: bool = False
    qr_enabled: bool = True

    @property
    def palette(self) -> Palette:
        return build_palette(self.primary, self.accent, self.paper)

    @property
    def fonts(self) -> Tuple[str, str]:
        _, display, body = FONT_SETS.get(self.font_set) or FONT_SETS[DEFAULT_FONT_SET]
        return display, body

    @property
    def font_files(self) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(FONT_FILES[f] for f in self.fonts if f in FONT_FILES))

    @property
    def css(self) -> str:
        display, body = self.fonts
        serif_fallback = SERIF_FALLBACK if display in ('"DM Serif Text"', '"Playfair Display"', '"Lora"') else SANS_FALLBACK
        body_fallback = SERIF_FALLBACK if body == '"Lora"' else SANS_FALLBACK
        return (":root{" + self.palette.css()
                + f"--kdq-serif:{display},{serif_fallback};--kdq-sans:{body},{body_fallback};}}")

    @property
    def theme_color(self) -> str:
        return to_hex(self.palette.forest)

    @property
    def background_color(self) -> str:
        return to_hex(self.palette.paper)

    @property
    def home_url(self) -> str:
        return f"/pubs/{self.slug}"

    @property
    def table_url(self) -> Optional[str]:
        return f"/leagues/{self.house_league_slug}" if self.house_league_slug else None

    @property
    def logo_url(self) -> Optional[str]:
        return f"/pubs/{self.slug}/logo.png" if self.has_logo else None

    def icon_url(self, size: int) -> str:
        return f"/pubs/{self.slug}/icon-{size}.png"

    @property
    def manifest_url(self) -> str:
        return f"/pubs/{self.slug}/manifest.webmanifest"


def theme_from_pub(pub, has_logo: bool = False) -> PubTheme:
    from .showcase import house_leagues
    leagues = house_leagues(pub)
    font_set = pub.theme_font if pub.theme_font in FONT_SETS else DEFAULT_FONT_SET
    return PubTheme(
        id=pub.id, slug=pub.slug, name=pub.name,
        app_name=(pub.app_name or "").strip() or pub.name,
        city=pub.city, address=pub.address, website=pub.website,
        instagram_url=pub.instagram_url, facebook_url=pub.facebook_url,
        primary=normalize_hex(pub.theme_primary) or DEFAULT_PRIMARY,
        accent=normalize_hex(pub.theme_accent) or DEFAULT_ACCENT,
        paper=normalize_hex(pub.theme_paper) or DEFAULT_PAPER,
        font_set=font_set, has_logo=has_logo,
        house_league_slug=leagues[0].slug if leagues else None,
        league_ids=frozenset(league.id for league in leagues),
        custom_domain=pub.custom_domain if pub.custom_domain_verified else None,
        is_demo=bool(getattr(pub, "is_demo", False)),
        qr_enabled=getattr(pub, "qr_enabled", True) is not False,
    )


class ThemeDirectory:
    """``slug -> PubTheme`` and ``id -> slug`` for active pubs, cached per process."""

    def __init__(self, session_factory=None):
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._loaded_at = 0.0
        self._by_slug: Dict[str, PubTheme] = {}
        self._by_id: Dict[int, str] = {}

    def _factory(self):
        if self._session_factory is not None:
            return self._session_factory
        from .db import SessionLocal
        return SessionLocal

    def invalidate(self) -> None:
        with self._lock:
            self._loaded_at = 0.0

    def stale(self) -> bool:
        with self._lock:
            return time.monotonic() - self._loaded_at >= CACHE_SECONDS

    def _ensure(self) -> None:
        if not self.stale():
            return
        by_slug = self._load()
        if by_slug is None:
            return
        with self._lock:
            self._by_slug = by_slug
            self._by_id = {theme.id: slug for slug, theme in by_slug.items()}
            self._loaded_at = time.monotonic()

    def by_slug(self, slug: Optional[str]) -> Optional[PubTheme]:
        if not slug:
            return None
        self._ensure()
        return self._by_slug.get(slug)

    def by_id(self, pub_id: Optional[int]) -> Optional[PubTheme]:
        if not pub_id:
            return None
        self._ensure()
        return self._by_slug.get(self._by_id.get(pub_id, ""))

    def _load(self) -> Optional[Dict[str, PubTheme]]:
        from sqlalchemy.orm import selectinload

        from .models import Pub, VenueBrand
        from .views.pub_pages import pub_brand
        db = self._factory()()
        try:
            pubs = (db.query(Pub).options(selectinload(Pub.leagues))
                    .filter(Pub.is_active == True).all())  # noqa: E712
            themes = {}
            for pub in pubs:
                brand = pub_brand(db, pub)
                has_logo = brand is not None and db.query(VenueBrand.id).filter(
                    VenueBrand.id == brand.id, VenueBrand.logo_png != None).first() is not None  # noqa: E711
                themes[pub.slug] = theme_from_pub(pub, has_logo=has_logo)
            return themes
        except Exception:  # database down: keep serving with the last known themes
            return None
        finally:
            db.close()


directory = ThemeDirectory()

_current: ContextVar[Optional[PubTheme]] = ContextVar("ll_tenant", default=None)


def current() -> Optional[PubTheme]:
    """The pub of the running request (set by :func:`resolve` / :func:`enter`)."""
    return _current.get()


def _set(request, theme: Optional[PubTheme]) -> None:
    request.state.tenant = theme
    _current.set(theme)


def activate(request) -> None:
    """Make ``request.state.tenant`` the context variable of the running task."""
    _current.set(getattr(request.state, "tenant", None))


def resolve(request) -> Optional[PubTheme]:
    """Find the request's pub (see module doc). Blocking when the cache is stale."""
    domain_slug = getattr(request.state, "pub_domain_slug", None)
    if domain_slug:
        theme = directory.by_slug(domain_slug)
        request.state.tenant_locked = True
        _set(request, theme)
        return theme
    session = request.scope.get("session")
    # #336: the admin area is nobody's pub; it stays neutral (the bubble itself is kept).
    if request.url.path == "/admin" or request.url.path.startswith("/admin/"):
        _set(request, None)
        return None
    if request.url.path == "/" and request.query_params.get("all") == "1":
        if session is not None:
            session.pop(SESSION_KEY, None)
            session["tenant_off"] = True
        _set(request, None)
        return None
    theme = directory.by_slug(request.query_params.get("pub"))
    if theme is not None and session is not None:
        session[SESSION_KEY] = theme.slug
        session.pop("tenant_off", None)
    if theme is None and session is not None:
        theme = directory.by_slug(session.get(SESSION_KEY))
        if theme is None and session.get(SESSION_KEY):
            session.pop(SESSION_KEY, None)
    if theme is None and not (session or {}).get("tenant_off"):
        user = request.scope.get("user")
        if getattr(user, "is_authenticated", False):
            theme = directory.by_id(getattr(user, "home_pub_id", None))
    _set(request, theme)
    return theme


def enter(request, pub, db=None, user=None, remember: bool = True) -> Optional[PubTheme]:
    """The visitor opened a page of ``pub``: show it in the pub's look and make it their bubble.

    On a pub's own domain nothing changes (the domain decides). With ``db`` and a
    logged-in ``user`` who has no home pub yet, this pub becomes their home pub.
    """
    if pub is None or getattr(request.state, "tenant_locked", False):
        return getattr(request.state, "tenant", None)
    theme = directory.by_slug(pub.slug)
    if theme is None:
        return None
    _set(request, theme)
    if not remember:
        return theme
    session = request.scope.get("session")
    if session is not None:
        session[SESSION_KEY] = theme.slug
        session.pop("tenant_off", None)
    # A demo pub (sales showcase) never becomes anyone's home pub.
    if db is not None and user is not None and getattr(user, "home_pub_id", 0) is None and not theme.is_demo:
        try:
            user.home_pub_id = pub.id
            db.commit()
        except Exception:  # never fail a page view over this
            db.rollback()
    return theme


def enter_league(request, league, db=None, user=None) -> Optional[PubTheme]:
    if league is None or league.pub_group_id or league.pub is None or not league.pub.is_active:
        return getattr(request.state, "tenant", None)
    return enter(request, league.pub, db=db, user=user)


def league_ids_in_scope() -> Optional[FrozenSet[int]]:
    """League ids of the current pub (public lists show only these), ``None`` without a pub."""
    theme = current()
    return theme.league_ids if theme is not None and theme.league_ids else None


# --------------------------------------------------------------------------- #
# Cache invalidation: any committed change to a pub, its leagues or its logo
# refreshes this process's themes at once (other workers within CACHE_SECONDS).
# --------------------------------------------------------------------------- #

def _watch_sessions() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session as _Session

    @event.listens_for(_Session, "before_flush")
    def _mark(session, flush_context, instances):  # noqa: ANN001
        from .models import League, Pub, VenueBrand
        watched = (Pub, League, VenueBrand)
        if any(isinstance(obj, watched) for obj in (*session.new, *session.dirty, *session.deleted)):
            session.info["tenant_dirty"] = True

    @event.listens_for(_Session, "after_commit")
    def _refresh(session):  # noqa: ANN001
        if session.info.pop("tenant_dirty", False):
            directory.invalidate()

    @event.listens_for(_Session, "after_rollback")
    def _forget(session):  # noqa: ANN001
        session.info.pop("tenant_dirty", None)


_watch_sessions()
