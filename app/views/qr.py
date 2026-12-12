#!/usr/bin/env python3
"""
Generate QR codes for top teams (quiz master).
"""
import qrcode
import io
import math
import os
import secrets
from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, Request, Form, HTTPException, Query
from fastapi.responses import StreamingResponse, HTMLResponse, FileResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as ReportLabImage
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch, cm
from reportlab.lib.enums import TA_CENTER
from pydantic import BaseModel

from .. import admin_audit
from ..base_url import public_base_url
from ..db import SessionLocal
from ..pubs import league_frozen
from ..models import QRCode, QRRedemption, QRSet, Event, TeamAchievement, User
from ..league_context import get_active_leagues, parse_league_id, resolve_selected_league
from ..quiz_results import STATUS_CANCELLED, is_trial_night, not_trial_night
from ..templates_config import templates
from ..auth.permissions import get_admin_user
from .admin_leagues import get_csrf_token, verify_csrf_token
from ..security_config import get_secret_key, sign_value, verify_signature

# Every route in this module mints, lists or re-links point-bearing codes and
# is therefore admin-only. The only public route (/code/{code}) lives on a
# separate router below and merely renders a QR image for a given string.
router = APIRouter(dependencies=[Depends(get_admin_user)])
public_router = APIRouter()

ADMIN_LINK_PURPOSE = "qrset-admin-link"


def new_redeem_code() -> str:
    """Unguessable redemption code (256 bits from the OS CSPRNG)."""
    return secrets.token_urlsafe(32)


def make_admin_code(set_id: int) -> str:
    """Admin link code bound to a QR set via HMAC(SECRET_KEY)."""
    signature = sign_value(get_secret_key(), ADMIN_LINK_PURPOSE, str(set_id))
    return f"admin-{set_id}-{signature}"


def parse_admin_code(admin_code: str) -> int:
    """Return the set id of a correctly signed admin code, else raise 403."""
    parts = admin_code.split("-")
    if len(parts) != 3 or parts[0] != "admin":
        raise HTTPException(status_code=400, detail="Invalid admin code")
    try:
        set_id = int(parts[1])
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid admin code")
    if not verify_signature(get_secret_key(), ADMIN_LINK_PURPOSE, str(set_id), parts[2]):
        raise HTTPException(status_code=403, detail="Invalid admin code")
    return set_id


def wants_html(request: Request) -> bool:
    """A plain browser form post (not ``fetch`` / an API client asking for JSON)."""
    return "text/html" in request.headers.get("accept", "")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Models for request validation
class QRSetRequest(BaseModel):
    name: str
    description: Optional[str] = None


class QRCodeRequest(BaseModel):
    title: str
    points: float
    achievement_name: Optional[str] = None
    is_achievement_only: bool = False
    max_uses: Optional[int] = None
    description: Optional[str] = None


@router.get("/", response_class=HTMLResponse)
async def qr_dashboard(request: Request, db: Session = Depends(get_db)):
    """QR code management dashboard."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
    
    league_id = request.query_params.get("league_id")
    selected_league = resolve_selected_league(db, parse_league_id(league_id))
    leagues = get_active_leagues(db)

    # Get QR sets and events for the selected league
    qr_sets = db.query(QRSet).filter(QRSet.league_id == selected_league.id).all()
    
    # Cancelled nights and setup-wizard trial nights cannot get QR codes.
    events = db.query(Event).filter(Event.league_id == selected_league.id,
                                    Event.status != STATUS_CANCELLED, not_trial_night()).all()
    
    return templates.TemplateResponse("qr/dashboard.html", {
        "request": request,
        "csrf_token": get_csrf_token(request),
        "qr_sets": qr_sets,
        "events": events,
        "leagues": leagues,
        "selected_league": selected_league,
        "user": user  # Add user to the context
    })


@router.post("/sets")
async def create_qr_set(
    request: Request,
    db: Session = Depends(get_db)
):
    """Create a new QR set."""
    # Process form data
    form_data = await request.form()
    verify_csrf_token(request, form_data.get("csrf_token"))
    name = form_data.get("name")
    description = form_data.get("description", "")
    league_id = form_data.get("league_id")
    selected_league = resolve_selected_league(db, parse_league_id(league_id))
    
    if not name:
        raise HTTPException(status_code=400, detail="Set name is required")
    
    # Create QR set
    qr_set = QRSet(name=name, description=description, league_id=selected_league.id)
    db.add(qr_set)
    admin_audit.audit(db, request.user, admin_audit.CREATE, qr_set, admin_audit.created(qr_set))
    db.commit()
    db.refresh(qr_set)
    
    if wants_html(request):
        return RedirectResponse(f"/qr/sets/{qr_set.id}", status_code=303)
    return {"id": qr_set.id, "name": qr_set.name, "message": f"QR Set '{name}' created successfully"}


@router.get("/sets/{set_id}", response_class=HTMLResponse)
async def view_qr_set(request: Request, set_id: int, db: Session = Depends(get_db)):
    """View details of a QR set."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
    
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")
    
    # Get all QR codes in this set
    qr_codes = db.query(QRCode).filter(QRCode.qr_set_id == set_id).all()
    
    return templates.TemplateResponse("qr/set_detail.html", {
        "request": request,
        "qr_set": qr_set,
        "qr_codes": qr_codes,
        "csrf_token": get_csrf_token(request),
        "base_url": public_base_url(request),
        "user": user  # Add user to the context
    })


