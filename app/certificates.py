"""Certificates (Urkunden) for the halfway champion and the top three of a season (#230).

One A4 landscape page per team, rendered with reportlab (exact text, no image
model) in the look of the league's pub (``VenueBrand`` colours and logo, the
same logo resolution as ``share_image``) and the bundled DM fonts
(SIL Open Font License, see ``app/share_fonts/OFL-*.txt``).

Two kinds:

* ``halfway``: the leader(s) of the halfway table (season start up to and
  including ``Season.halfway_date``). Offered once the halfway date has passed
  and there are results in that window.
* ``season``: places 1-3 of the season table. Final once the season has ended;
  before that (season started, results there) a "provisional" version with a
  watermark is offered as a preview.

Ties: teams that share a place in the table (same league points, quiz points
...) each get a certificate for that place, exactly like the public table.
Guests (league guest list) have no place and get none.

Only quizmasters, publicans of the league and admins may download them
(``can_download_certificates``); there is no public link.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, List, Optional

from sqlalchemy.orm import Session

from .csv_export import can_export_league
from .league_tables import build_tables
from .models import League, Season, User
from .seasons import STAGE_FULL, STAGE_HALFWAY, halfway_date, season_window

KIND_HALFWAY = "halfway"
KIND_SEASON = "season"
KINDS = (KIND_HALFWAY, KIND_SEASON)
MAX_PLACE = {KIND_HALFWAY: 1, KIND_SEASON: 3}
PLACE_TITLES = {1: "1st place", 2: "2nd place", 3: "3rd place"}

# Text on the certificate (msgids, translated with the reader's language).
TEXT_TITLE = "Certificate"
TEXT_HALFWAY = "Halfway champion"
TEXT_SEASON_WINNER = "Season champion"
TEXT_AWARDED = "is awarded to"
TEXT_HALFWAY_LINE = "Top of the table at the halfway point (until %(date)s) with %(points)s league points"
TEXT_SEASON_LINE = "%(place)s in the season table with %(points)s league points"
TEXT_PROVISIONAL = "Provisional"
TEXT_PROVISIONAL_NOTE = "Preview: the season is still running, the table as of %(date)s"
TEXT_QUIZMASTER = "Quizmaster"
TEXT_PLACE_DATE = "Place, date"
TEXT_FILE = "Certificates"


def can_download_certificates(db: Session, user: Optional[User], league: Optional[League]) -> bool:
    """Admins, quizmasters of the league and publicans of one of its venues/pubs."""
    return can_export_league(db, user, league)


@dataclass
class Certificate:
    kind: str
    team_id: int
    team: str
    place: int
    league_points: object
    quiz_points: object

    @property
    def printed_team(self) -> str:
        """The team name as the certificate font draws it (Łódź -> Lodz, no emoji)."""
        from .share_image import printable

        return printable(self.team, "bold")

    @property
    def name_differs(self) -> bool:
        return self.printed_team != " ".join((self.team or "").split())


@dataclass
class CertificateSet:
    """The certificates of one kind for one season, with their state."""
    kind: str
    season: Season
    available: bool = False
    provisional: bool = False
    reference_date: Optional[date] = None   # halfway date / season end / today (provisional)
    reason: Optional[str] = None            # why not available (msgid)
    certificates: List[Certificate] = field(default_factory=list)


def _today(today: Optional[date]) -> date:
    if today is not None:
        return today
    from .showcase import local_today

    return local_today()


def certificate_set(db: Session, league: League, season: Season, kind: str,
                    today: Optional[date] = None) -> CertificateSet:
    """Which teams get a certificate of ``kind`` for ``season`` (ties included)."""
    if kind not in KINDS:
        raise ValueError(kind)
    today = _today(today)
    result = CertificateSet(kind=kind, season=season)
    if kind == KIND_HALFWAY:
        end = halfway_date(season)
        if end >= season.end_date:
            result.reason = "This season has no separate halfway table."
            return result
        if end >= today:
            result.reason = "Available after the halfway date (%(date)s)."
            result.reference_date = end
            return result
        stage = STAGE_HALFWAY
        result.reference_date = end
    else:
        if season.start_date > today:
            result.reason = "The season has not started yet."
            return result
        stage = STAGE_FULL
        if season.end_date < today:
            result.reference_date = season.end_date
        else:
            result.provisional = True
            result.reference_date = today

    tables = build_tables(db, league, season_window(season, stage), include_players=False)
    for entry in tables["teams"]:
        rank = entry.get("rank")
        if rank is None or rank > MAX_PLACE[kind] or not entry.get("quiz_nights"):
            continue
        result.certificates.append(Certificate(kind=kind, team_id=entry["id"], team=entry["name"], place=rank,
                                               league_points=entry["league_points"],
                                               quiz_points=entry["quiz_points"]))
    result.available = bool(result.certificates)
    if not result.available:
        result.reason = "No results in this period yet."
    return result


def certificate_sets(db: Session, league: League, season: Season, today: Optional[date] = None) -> List[CertificateSet]:
    return [certificate_set(db, league, season, kind, today) for kind in KINDS]


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #

FONT_NAMES = {"serif": "LLDMSerif", "sans": "LLDMSans", "bold": "LLDMSansBold"}
_FONTS_READY = False


def _register_fonts() -> bool:
    """Register the bundled DM fonts with reportlab once; False -> fall back to Helvetica."""
    global _FONTS_READY
    if _FONTS_READY:
        return True
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    from .share_image import FONT_DIR, FONT_FILES

    try:
        for kind, name in FONT_NAMES.items():
            pdfmetrics.registerFont(TTFont(name, os.path.join(FONT_DIR, FONT_FILES[kind])))
    except Exception:  # pragma: no cover - font files missing in a broken install
        return False
    _FONTS_READY = True
    return True


def _hex(value: str) -> tuple:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _luminance(rgb: tuple) -> float:
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _mix(a: tuple, b: tuple, share: float) -> tuple:
    return tuple(x + (y - x) * share for x, y in zip(a, b, strict=True))


def format_date(value: Optional[date], lang: str) -> str:
    if value is None:
        return ""
    return value.strftime("%d.%m.%Y") if lang == "de" else value.strftime("%d %b %Y").lstrip("0")


@dataclass
class CertificateContext:
    league: str
    season: str
    venue: Optional[str] = None


def render_certificates_pdf(certificates: List[Certificate], context: CertificateContext, brand, lang: str,
                            translate: Callable[[str], str], provisional: bool = False,
                            reference_date: Optional[date] = None) -> bytes:
    """One A4 landscape page per certificate. ``brand`` is a ``share_image.Brand``."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    from .share_image import DEFAULT_ACCENT, DEFAULT_BACKGROUND, _logo_image, format_points, printable

    fonts_ok = _register_fonts()
    serif = FONT_NAMES["serif"] if fonts_ok else "Times-Roman"
    sans = FONT_NAMES["sans"] if fonts_ok else "Helvetica"
    bold = FONT_NAMES["bold"] if fonts_ok else "Helvetica-Bold"

    def clean(text: Optional[str], kind: str = "sans") -> str:
        return printable(text or "", kind) if fonts_ok else (text or "")

    background = _hex(getattr(brand, "background", None) or DEFAULT_BACKGROUND)
    accent = _hex(getattr(brand, "accent", None) or DEFAULT_ACCENT)
    paper = (0.992, 0.980, 0.945)
    ink = (0.09, 0.11, 0.10)
    soft = (0.35, 0.37, 0.36)
    # The team name is printed in the venue colour unless that is too light on paper.
    headline = background if _luminance(background) < 0.45 else ink
    frame_ink = (1, 1, 1) if _luminance(background) < 0.35 else ink

    logo_png = io.BytesIO()
    _logo_image(brand, 600, max_width=1400).save(logo_png, format="PNG")
    logo = ImageReader(io.BytesIO(logo_png.getvalue()))
    logo_w_px, logo_h_px = logo.getSize()

    page_w, page_h = landscape(A4)
    frame = 11 * mm
    inner_left, inner_right = frame + 14 * mm, page_w - frame - 14 * mm
    centre = page_w / 2

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(page_w, page_h))
    pdf.setTitle(f"{translate(TEXT_FILE)} {context.league} {context.season}")
    pdf.setAuthor("LeagueLedger")
    pdf.setSubject(", ".join(c.team for c in certificates))

    def fit(text: str, font: str, size: float, max_width: float, minimum: float = 14) -> float:
        while size > minimum and pdf.stringWidth(text, font, size) > max_width:
            size -= 1
        return size

    def shorten(text: str, font: str, size: float, max_width: float) -> str:
        if pdf.stringWidth(text, font, size) <= max_width:
            return text
        while text and pdf.stringWidth(text + "…", font, size) > max_width:
            text = text[:-1]
        return text.rstrip() + "…"

    def centred(text: str, font: str, size: float, y: float, colour: tuple) -> None:
        pdf.setFillColorRGB(*colour)
        pdf.setFont(font, size)
        pdf.drawCentredString(centre, y, text)

    league_line = " · ".join(part for part in (clean(context.league), clean(context.season)) if part)
    date_label = format_date(reference_date, lang)
    venue = clean(context.venue) if context.venue else ""

    for cert in certificates:
        # Paper and frame in the venue colours.
        pdf.setFillColorRGB(*paper)
        pdf.rect(0, 0, page_w, page_h, stroke=0, fill=1)
        pdf.setFillColorRGB(*background)
        pdf.rect(0, 0, page_w, frame, stroke=0, fill=1)
        pdf.rect(0, page_h - frame, page_w, frame, stroke=0, fill=1)
        pdf.rect(0, 0, frame, page_h, stroke=0, fill=1)
        pdf.rect(page_w - frame, 0, frame, page_h, stroke=0, fill=1)
        pdf.setStrokeColorRGB(*accent)
        pdf.setLineWidth(2.2)
        pdf.rect(frame + 4 * mm, frame + 4 * mm, page_w - 2 * frame - 8 * mm, page_h - 2 * frame - 8 * mm,
                 stroke=1, fill=0)
        pdf.setLineWidth(0.6)
        pdf.rect(frame + 6 * mm, frame + 6 * mm, page_w - 2 * frame - 12 * mm, page_h - 2 * frame - 12 * mm,
                 stroke=1, fill=0)
        # League name small in the top frame.
        pdf.setFillColorRGB(*frame_ink)
        pdf.setFont(sans, 8)
        pdf.drawCentredString(centre, page_h - frame + 3.8 * mm, shorten(league_line.upper(), sans, 8,
                                                                         page_w - 2 * frame))

        if provisional:
            pdf.saveState()
            pdf.setFillColorRGB(*_mix(paper, (0.55, 0.55, 0.55), 0.22))
            pdf.translate(centre, page_h / 2)
            pdf.rotate(28)
            mark = clean(translate(TEXT_PROVISIONAL), "bold").upper()
            pdf.setFont(bold, fit(mark, bold, 120, page_w * 0.85, 40))
            pdf.drawCentredString(0, -40, mark)
            pdf.restoreState()

        # Logo
        y = page_h - frame - 14 * mm
        logo_h = 34 * mm
        logo_w = min(logo_h * logo_w_px / max(logo_h_px, 1), 110 * mm)
        logo_h = logo_w * logo_h_px / max(logo_w_px, 1)
        y -= logo_h
        pdf.drawImage(logo, centre - logo_w / 2, y, width=logo_w, height=logo_h, mask="auto")

        y -= 17 * mm
        centred(clean(translate(TEXT_TITLE), "serif"), serif, 46, y, ink)
        y -= 11 * mm
        if cert.kind == KIND_HALFWAY:
            award = translate(TEXT_HALFWAY)
        elif cert.place == 1:
            award = translate(TEXT_SEASON_WINNER)
        else:
            award = translate(PLACE_TITLES.get(cert.place, ""))
        award = clean(award, "bold").upper()
        centred(award, bold, fit(award, bold, 20, inner_right - inner_left), y, accent if _luminance(accent) < 0.5
                else _mix(accent, ink, 0.45))
        y -= 9 * mm
        centred(clean(translate(TEXT_AWARDED)), sans, 12, y, soft)

        name = clean(cert.team, "bold")
        size = fit(name, bold, 44, inner_right - inner_left, 20)
        name = shorten(name, bold, size, inner_right - inner_left)
        y -= 16 * mm
        centred(name, bold, size, y, headline)
        y -= 4 * mm
        pdf.setStrokeColorRGB(*accent)
        pdf.setLineWidth(1.4)
        pdf.line(centre - 35 * mm, y, centre + 35 * mm, y)

        points = format_points(cert.league_points, lang)
        if cert.kind == KIND_HALFWAY:
            line = translate(TEXT_HALFWAY_LINE) % {"date": date_label, "points": points}
        else:
            line = translate(TEXT_SEASON_LINE) % {"place": translate(PLACE_TITLES.get(cert.place, "")),
                                                   "points": points}
        line = clean(line)
        y -= 10 * mm
        centred(line, sans, fit(line, sans, 14, inner_right - inner_left, 9), y, ink)
        y -= 7 * mm
        centred(shorten(league_line, sans, 12, inner_right - inner_left), sans, 12, y, soft)
        if provisional:
            note = clean(translate(TEXT_PROVISIONAL_NOTE) % {"date": date_label})
            y -= 6 * mm
            centred(note, sans, fit(note, sans, 10, inner_right - inner_left, 7), y, soft)

        # Signature block: place/date on the left, quizmaster signature on the right.
        base = frame + 22 * mm
        col_w = 80 * mm
        left_x = inner_left + 10 * mm
        right_x = inner_right - 10 * mm - col_w
        pdf.setStrokeColorRGB(*ink)
        pdf.setLineWidth(0.7)
        pdf.line(left_x, base, left_x + col_w, base)
        pdf.line(right_x, base, right_x + col_w, base)
        pdf.setFillColorRGB(*ink)
        pdf.setFont(sans, 11)
        filled = ", ".join(part for part in (venue, format_date(reference_date if not provisional else None, lang))
                           if part)
        if filled:
            pdf.drawCentredString(left_x + col_w / 2, base + 2.5 * mm, shorten(filled, sans, 11, col_w))
        pdf.setFillColorRGB(*soft)
        pdf.setFont(sans, 9)
        pdf.drawCentredString(left_x + col_w / 2, base - 4.5 * mm, clean(translate(TEXT_PLACE_DATE)))
        pdf.drawCentredString(right_x + col_w / 2, base - 4.5 * mm, clean(translate(TEXT_QUIZMASTER)))
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def file_name(league: League, season: Season, kind: str, team: Optional[str] = None) -> str:
    from .csv_export import _slug, league_file_slug

    parts = [league_file_slug(league), _slug(season.name, f"season-{season.id}"),
             "halbzeit" if kind == KIND_HALFWAY else "saison"]
    if team:
        parts.append(_slug(team, "team"))
    return "urkunde-" + "-".join(parts) + ".pdf"
