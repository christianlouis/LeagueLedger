"""Share images for social media: the winners of a quiz night as a PNG.

Rendered deterministically with Pillow from the night's results and the
venue's brand (colours + logo, see ``VenueBrand``). No AI image model is
involved: team names, points and dates must be exactly right, and image
models garble text.

Two formats: ``square`` (1080x1080, Instagram/Facebook post, WhatsApp) and
``story`` (1080x1920, Instagram/WhatsApp story).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import List, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

FONT_DIR = os.path.join(os.path.dirname(__file__), "share_fonts")
DEFAULT_LOGO = os.path.join(os.path.dirname(__file__), "static", "images", "logos", "emblem.png")

FORMATS = {"square": (1080, 1080), "story": (1080, 1920)}
DEFAULT_BACKGROUND = "#123c30"  # KDQ forest
DEFAULT_ACCENT = "#f5c067"      # KDQ gold
CREAM = (250, 246, 233)
MAX_LOGO_SIDE = 600
MAX_LOGO_UPLOAD = 5 * 1024 * 1024
MAX_WINNERS = 5
MAX_LOGO_PIXELS = 25_000_000  # refuse decompression bombs before decoding  # ties can put more than three teams on the podium

HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")

TEXTS = {
    "de": {"winners": "Die Sieger", "points": "Punkte", "quizmaster": "Quizmaster", "night": "Quiz-Nacht",
           "table": "Tabelle", "next": "Nächstes Pub-Quiz", "oclock": "Uhr"},
    "en": {"winners": "The winners", "points": "points", "quizmaster": "Quizmaster", "night": "Quiz night",
           "table": "Table", "next": "Next pub quiz", "oclock": ""},
}


@dataclass
class Brand:
    background: str = DEFAULT_BACKGROUND
    accent: str = DEFAULT_ACCENT
    logo_png: Optional[bytes] = None

    @classmethod
    def from_venue(cls, venue_brand) -> "Brand":
        if venue_brand is None:
            return cls()
        return cls(background=valid_color(venue_brand.background_color) or DEFAULT_BACKGROUND,
                   accent=valid_color(venue_brand.accent_color) or DEFAULT_ACCENT,
                   logo_png=venue_brand.logo_png)


def valid_color(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value.lower() if HEX_COLOR.match(value) else None


def _rgb(hex_color: str) -> tuple:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def _luminance(rgb: tuple) -> float:
    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _text_on(rgb: tuple) -> tuple:
    """Cream on dark backgrounds, near-black on light ones."""
    return CREAM if _luminance(rgb) < 0.35 else (18, 24, 20)


def _mix(a: tuple, b: tuple, share: float) -> tuple:
    return tuple(round(x + (y - x) * share) for x, y in zip(a, b, strict=True))


# --------------------------------------------------------------------------- #
# Fonts
# --------------------------------------------------------------------------- #

FONT_FILES = {"serif": "DMSerifText-Regular.ttf", "sans": "DMSans-Medium.ttf", "bold": "DMSans-ExtraBold.ttf"}


@lru_cache(maxsize=None)
def _glyphs() -> dict:
    with open(os.path.join(FONT_DIR, "glyphs.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    return {"serif": frozenset(data["serif"]), "sans": frozenset(data["sans"]), "bold": frozenset(data["sans"])}


@lru_cache(maxsize=128)
def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(os.path.join(FONT_DIR, FONT_FILES[kind]), size)


# Letters that Unicode does not decompose into a base letter + accent (NFKD leaves
# them alone), with the Latin spelling a reader expects when the font lacks them.
TRANSLITERATIONS = {
    "Ł": "L", "ł": "l", "Ø": "O", "ø": "o", "Đ": "D", "đ": "d", "Ð": "D", "ð": "d", "Ħ": "H", "ħ": "h",
    "ı": "i", "ß": "ss", "ẞ": "SS", "Æ": "AE", "æ": "ae", "Œ": "OE", "œ": "oe", "Þ": "Th", "þ": "th",
    "Ŧ": "T", "ŧ": "t", "Ŀ": "L", "ŀ": "l", "ĸ": "k", "Ŋ": "N", "ŋ": "n",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
}


def _fallback(ch: str, glyphs) -> str:
    """What to draw for a character the font lacks: a hand-mapped Latin spelling,
    else the base letter(s) of its NFKD decomposition (Ğ -> G, ź -> z), else nothing."""
    mapped = TRANSLITERATIONS.get(ch)
    if mapped is not None and all(ord(c) in glyphs for c in mapped):
        return mapped
    base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
    if base and base != ch and all(ord(c) in glyphs or c == " " for c in base):
        return base
    return ""


def printable(text: str, kind: str = "bold") -> str:
    """The text as the bundled font can draw it: NFC-normalised, letters the font
    lacks spelled with their base letter (Łódź -> Lodz), anything else (emoji)
    dropped, spaces tidied."""
    glyphs = _glyphs()[kind]
    text = unicodedata.normalize("NFC", text or "")
    kept = "".join(ch if ord(ch) in glyphs or ch == " " else _fallback(ch, glyphs) for ch in text)
    return " ".join(kept.split()) or "?"


def _width(draw: ImageDraw.ImageDraw, text: str, font) -> float:
    return draw.textlength(text, font=font)


def _wrap(draw, text: str, font, max_width: int) -> List[str]:
    words, lines, line = text.split(), [], ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if _width(draw, candidate, font) <= max_width or not line:
            line = candidate
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _fit(draw, text: str, kind: str, size: int, max_width: int, max_lines: int = 2, min_size: int = 28):
    """Largest font size (down to ``min_size``) at which ``text`` fits in ``max_lines``."""
    while True:
        font = _font(kind, size)
        lines = _wrap(draw, text, font, max_width)
        if (len(lines) <= max_lines and all(_width(draw, ln, font) <= max_width for ln in lines)) or size <= min_size:
            if len(lines) > max_lines or any(_width(draw, ln, font) > max_width for ln in lines):
                lines = _ellipsize(draw, lines, font, max_width, max_lines)
            return font, lines
        size -= 2


def _ellipsize(draw, lines, font, max_width, max_lines):
    """Cut to ``max_lines`` and shorten every line that is still too wide (one giant word)."""
    truncated = len(lines) > max_lines
    lines = lines[:max_lines]
    out = []
    for index, line in enumerate(lines):
        needs_mark = (truncated and index == len(lines) - 1) or _width(draw, line, font) > max_width
        if needs_mark:
            while line and _width(draw, line + "…", font) > max_width:
                line = line[:-1]
            line = line.rstrip() + "…"
        out.append(line)
    return out


def _centered(draw, y: int, text: str, font, fill, width: int) -> None:
    draw.text(((width - _width(draw, text, font)) / 2, y), text, font=font, fill=fill)


# --------------------------------------------------------------------------- #
# Logo
# --------------------------------------------------------------------------- #

def normalize_logo(data: bytes) -> bytes:
    """Validate an uploaded logo and shrink it to at most 600 px as PNG.

    Raises ``ValueError`` for anything that is not a readable image.
    """
    if not data or len(data) > MAX_LOGO_UPLOAD:
        raise ValueError("size")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.width * probe.height > MAX_LOGO_PIXELS:
                raise ValueError("pixels")
            probe.verify()
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
        image.load()
    except Exception as exc:  # Pillow raises many different errors for bad files
        raise ValueError("format") from exc
    image = image.convert("RGBA")
    image.thumbnail((MAX_LOGO_SIDE, MAX_LOGO_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


MAX_PLAN_SIDE = 1600
MAX_PLAN_UPLOAD = 8 * 1024 * 1024


def normalize_seat_plan(data: bytes) -> tuple:
    """Validate a seat plan picture (photo or drawing of the room) and shrink it to at
    most 1600 px. Returns (bytes, mime type): JPEG for opaque pictures, PNG if it has
    transparency. Re-encoding drops EXIF data (e.g. GPS). Raises ``ValueError``.
    """
    if not data or len(data) > MAX_PLAN_UPLOAD:
        raise ValueError("size")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.width * probe.height > MAX_LOGO_PIXELS:
                raise ValueError("pixels")
            probe.verify()
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
        image.load()
    except Exception as exc:  # Pillow raises many different errors for bad files
        raise ValueError("format") from exc
    image.thumbnail((MAX_PLAN_SIDE, MAX_PLAN_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    if has_alpha:
        image.convert("RGBA").save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png"
    image.convert("RGB").save(out, format="JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue(), "image/jpeg"


def _logo_image(brand: Brand, side: int, max_width: Optional[int] = None) -> Image.Image:
    """The venue logo fitted into a ``max_width`` x ``side`` box (square if no width).

    Wide wordmarks (e.g. the Irish Rover's "IRISH ROVER" lettering) use the
    full width instead of shrinking to a tiny strip; small logos are scaled
    up by at most 2x.

    A logo with transparency sits directly on the background. An opaque logo
    (e.g. a JPEG) gets rounded corners so it reads as a deliberate badge. The
    LeagueLedger emblem (default) is cut to its round seal.
    """
    if brand.logo_png:
        logo = Image.open(io.BytesIO(brand.logo_png)).convert("RGBA")
        scale = min((max_width or side) / logo.width, side / logo.height, 2.0)
        logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.LANCZOS)
        alpha = logo.getchannel("A")
        if alpha.getextrema()[0] == 255:  # fully opaque: round the corners
            mask = Image.new("L", logo.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, logo.width - 1, logo.height - 1),
                                                   radius=max(12, min(logo.size) // 10), fill=255)
            logo.putalpha(mask)
        return logo
    emblem = Image.open(DEFAULT_LOGO).convert("RGBA").resize((side, side), Image.LANCZOS)
    inset = round(side * 0.11)
    big = Image.new("L", (side * 4, side * 4), 0)  # supersampled for a smooth edge
    ImageDraw.Draw(big).ellipse((inset * 4, inset * 4, (side - inset) * 4, (side - inset) * 4), fill=255)
    emblem.putalpha(big.resize((side, side), Image.LANCZOS))
    return emblem.crop((inset, inset, side - inset, side - inset)).resize((side, side), Image.LANCZOS)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

@dataclass
class NightCard:
    venue: str
    date_label: str
    quizmaster: Optional[str]
    league: Optional[str]
    winners: List[dict]  # {"placement", "team", "quiz_points"}
    footer_url: Optional[str] = None


def winners_from_rows(rows: List[dict]) -> List[dict]:
    """Top three placements, ties included, at most ``MAX_WINNERS`` teams."""
    return [row for row in rows if row["placement"] <= 3][:MAX_WINNERS]


def _background(size: tuple, base: tuple) -> Image.Image:
    """Solid brand colour with a soft light spot at the top: calm, not flashy."""
    width, height = size
    image = Image.new("RGB", size, base)
    glow = Image.new("L", size, 0)
    ImageDraw.Draw(glow).ellipse((-width * 0.3, -height * 0.45, width * 1.3, height * 0.55), fill=255)
    glow = glow.resize((width // 8, height // 8)).filter(ImageFilter.GaussianBlur(24)).resize(size, Image.BICUBIC)
    lighter = Image.new("RGB", size, _mix(base, (255, 255, 255), 0.10))
    return Image.composite(lighter, image, glow)


_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_CACHE_SIZE = 64
_CACHE_LOCK = threading.Lock()  # renders run in the threadpool


def render_night(card: NightCard, brand: Brand, fmt: str = "square", lang: str = "de") -> bytes:
    """PNG bytes of the winners image. Identical inputs come from a small in-process cache,
    so a shared link that many people open renders once."""
    if fmt not in FORMATS:
        raise ValueError(fmt)
    key = hashlib.sha256(json.dumps(
        [asdict(card), brand.background, brand.accent, fmt, lang], sort_keys=True, default=str).encode()
        + (brand.logo_png or b"")).hexdigest()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
    png = _render_night(card, brand, fmt, lang)
    with _CACHE_LOCK:
        _CACHE[key] = png
        if len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return png


def _render_night(card: NightCard, brand: Brand, fmt: str, lang: str) -> bytes:
    texts = TEXTS.get(lang, TEXTS["de"])
    width, height = FORMATS[fmt]
    story = fmt == "story"
    base, accent = _rgb(brand.background), _rgb(brand.accent)
    ink = _text_on(base)
    soft = _mix(ink, base, 0.30)
    image = _background((width, height), base)
    draw = ImageDraw.Draw(image)
    margin = 80
    inner = width - 2 * margin

    # Thin accent frame
    draw.rounded_rectangle((28, 28, width - 29, height - 29), radius=36, outline=accent, width=4)

    y = 120 if story else 64
    crowded = len(card.winners) > 3
    logo_side = (300 if story else 190) if not crowded else (240 if story else 130)
    logo = _logo_image(brand, logo_side, max_width=inner - 40)
    image.paste(logo, ((width - logo.width) // 2, y + (logo_side - logo.height) // 2), logo)
    y += logo_side + (48 if story else 26)

    venue = printable(card.venue or texts["night"], "sans").upper()
    font, lines = _fit(draw, venue, "bold", 40 if story else 34, inner, max_lines=1, min_size=22)
    _centered(draw, y, lines[0], font, accent, width)
    y += font.size + 10
    sub = " · ".join(part for part in (texts["night"], card.date_label) if part)
    font = _font("sans", 36 if story else 30)
    _centered(draw, y, printable(sub, "sans"), font, soft, width)
    y += font.size + (70 if story else 30)

    font = _font("serif", (124 if story else 96) if not crowded else (110 if story else 80))
    _centered(draw, y, texts["winners"], font, ink, width)
    y += round(font.size * 1.15) + (40 if story else 18)

    footer_top = height - (250 if story else 150)
    _draw_podium(draw, card.winners, texts, y, footer_top - (40 if story else 16), width, margin,
                 ink, soft, accent, base, story, lang)

    # Footer: quizmaster, league, link
    y = footer_top
    draw.line((width / 2 - 60, y, width / 2 + 60, y), fill=accent, width=3)
    y += 30
    if card.quizmaster:
        font = _font("sans", 34 if story else 30)
        _centered(draw, y, f"{texts['quizmaster']}: {printable(card.quizmaster, 'sans')}", font, ink, width)
        y += font.size + 12
    bits = [printable(card.league, "sans")] if card.league else []
    if card.footer_url:
        bits.append(card.footer_url)
    if bits:
        font = _font("sans", 26 if story else 22)
        _centered(draw, y, "  ·  ".join(bits), font, soft, width)

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _draw_podium(draw, winners, texts, top, bottom, width, margin, ink, soft, accent, base, story, lang):
    """First place gets a big card, the others compact rows below it."""
    if not winners:
        return
    inner = width - 2 * margin
    first = [w for w in winners if w["placement"] == 1]
    rest = [w for w in winners if w["placement"] != 1]
    space = bottom - top
    gap = 22 if story else 14
    rows_needed = len(first) + len(rest)
    row_h = (150 if story else 104)
    first_h = (300 if story else 200) if len(first) == 1 else row_h + 16
    total = len(first) * first_h + len(rest) * row_h + (rows_needed - 1) * gap
    if total > space:  # many ties: shrink everything evenly
        scale = space / total
        row_h, first_h, gap = int(row_h * scale), int(first_h * scale), int(gap * scale)
        total = len(first) * first_h + len(rest) * row_h + (rows_needed - 1) * gap
    y = top + max(0, (space - total) // 2)
    card_fill = _mix(base, (255, 255, 255), 0.08)
    for winner in first:
        _row(draw, winner, texts, margin, y, inner, first_h, ink, soft, accent, card_fill, big=len(first) == 1,
             story=story, lang=lang)
        y += first_h + gap
    for winner in rest:
        _row(draw, winner, texts, margin, y, inner, row_h, ink, soft, accent, card_fill, big=False, story=story,
             lang=lang)
        y += row_h + gap


def format_points(value, lang: str = "de") -> str:
    if value is None:
        return ""
    value = float(value)
    text = str(int(value)) if value.is_integer() else f"{value:g}"
    return text.replace(".", ",") if lang == "de" else text


def _row(draw, winner, texts, x, y, w, h, ink, soft, accent, fill, big, story, lang="de"):
    place = winner["placement"]
    medal = {1: accent, 2: (204, 209, 214), 3: (205, 140, 86)}.get(place, accent)
    border = accent if place == 1 else _mix(fill, ink, 0.18)
    draw.rounded_rectangle((x, y, x + w, y + h), radius=28 if big else 22, fill=fill, outline=border,
                           width=4 if place == 1 else 2)
    pad = 30 if big else 22
    disc = min(h - 2 * pad, 150 if big else 76)
    cx, cy = x + pad, y + (h - disc) // 2
    draw.ellipse((cx, cy, cx + disc, cy + disc), fill=medal)
    number = str(place)
    font = _font("bold", int(disc * 0.55))
    box = draw.textbbox((0, 0), number, font=font)
    draw.text((cx + (disc - (box[2] - box[0])) / 2 - box[0], cy + (disc - (box[3] - box[1])) / 2 - box[1]),
              number, font=font, fill=_text_on(medal))

    text_x = cx + disc + (34 if big else 26)
    points = winner.get("quiz_points")
    points_label = f"{format_points(points, lang)} {texts['points']}" if points is not None else ""
    pts_size = (46 if big else 32) if story else (38 if big else 28)
    if big:
        pts_size = min(pts_size, int(h * 0.19))
    pts_font = _font("bold" if big else "sans", pts_size)
    pts_w = _width(draw, points_label, pts_font) if points_label else 0
    name_w = (x + w - pad) - text_x - (0 if big else pts_w + 24)
    name = printable(winner.get("team") or "?", "bold")
    start = (84 if story else 66) if big else (50 if story else 40)
    start = min(start, int(h * (0.30 if big else 0.42)))
    font, lines = _fit(draw, name, "bold", start, int(name_w), max_lines=2 if big else 1, min_size=24)
    line_h = round(font.size * 1.12)
    block = line_h * len(lines) + ((pts_font.size + 10) if big and points_label else 0)
    ty = y + (h - block) // 2
    for line in lines:
        draw.text((text_x, ty), line, font=font, fill=ink)
        ty += line_h
    if points_label:
        if big:
            draw.text((text_x, ty + 10), points_label, font=pts_font, fill=accent)
        else:
            draw.text((x + w - pad - pts_w, y + (h - pts_font.size) // 2 - 4), points_label, font=pts_font, fill=soft)


# --------------------------------------------------------------------------- #
# Announcement of the next quiz night
# --------------------------------------------------------------------------- #

@dataclass
class AnnouncementCard:
    venue: str
    weekday: str
    date_label: str             # "17.12.2026"
    time_label: Optional[str]   # "19:00" or None (no time planned)
    place: Optional[str]        # address or city
    quizmaster: Optional[str]
    footer_url: Optional[str] = None


def render_announcement(card: AnnouncementCard, brand: Brand, fmt: str = "square", lang: str = "de") -> bytes:
    """PNG of "next pub quiz: weekday, date, time, place, quizmaster" in the venue's look."""
    if fmt not in FORMATS:
        raise ValueError(fmt)
    key = "announce:" + hashlib.sha256(json.dumps(
        [asdict(card), brand.background, brand.accent, fmt, lang], sort_keys=True, default=str).encode()
        + (brand.logo_png or b"")).hexdigest()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
    png = _render_announcement(card, brand, fmt, lang)
    with _CACHE_LOCK:
        _CACHE[key] = png
        if len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return png


def _render_announcement(card: AnnouncementCard, brand: Brand, fmt: str, lang: str) -> bytes:
    texts = TEXTS.get(lang, TEXTS["de"])
    width, height = FORMATS[fmt]
    story = fmt == "story"
    base, accent = _rgb(brand.background), _rgb(brand.accent)
    ink = _text_on(base)
    soft = _mix(ink, base, 0.30)
    image = _background((width, height), base)
    draw = ImageDraw.Draw(image)
    margin = 80
    inner = width - 2 * margin
    draw.rounded_rectangle((28, 28, width - 29, height - 29), radius=36, outline=accent, width=4)

    y = 150 if story else 70
    logo_side = 320 if story else 200
    logo = _logo_image(brand, logo_side, max_width=inner - 40)
    image.paste(logo, ((width - logo.width) // 2, y + (logo_side - logo.height) // 2), logo)
    y += logo_side + (90 if story else 40)

    footer_top = height - (250 if story else 140)
    # Centre the block (kicker, weekday, date, time, venue, place) between logo and footer.
    end_y = _announcement_block(draw, card, texts, y, width, inner, ink, soft, accent, story, measure=True)
    space = (footer_top - (40 if story else 20)) - y
    y += max(0, (space - (end_y - y)) // 2)
    _announcement_block(draw, card, texts, y, width, inner, ink, soft, accent, story, measure=False)

    y = footer_top
    draw.line((width / 2 - 60, y, width / 2 + 60, y), fill=accent, width=3)
    y += 30
    if card.quizmaster:
        font = _font("sans", 38 if story else 32)
        _centered(draw, y, f"{texts['quizmaster']}: {printable(card.quizmaster, 'sans')}", font, ink, width)
        y += font.size + 12
    if card.footer_url:
        font = _font("sans", 28 if story else 24)
        _centered(draw, y, card.footer_url, font, soft, width)

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()



def _announcement_block(draw, card, texts, y, width, inner, ink, soft, accent, story, measure):
    """Draw (or only measure) the middle of the announcement; returns the y below it."""
    def put(top, text, font, fill):
        if not measure:
            _centered(draw, top, text, font, fill, width)

    font, lines = _fit(draw, printable(texts["next"], "sans").upper(), "bold", 48 if story else 40, inner,
                       max_lines=1, min_size=24)
    put(y, lines[0], font, accent)
    y += font.size + (60 if story else 26)

    font, lines = _fit(draw, printable(card.weekday, "serif"), "serif", 150 if story else 112, inner,
                       max_lines=1, min_size=48)
    put(y, lines[0], font, ink)
    y += round(font.size * 1.15)

    font = _font("bold", 96 if story else 72)
    put(y, printable(card.date_label, "bold"), font, ink)
    y += round(font.size * 1.2)

    if card.time_label:
        font = _font("bold", 88 if story else 64)
        put(y, printable(f"{card.time_label} {texts['oclock']}".strip(), "bold"), font, accent)
        y += round(font.size * 1.3)
    y += 40 if story else 10

    font, lines = _fit(draw, printable(card.venue, "sans"), "bold", 52 if story else 40, inner, max_lines=2,
                       min_size=26)
    for line in lines:
        put(y, line, font, ink)
        y += round(font.size * 1.15)
    if card.place:
        font, lines = _fit(draw, printable(card.place, "sans"), "sans", 38 if story else 30, inner, max_lines=2,
                           min_size=22)
        for line in lines:
            put(y, line, font, soft)
            y += round(font.size * 1.2)
    return y