@router.post("/sets/{set_id}/codes")
async def add_qr_code_to_set(
    request: Request,
    set_id: int,
    db: Session = Depends(get_db)
):
    """Add a QR code to a set."""
    form_data = await request.form()
    verify_csrf_token(request, form_data.get("csrf_token"))

    # Check if set exists
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")

    title = form_data.get("title")
    try:
        points = float(form_data.get("points") or 0)
    except ValueError:
        raise HTTPException(status_code=400, detail="Points must be a number")
    if not math.isfinite(points) or points < 0:
        raise HTTPException(status_code=400, detail="Points must be zero or more")
    achievement_name = form_data.get("achievement_name")
    is_achievement_only = form_data.get("is_achievement_only", "").lower() in ("true", "yes", "1", "on")
    if is_achievement_only:
        points = 0  # the flag means "no points"; redemption enforces it too (app/redemptions.py)
    description = form_data.get("description", "")
    
    # Generate a unique code
    code_str = new_redeem_code()
    
    # Create QR code
    qr_code = QRCode(
        league_id=qr_set.league_id,
        code=code_str,
        title=title,
        points=points,
        qr_set_id=set_id,
        achievement_name=achievement_name,
        is_achievement_only=is_achievement_only,
        description=description
    )
    
    db.add(qr_code)
    admin_audit.audit(db, request.user, admin_audit.CREATE, qr_code, admin_audit.created(qr_code))
    db.commit()
    db.refresh(qr_code)
    
    if wants_html(request):
        return RedirectResponse(f"/qr/sets/{set_id}", status_code=303)
    return {"id": qr_code.id, "code": code_str, "message": "QR Code added to set"}


@router.post("/sets/{set_id}/delete")
async def delete_qr_set(request: Request, set_id: int, csrf_token: str = Form(""), db: Session = Depends(get_db)):
    """Delete a QR set (POST with the admin CSRF token).

    Codes nobody redeemed are deleted with the set: their printed QR codes stop
    working. Codes that were redeemed, earned an achievement or are bound to a
    team are kept without a set, so no team loses points by a set being removed.
    """
    verify_csrf_token(request, csrf_token)
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")
    league_id = qr_set.league_id

    redeemed = db.query(QRRedemption.id).filter(QRRedemption.qr_code_id == QRCode.id).exists()
    achieved = db.query(TeamAchievement.id).filter(TeamAchievement.qr_code_id == QRCode.id).exists()
    in_use = or_(redeemed, achieved, QRCode.used == True, QRCode.use_count > 0,  # noqa: E712
                 QRCode.bound_team_id.isnot(None), QRCode.redeemed_at_team.isnot(None))
    in_set = QRCode.qr_set_id == set_id
    try:
        kept = db.query(QRCode).filter(in_set, in_use).update({"qr_set_id": None}, synchronize_session=False)
        removed = db.query(QRCode).filter(in_set).delete(synchronize_session=False)

        changes = admin_audit.deleted(qr_set)
        changes["codes_deleted"] = [removed, None]
        changes["codes_kept"] = [kept, None]
        admin_audit.audit(db, request.user, admin_audit.DELETE, qr_set, changes)
        db.delete(qr_set)
        db.commit()
    except IntegrityError:
        # A code of this set was redeemed in the same moment (its redemption row
        # arrived between the two statements): nothing is deleted.
        db.rollback()
        raise HTTPException(status_code=409, detail="A code of this set was just redeemed. Please try again.")

    target = f"/qr/?league_id={league_id}" if league_id else "/qr/"
    return RedirectResponse(target, status_code=303)


