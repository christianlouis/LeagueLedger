"""Winner cards (#261): one QR code per prize of a quiz night, printed many times.

At the end of a night the quizmaster hands the 1st, 2nd and 3rd placed teams
and the winner of the estimate question a stack of identical business cards,
one per player. All cards of a prize carry the same code:

* the first scan binds the code to a team (a new one or an existing one,
  ``team_claim.resolve_team_choice``) and books the code's points and
  achievement once, through the normal redemption (``redemptions.redeem``);
* every later scan of the same code makes the scanning player a member of
  that team and puts them on the night's player list. No further points.

The season table counts the places from the score sheet; the place cards
register the team and its players. The estimate card is a luck prize of its
own: an achievement (shown as the "Estimate ace" badge) instead of points.
Change ``PRIZE_POINTS`` for a bonus-points variant.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Event, EventPlayer, QRCode, Team, TeamMembership, User
from .players import record_user_attendance
from .quiz_results import STATUS_CANCELLED, can_edit_event, can_enter_results, event_placements
from .redemptions import code_capacity

# key -> (title msgid, place on the score sheet or None, achievement msgid or None)
PRIZES = (
    ("first", "1st place", 1, None),
    ("second", "2nd place", 2, None),
    ("third", "3rd place", 3, None),
    ("estimate", "Estimate question", None, "Won the estimate question"),
)
PRIZE_KEYS = tuple(prize[0] for prize in PRIZES)
PRIZE_TITLES = {key: title for key, title, _, _ in PRIZES}
PRIZE_PLACES = {key: place for key, _, place, _ in PRIZES if place}

# League points come from the score sheet; the cards carry none. For a bonus
# variant set e.g. {"first": 3, "second": 2, "third": 1, "estimate": 1}.
PRIZE_POINTS: Dict[str, float] = {"first": 0, "second": 0, "third": 0, "estimate": 0}

CARD_MAX_USES = 12       # players per team who can join with one card
CARD_VALID_DAYS = 14     # days after the night the cards still work
CARDS_PER_PRIZE = 10     # one A4 sheet (2 x 5 business cards) per prize

INSTRUCTION = "Scan, create your team, everyone in the team scans for themselves."


class WinnerCardError(Exception):
    def __init__(self, title: str, message: str, status_code: int = 409, **params):
        super().__init__(message)
        self.title = title
        self.message = message
        self.params = params
        self.status_code = status_code


def is_winner_card(qr_code: Optional[QRCode]) -> bool:
    return bool(qr_code is not None and qr_code.prize in PRIZE_KEYS)


def can_print_winner_cards(db: Session, user: Optional[User], event: Optional[Event]) -> bool:
    """Whoever may enter or correct the night's results (also for webhook nights)."""
    if user is None or event is None or event.status == STATUS_CANCELLED or not event.league_id:
        return False
    return can_edit_event(db, user, event) or can_enter_results(db, user, event.league_id, event.location or "")


def card_expiry(event: Event) -> datetime:
    return datetime.combine(event.event_date.date() + timedelta(days=CARD_VALID_DAYS), time.max.replace(microsecond=0))


def event_cards(db: Session, event: Event) -> List[QRCode]:
    cards = db.query(QRCode).filter(QRCode.event_id == event.id, QRCode.prize.in_(PRIZE_KEYS)).all()
    return sorted(cards, key=lambda card: PRIZE_KEYS.index(card.prize))


def ensure_winner_cards(db: Session, event: Event) -> List[QRCode]:
    """The night's four cards, created on first use (idempotent, commits)."""
    from .views.qr import new_redeem_code

    existing = {card.prize for card in event_cards(db, event)}
    for key, title, _, achievement in PRIZES:
        if key in existing:
            continue
        card = QRCode(
            code=new_redeem_code(),
            league_id=event.league_id,
            event_id=event.id,
            prize=key,
            title=title,
            points=PRIZE_POINTS.get(key, 0),
            achievement_name=achievement,
            is_achievement_only=False,
            max_uses=CARD_MAX_USES,
            expires_at=card_expiry(event),
        )
        try:
            with db.begin_nested():
                db.add(card)
                db.flush()
        except IntegrityError:
            # A second click (another tab) created this prize a moment ago.
            pass
    db.commit()
    return event_cards(db, event)


# --- Results vs. cards ---------------------------------------------------------------

def place_team_ids(event: Event, place: int) -> set:
    return {result.team_id for result, placement, _ in event_placements(event) if placement == place}


def placement_mismatch(event: Optional[Event], card: QRCode, team_id: Optional[int]) -> Optional[dict]:
    """Notice when a place card went to a team that is not on that place.

    ``None`` without results yet, for the estimate card, or when it matches.
    """
    place = PRIZE_PLACES.get(card.prize or "")
    if event is None or place is None or team_id is None or not event.results:
        return None
    expected = place_team_ids(event, place)
    if team_id in expected:
        return None
    names = sorted(result.team.name for result in event.results if result.team_id in expected and result.team)
    return {"prize": PRIZE_TITLES[card.prize], "place": place, "expected": ", ".join(names)}


