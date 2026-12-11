"""Inbound, HMAC-signed pub subscription entitlements from KaufDeinQuiz (#221).

Contract: docs/integrations/entitlements.md
"""
import json
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..entitlements import EntitlementConflict, apply_entitlement, configured_secrets
from ..models import Pub
from ..quiz_results import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify_signature

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 16 * 1024


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class PubPayload(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    city: Optional[str] = Field(default=None, max_length=100)
    website: Optional[str] = Field(default=None, max_length=255)


class EntitlementPayload(BaseModel):
    event_id: str = Field(min_length=1, max_length=120)
    source: str = Field(default="quizarium", min_length=1, max_length=30, pattern=r"^[a-z0-9_.-]+$")
    subscription_ref: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    plan: Literal["subscription"] = "subscription"
    status: Literal["active", "frozen"]
    pub: PubPayload
    issued_at: datetime


def error(status: int, code: str, detail=None) -> JSONResponse:
    body = {"status": "error", "error": code}
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(status_code=status, content=body)


def _log_conflict(db: Session, payload: EntitlementPayload) -> None:
    pub = db.query(Pub).filter(func.lower(Pub.name) == " ".join(payload.pub.name.split()).casefold()).first()
    logger.warning(
        "Entitlement conflict: pub name %r is taken by pub id %s. To link it, enter subscription ref %s "
        "on /admin/pubs/%s.", payload.pub.name, pub.id if pub else "?", payload.subscription_ref,
        pub.id if pub else "<id>",
    )


@router.post("/v1/entitlements")
async def receive_entitlement(request: Request, db: Session = Depends(get_db)):
    secrets = configured_secrets()
    if not secrets:
        return error(503, "webhook_disabled")

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return error(413, "payload_too_large")

    signature_error = verify_signature(
        secrets,
        request.headers.get(TIMESTAMP_HEADER),
        request.headers.get(SIGNATURE_HEADER),
        body,
    )
    if signature_error:
        return error(401, signature_error)

    try:
        payload = EntitlementPayload.model_validate(json.loads(body))
    except (ValueError, ValidationError) as exc:
        detail = exc.errors(include_url=False, include_context=False) if isinstance(exc, ValidationError) else None
        return error(422, "invalid_payload", json.loads(json.dumps(detail, default=str)) if detail else None)

    def apply():
        return apply_entitlement(
            db,
            event_id=payload.event_id,
            subscription_ref=payload.subscription_ref,
            status=payload.status,
            pub_name=payload.pub.name,
            city=payload.pub.city,
            website=payload.pub.website,
            issued_at=payload.issued_at,
        )

    try:
        result = apply()
        db.commit()
    except EntitlementConflict as exc:
        db.rollback()
        _log_conflict(db, payload)
        return JSONResponse(status_code=409, content={"status": "conflict", "reason": exc.reason})
    except ValueError as exc:
        db.rollback()
        return error(422, "invalid_payload", str(exc))
    except IntegrityError:
        # A concurrent delivery for the same subscription won the race: retry once.
        db.rollback()
        try:
            result = apply()
            db.commit()
        except EntitlementConflict as exc:
            db.rollback()
            return JSONResponse(status_code=409, content={"status": "conflict", "reason": exc.reason})

    logger.info("Entitlement %s for pub %s: %s (%s)", payload.event_id,
                result.pub.slug if result.pub else "-", result.state, payload.status)
    return JSONResponse(
        status_code=201 if result.state == "created" else 200,
        content={
            "status": result.state,
            "plan_status": result.pub.plan_status if result.pub else payload.status,
            "pub": {"slug": result.pub.slug} if result.pub else None,
            "league": {"slug": result.league.slug} if result.league else None,
        },
    )