@router.post("/generate/{points}")
def generate_qr(request: Request, points: int, league_id: Optional[int] = Query(None),
                csrf_token: str = Form(""), db: Session = Depends(get_db)):
    """
    Generate a single QR code for awarding `points` points.
    Saves a record in the DB, returns the PNG as streaming response.
    POST with the admin CSRF token only: it creates a redeemable code, so an
    image tag or link on another page must not be able to trigger it (GET is 405).
    """
    verify_csrf_token(request, csrf_token)
    code_str = new_redeem_code()

    selected_league = resolve_selected_league(db, league_id)
    qr_code = QRCode(code=code_str, points=points, league_id=selected_league.id)
    db.add(qr_code)
    admin_audit.audit(db, request.user, admin_audit.CREATE, qr_code, admin_audit.created(qr_code))
    db.commit()
    db.refresh(qr_code)

    qr_img = qrcode.make(f"{public_base_url(request)}/redeem/{code_str}")
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    buf.seek(0)

    return StreamingResponse(buf, media_type="image/png")


@public_router.get("/code/{code}")
def get_qr_image(request: Request, code: str):
    """
    Generate a QR code image from a code string without creating a database record.
    Useful for viewing existing codes.
    """
    qr_img = qrcode.make(f"{public_base_url(request)}/redeem/{code}")
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    buf.seek(0)

    return StreamingResponse(buf, media_type="image/png")


@router.get("/sets/{set_id}/generate-admin")
def generate_admin_qr(request: Request, set_id: int, db: Session = Depends(get_db)):
    """Generate admin QR code for linking to events."""
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")
    # The admin link lets whoever scans it re-link the set's codes: log who issued it
    admin_audit.audit(db, request.user, admin_audit.ADMIN_LINK, qr_set, {"league_id": qr_set.league_id})
    db.commit()
    
    # Admin code is signed, so it can be verified when scanned
    admin_code = make_admin_code(set_id)
    
    # Generate QR code with special admin URL
    qr_img = qrcode.make(f"{public_base_url(request)}/qr/admin-link/{admin_code}")
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    buf.seek(0)
    
    return StreamingResponse(buf, media_type="image/png", 
                           headers={"Content-Disposition": f"inline; filename=admin-{set_id}.png"})