def card_warnings(db: Session, events: List[Event]) -> Dict[int, List[dict]]:
    """Per event id: bound place cards whose team is not on that place in the results."""
    ids = [event.id for event in events if event.results]
    if not ids:
        return {}
    by_id = {event.id: event for event in events}
    warnings: Dict[int, List[dict]] = {}
    cards = (
        db.query(QRCode)
        .filter(QRCode.event_id.in_(ids), QRCode.prize.in_(tuple(PRIZE_PLACES)), QRCode.bound_team_id.isnot(None))
        .all()
    )
    for card in sorted(cards, key=lambda c: PRIZE_KEYS.index(c.prize)):
        mismatch = placement_mismatch(by_id[card.event_id], card, card.bound_team_id)
        if mismatch:
            mismatch["team"] = card.bound_team.name if card.bound_team else "?"
            warnings.setdefault(card.event_id, []).append(mismatch)
    return warnings


# --- Scanning ---------------------------------------------------------------------------

def other_team_tonight(db: Session, event: Optional[Event], user: User, team_id: int) -> Optional[Team]:
    """The team ``user`` already plays for at ``event``, if it is not ``team_id``."""
    if event is None:
        return None
    player = (
        db.query(EventPlayer)
        .filter(EventPlayer.event_id == event.id, EventPlayer.user_id == user.id, EventPlayer.team_id != team_id)
        .first()
    )
    return player.team if player is not None else None


def refuse_other_team(db: Session, qr_code: QRCode, user: User, team_id: int) -> None:
    other = other_team_tonight(db, qr_code.event, user, team_id)
    if other is not None:
        raise WinnerCardError(
            "Already playing for another team",
            "You are already playing for team “%(team)s” tonight. One player, one team per night: "
            "ask the quizmaster if this is wrong.",
            team=other.name,
        )


def bind_card(db: Session, qr_code: QRCode, team: Team) -> bool:
    """Bind an unbound card to ``team``; False if another scan bound it first."""
    claimed = (
        db.query(QRCode)
        .filter(and_(QRCode.id == qr_code.id, QRCode.bound_team_id.is_(None)))
        .update({QRCode.bound_team_id: team.id}, synchronize_session=False)
    )
    return claimed == 1


@dataclass
class JoinResult:
    team: Team
    joined: bool        # became a member just now
    already_done: bool  # scanned before: member and on tonight's list already


def join_bound_team(db: Session, qr_code: QRCode, user: User) -> JoinResult:
    """Make ``user`` a member of the card's team and book them for the night (caller commits)."""
    team = db.get(Team, qr_code.bound_team_id)
    if team is None:
        raise WinnerCardError("Invalid Code", "This QR code is invalid or does not exist.", status_code=404)
    refuse_other_team(db, qr_code, user, team.id)
    member = db.query(TeamMembership).filter(
        TeamMembership.user_id == user.id, TeamMembership.team_id == team.id
    ).first()
    attending = qr_code.event is None or db.query(EventPlayer.id).filter(
        EventPlayer.event_id == qr_code.event_id, EventPlayer.user_id == user.id, EventPlayer.team_id == team.id
    ).first() is not None
    if member is not None and attending:
        return JoinResult(team=team, joined=False, already_done=True)

    # One use per new player, up to max_uses (same guarded UPDATE as redemptions).
    current = func.coalesce(QRCode.use_count, 0)
    used = (
        db.query(QRCode)
        .filter(QRCode.id == qr_code.id, current < code_capacity(qr_code))
        .update({QRCode.use_count: current + 1}, synchronize_session=False)
    )
    if used != 1:
        db.rollback()
        raise WinnerCardError("Code Used Up", "This QR code has reached its maximum number of uses.")

    joined = False
    if member is None:
        from .team_claim import _is_claimable, _make_captain

        if _is_claimable(db, team):
            _make_captain(db, user, team)
        else:
            db.add(TeamMembership(user_id=user.id, team_id=team.id))
            db.flush()
        joined = True
    if qr_code.event is not None:
        record_user_attendance(db, qr_code.event, user, team.id, source="qr")
    return JoinResult(team=team, joined=joined, already_done=False)


def estimate_card_nights(db: Session, team_id: int) -> List[dict]:
    """Nights the team won the estimate card (for the "Estimate ace" badge)."""
    rows = (
        db.query(Event.id, Event.event_date)
        .join(QRCode, QRCode.event_id == Event.id)
        .filter(QRCode.prize == "estimate", QRCode.bound_team_id == team_id, Event.status != STATUS_CANCELLED)
        .all()
    )
    return [{"event_id": event_id, "date": event_date} for event_id, event_date in rows]


# --- PDF ----------------------------------------------------------------------------------

CARD_W_MM, CARD_H_MM = 85, 55
COLUMNS, ROWS = 2, 5


def _hex_rgb(value: str) -> tuple:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _text_color(rgb: tuple) -> tuple:
    luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    return (0.08, 0.08, 0.08) if luminance > 0.6 else (1, 1, 1)


