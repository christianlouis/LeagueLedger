"""QR code redemption: limits, atomic claiming, audit records and points.

Limits per code:
* single-use codes (``max_uses`` NULL/<=1): exactly one redemption,
* multi-use codes: at most ``max_uses`` redemptions in total,
* every code: at most once per team and once per user.

The total limit is enforced with a conditional ``UPDATE ... WHERE use_count <
capacity`` evaluated by the database, the per-team / per-user limits with
unique constraints on ``qr_redemptions``. Both happen in the same transaction,
so two simultaneous scans can never both succeed beyond the limits.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import QRCode, QRRedemption, Team

logger = logging.getLogger(__name__)


class RedemptionRefused(Exception):
    def __init__(self, title: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.title = title
        self.message = message
        self.status_code = status_code


def code_capacity(qr_code: QRCode) -> int:
    return qr_code.max_uses if qr_code.max_uses and qr_code.max_uses > 1 else 1


def code_exhausted(qr_code: QRCode) -> bool:
    if (qr_code.use_count or 0) >= code_capacity(qr_code):
        return True
    # Legacy single-use rows from before use_count existed
    return code_capacity(qr_code) == 1 and bool(qr_code.used)


def already_redeemed_by(db: Session, qr_code: QRCode, user_id: int, team_id: int) -> Optional[str]:
    existing = (
        db.query(QRRedemption)
        .filter(
            QRRedemption.qr_code_id == qr_code.id,
            or_(QRRedemption.user_id == user_id, QRRedemption.team_id == team_id),
        )
        .first()
    )
    if existing is None:
        return None
    return "team" if existing.team_id == team_id else "user"


def redeem(
    db: Session,
    qr_code: QRCode,
    *,
    user_id: int,
    team_id: int,
    league_id: Optional[int],
    client_ip: Optional[str] = None,
    now: Optional[datetime] = None,
) -> QRRedemption:
    """Claim one use of ``qr_code`` for ``team_id`` and write the audit row.

    Does not commit the surrounding transaction's other changes on failure:
    on ``RedemptionRefused`` the session has been rolled back.
    """
    now = now or datetime.now()
    capacity = code_capacity(qr_code)

    who = already_redeemed_by(db, qr_code, user_id, team_id)
    if who == "team":
        raise RedemptionRefused("Already Redeemed", "This code has already been redeemed by your team.")
    if who == "user":
        raise RedemptionRefused("Already Redeemed", "This code has already been redeemed by you.")

    current = func.coalesce(QRCode.use_count, 0)
    conditions = [QRCode.id == qr_code.id, current < capacity]
    if capacity == 1:
        conditions.append(or_(QRCode.used == False, QRCode.used.is_(None)))  # noqa: E712
    claimed = (
        db.query(QRCode)
        .filter(and_(*conditions))
        .update(
            {
                QRCode.use_count: current + 1,
                QRCode.used: (current + 1) >= capacity,
                QRCode.league_id: league_id,
                QRCode.redeemed_by: user_id,
                QRCode.redeemed_at_team: team_id,
                QRCode.redeemed_at: now,
            },
            synchronize_session=False,
        )
    )
    if claimed != 1:
        db.rollback()
        if capacity == 1:
            raise RedemptionRefused("Code Already Used", "This QR code has already been redeemed.")
        raise RedemptionRefused("Code Used Up", "This QR code has reached its maximum number of uses.")

    record = QRRedemption(
        qr_code_id=qr_code.id,
        code=qr_code.code,
        user_id=user_id,
        team_id=team_id,
        league_id=league_id,
        points=code_points(qr_code),
        redeemed_at=now,
        source="qr",
        client_ip=(client_ip or None),
    )
    db.add(record)
    try:
        db.flush()
    except IntegrityError as err:
        # A concurrent request for the same team/user won the race; the
        # rollback also undoes our use_count increment.
        db.rollback()
        raise RedemptionRefused("Already Redeemed", "This code has already been redeemed for this team.") from err
    return record


# --- Points ---------------------------------------------------------------------------

def code_points(qr_code) -> float:
    """Points a redemption of ``qr_code`` books: none for achievement-only codes."""
    if getattr(qr_code, "is_achievement_only", False):
        return 0
    return qr_code.points or 0


def counted_redemption_join(cutoff: Optional[datetime] = None):
    """ON clause for ``Team`` outer-join ``QRRedemption`` (keeps teams with 0 points).

    Redemptions whose code was deleted by an admin keep their audit row but no
    longer count, which matches the old behaviour of deleting a code.
    """
    clause = and_(QRRedemption.team_id == Team.id, QRRedemption.qr_code_id.isnot(None))
    if cutoff is not None:
        clause = and_(clause, QRRedemption.redeemed_at >= cutoff)
    return clause


def team_points(db: Session, team_id: int, since: Optional[datetime] = None) -> float:
    query = db.query(func.coalesce(func.sum(QRRedemption.points), 0)).filter(
        QRRedemption.team_id == team_id, QRRedemption.qr_code_id.isnot(None)
    )
    if since is not None:
        query = query.filter(QRRedemption.redeemed_at >= since)
    return query.scalar() or 0


# --- Backfill -------------------------------------------------------------------------

def backfill_redemptions(db: Session) -> int:
    """Create audit rows for codes redeemed before ``qr_redemptions`` existed.

    Idempotent: only codes that are marked used, have a team and no
    redemption row yet are copied. Returns the number of rows created.
    """
    has_row = db.query(QRRedemption.id).filter(QRRedemption.qr_code_id == QRCode.id).exists()
    legacy = (
        db.query(QRCode)
        .filter(QRCode.used == True, QRCode.redeemed_at_team.isnot(None), ~has_row)  # noqa: E712
        .all()
    )
    for qr_code in legacy:
        db.add(
            QRRedemption(
                qr_code_id=qr_code.id,
                code=qr_code.code,
                user_id=qr_code.redeemed_by,
                team_id=qr_code.redeemed_at_team,
                league_id=qr_code.league_id,
                points=code_points(qr_code),
                redeemed_at=qr_code.redeemed_at or qr_code.created_at or datetime.now(),
                source="backfill",
            )
        )
        if not qr_code.use_count:
            qr_code.use_count = 1
    db.commit()
    if legacy:
        logger.info("Backfilled %d QR redemption audit rows", len(legacy))
    return len(legacy)