@router.get("/admin-link/{admin_code}", response_class=HTMLResponse)
async def admin_link_page(request: Request, admin_code: str, db: Session = Depends(get_db)):
    """Page for linking QR sets to events via admin code."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
    
    set_id = parse_admin_code(admin_code)

    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")
    
    # Fetch available events
    # Fetch available events (cancelled nights cannot get QR codes)
    events = db.query(Event).filter(Event.league_id == qr_set.league_id,
                                    Event.status != STATUS_CANCELLED, not_trial_night()).all()
    
    return templates.TemplateResponse("qr/admin_link.html", {
        "request": request,
        "qr_set": qr_set,
        "admin_code": admin_code,
        "events": events,
        "user": user  # Add user to the context
    })


@router.post("/admin-link/{admin_code}")
async def process_admin_link(
    request: Request,
    admin_code: str,
    db: Session = Depends(get_db)
):
    """Process linking QR codes to an event."""
    set_id = parse_admin_code(admin_code)
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")

    # Get form data
    form_data = await request.form()
    event_id = form_data.get("event_id")
    event_name = form_data.get("new_event_name")
    
    # If no event ID provided, create a new event with the given name
    if not event_id and event_name:
        if league_frozen(qr_set.league):
            raise HTTPException(status_code=403, detail="This pub's league is paused; no new nights can be created.")
        # Create new event
        event_date = datetime.now()  # Default to current date, can be improved
        new_event = Event(
            league_id=qr_set.league_id,
            name=event_name,
            description=f"Created via QR admin link on {event_date.strftime('%Y-%m-%d')}",
            event_date=event_date
        )
        db.add(new_event)
        admin_audit.audit(db, request.user, admin_audit.CREATE, new_event, admin_audit.created(new_event))
        db.commit()
        db.refresh(new_event)
        event_id = new_event.id
    
    if not event_id:
        raise HTTPException(status_code=400, detail="Event ID or new event name is required")

    # Only events of the set's own league may be linked
    try:
        event_id = int(event_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid event ID")
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event or event.league_id != qr_set.league_id:
        raise HTTPException(status_code=400, detail="Event does not belong to this QR set's league")
    if event.status == STATUS_CANCELLED:
        raise HTTPException(status_code=400, detail="Event is cancelled")
    if is_trial_night(event):
        raise HTTPException(status_code=400, detail="Trial nights cannot get QR codes")
    
    # Update all QR codes in the set
    qr_codes = db.query(QRCode).filter(QRCode.qr_set_id == set_id).all()
    previous_events = sorted({qr_code.event_id for qr_code in qr_codes if qr_code.event_id is not None})
    for qr_code in qr_codes:
        qr_code.event_id = event_id
    admin_audit.audit(db, request.user, admin_audit.LINK, qr_set,
                      {"event_id": [previous_events or None, event_id], "codes": len(qr_codes)})
    db.commit()
    
    return {"message": f"Successfully linked {len(qr_codes)} QR codes to event ID {event_id}"}


@router.get("/sets/{set_id}/pdf")
def generate_pdf(request: Request, set_id: int, db: Session = Depends(get_db)):
    """
    Generate a PDF with QR codes for a set.
    """
    # Get QR set
    qr_set = db.query(QRSet).filter(QRSet.id == set_id).first()
    if not qr_set:
        raise HTTPException(status_code=404, detail="QR Set not found")
    
    # Get QR codes for this set
    qr_codes = db.query(QRCode).filter(QRCode.qr_set_id == set_id).all()
    if not qr_codes:
        raise HTTPException(status_code=404, detail="No QR codes found in this set")
    
    # Create PDF buffer
    buffer = io.BytesIO()
    
    # Create PDF document
    doc = SimpleDocTemplate(
        buffer, 
        pagesize=A4,
        title=f"QR Codes - {qr_set.name}",
        rightMargin=1*cm, 
        leftMargin=1*cm,
        topMargin=1*cm, 
        bottomMargin=1*cm
    )
    
    # Container for elements
    elements = []
    
    # Add styles
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'TitleStyle', 
        parent=styles['Heading1'], 
        alignment=TA_CENTER,
        fontName='Helvetica-Bold'
    )
    subtitle_style = ParagraphStyle(
        'SubtitleStyle', 
        parent=styles['Heading2'], 
        alignment=TA_CENTER
    )
    code_style = ParagraphStyle(
        'CodeStyle', 
        parent=styles['Normal'], 
        alignment=TA_CENTER,
        fontName='Courier'
    )
    
    # Add title
    elements.append(Paragraph(f"QR Codes for {qr_set.name}", title_style))
    today = datetime.now().strftime('%Y-%m-%d')
    elements.append(Paragraph(f"Generated on {today}", subtitle_style))
    elements.append(Spacer(1, 0.5*inch))
    
    # Generate admin QR code
    admin_code = make_admin_code(set_id)
    admin_qr = qrcode.make(f"{public_base_url(request)}/qr/admin-link/{admin_code}")
    admin_img_io = io.BytesIO()
    admin_qr.save(admin_img_io, format="PNG")
    admin_img_io.seek(0)
    
    # Add admin QR code to first page
    admin_width = 2 * inch
    admin_img = ReportLabImage(admin_img_io, width=admin_width, height=admin_width)
    
    # Create a 1x3 table for admin QR code
    admin_data = [[admin_img], 
                 [Paragraph("Admin QR Code", subtitle_style)],
                 [Paragraph("Scan to link these QR codes to an event", styles['Normal'])]]
    admin_table = Table(admin_data, colWidths=[4*inch])
    admin_table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BOX', (0, 0), (-1, -1), 1, colors.black),
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey)
    ]))
    
    elements.append(admin_table)
    elements.append(Spacer(1, 0.5*inch))
    
    # Create a table with 2 QR codes per row
    table_data = []
    row = []
    
    for idx, qr_code in enumerate(qr_codes):
        # Generate QR code image
        qr_img = qrcode.make(f"{public_base_url(request)}/redeem/{qr_code.code}")
        img_io = io.BytesIO()
        qr_img.save(img_io, format="PNG")
        img_io.seek(0)
        
        # Create image element
        img_width = 2.5 * inch
        img = ReportLabImage(img_io, width=img_width, height=img_width)
        
        # Create cell content
        title = qr_code.title if qr_code.title else f"{qr_code.points} Points"
        cell_content = [
            img,
            Paragraph(title, subtitle_style),
            Paragraph(f"{qr_code.points} Points", styles['Normal']),
            Paragraph(qr_code.code[:8] + "...", code_style),
            Paragraph(f"{public_base_url(request)}/redeem/{qr_code.code[:8]}...", code_style)
        ]
        
        row.append(cell_content)
        
        # Create a new row after every 2 cells
        if len(row) == 2 or idx == len(qr_codes) - 1:
            # If we have an odd number at the end, add an empty cell
            if len(row) == 1:
                row.append([])
            
            table_data.append(row)
            row = []
    
    # Create the table
    col_width = doc.width / 2
    qr_table = Table(table_data, colWidths=[col_width, col_width])
    
    # Style the table
    table_style = [
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('TOPPADDING', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
    ]
    qr_table.setStyle(TableStyle(table_style))
    
    elements.append(qr_table)
    
    # Build the PDF
    doc.build(elements)
    buffer.seek(0)
    
    # Return PDF as a download
    return StreamingResponse(
        buffer, 
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=qr_codes_{set_id}.pdf"}
    )