def render_cards_pdf(event: Event, cards: List[QRCode], base_url: str, translate, brand=None,
                     copies: int = CARDS_PER_PRIZE) -> bytes:
    """A4 sheets of 85 x 55 mm business cards, one sheet per prize.

    ``translate`` maps a msgid to the reader's language; ``brand`` is a
    ``share_image.Brand`` (venue colours and logo) or ``None``.
    """
    import qrcode
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader, simpleSplit
    from reportlab.pdfgen import canvas

    from .share_image import DEFAULT_ACCENT, DEFAULT_BACKGROUND

    background = _hex_rgb(getattr(brand, "background", None) or DEFAULT_BACKGROUND)
    accent = _hex_rgb(getattr(brand, "accent", None) or DEFAULT_ACCENT)
    ink = _text_color(background)
    # The prize title is printed in the venue colour, unless that is too light for white paper.
    title_color = background if ink == (1, 1, 1) else (0.1, 0.1, 0.1)
    logo = None
    if brand is not None and getattr(brand, "logo_png", None):
        try:
            logo = ImageReader(io.BytesIO(brand.logo_png))
        except Exception:  # pragma: no cover - broken image in the database
            logo = None

    league = event.league.name if event.league else "LeagueLedger"
    venue = event.location or event.name or ""
    date_label = event.event_date.strftime("%d.%m.%Y")
    instruction = translate(INSTRUCTION)

    page_w, page_h = A4
    card_w, card_h = CARD_W_MM * mm, CARD_H_MM * mm
    left = (page_w - COLUMNS * card_w) / 2
    bottom = (page_h - ROWS * card_h) / 2
    band = 13 * mm
    pad = 4 * mm
    qr_side = card_h - band - 2 * mm
    text_w = card_w - qr_side - pad - 2 * mm

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle(f"{translate('Winner cards')} {venue} {date_label}")
    pdf.setAuthor("LeagueLedger")

    for card in cards:
        url = f"{base_url.rstrip('/')}/redeem/{card.code}"
        image = qrcode.make(url, box_size=10, border=1)
        png = io.BytesIO()
        image.save(png, format="PNG")
        qr_image = ImageReader(io.BytesIO(png.getvalue()))
        title = translate(PRIZE_TITLES[card.prize])
        title_size = 17
        while title_size > 10 and pdf.stringWidth(title, "Helvetica-Bold", title_size) > text_w:
            title_size -= 0.5

        for index in range(copies):
            col, row = index % COLUMNS, index // COLUMNS
            x = left + col * card_w
            y = page_h - bottom - (row + 1) * card_h

            # Top band in the venue colours: logo (if any) and league name.
            pdf.setFillColorRGB(*background)
            pdf.rect(x, y + card_h - band, card_w, band, stroke=0, fill=1)
            text_x = x + pad
            if logo is not None:
                logo_h = band - 3 * mm
                width, height = logo.getSize()
                logo_w = min(logo_h * width / max(height, 1), 28 * mm)
                pdf.drawImage(logo, x + pad, y + card_h - band + 1.5 * mm, width=logo_w, height=logo_h,
                              preserveAspectRatio=True, mask="auto")
                text_x += logo_w + 2 * mm
            pdf.setFillColorRGB(*ink)
            pdf.setFont("Helvetica-Bold", 9)
            name = league
            while name and pdf.stringWidth(name, "Helvetica-Bold", 9) > x + card_w - pad - text_x:
                name = name[:-1]
            pdf.drawString(text_x, y + card_h - band / 2 - 3, name)

            # QR code on the right, text on the left.
            pdf.drawImage(qr_image, x + card_w - qr_side - 1 * mm, y + 1 * mm, width=qr_side, height=qr_side)
            pdf.setFillColorRGB(*title_color)
            pdf.setFont("Helvetica-Bold", title_size)
            pdf.drawString(x + pad, y + card_h - band - 9 * mm, title)
            pdf.setFillColorRGB(*accent)
            pdf.rect(x + pad, y + card_h - band - 11 * mm, 14 * mm, 0.8 * mm, stroke=0, fill=1)
            pdf.setFillColorRGB(0.2, 0.2, 0.2)
            pdf.setFont("Helvetica", 8)
            line_y = y + card_h - band - 15.5 * mm
            for line in simpleSplit(f"{date_label} · {venue}", "Helvetica", 8, text_w)[:2]:
                pdf.drawString(x + pad, line_y, line)
                line_y -= 3.6 * mm
            pdf.setFont("Helvetica-Oblique", 7.5)
            lines = simpleSplit(instruction, "Helvetica-Oblique", 7.5, text_w)[:4]
            line_y = y + 3 * mm + (len(lines) - 1) * 3.3 * mm
            for line in lines:
                pdf.drawString(x + pad, line_y, line)
                line_y -= 3.3 * mm

            # Cutting guide.
            pdf.setStrokeColorRGB(0.75, 0.75, 0.75)
            pdf.setLineWidth(0.3)
            pdf.rect(x, y, card_w, card_h, stroke=1, fill=0)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()
