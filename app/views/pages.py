#!/usr/bin/env python3
"""
Router for static content pages like about, contact, privacy, and terms.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import models
from ..db import get_db
from ..templates_config import templates

router = APIRouter()

@router.get("/", response_class=HTMLResponse)
def index(request: Request, db: Session = Depends(get_db)):
    """Home page. Inside a pub's bubble the home page is the pub's showcase (app/tenant.py)."""
    theme = getattr(request.state, "tenant", None)
    if theme is not None and request.query_params.get("all") != "1":
        query = "?source=pwa" if request.query_params.get("source") == "pwa" else ""
        return RedirectResponse(theme.home_url + query, status_code=302)
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    # #327: the way in is the pub you play at. Demo pubs stay out of the list.
    pubs = (db.query(models.Pub)
            .filter(models.Pub.is_active == True, models.Pub.is_demo != True)  # noqa: E712
            .order_by(models.Pub.name).all())
    has_team = bool(user_id and db.query(models.TeamMembership.id)
                    .filter(models.TeamMembership.user_id == user_id).first())
    return templates.TemplateResponse("index.html", {
        "request": request, 
        "now": datetime.now,
        "user": user,
        "pubs": pubs,
        "has_team": has_team,
    })

@router.get("/about", response_class=HTMLResponse)
def about(request: Request, db: Session = Depends(get_db)):
    """About page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("about.html", {
        "request": request,
        "user": user
    })

@router.get("/contact", response_class=HTMLResponse)
def contact(request: Request, db: Session = Depends(get_db)):
    """Contact page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("contact.html", {
        "request": request,
        "user": user
    })

@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request, db: Session = Depends(get_db)):
    """Privacy policy page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("privacy.html", {
        "request": request,
        "user": user
    })

@router.get("/terms", response_class=HTMLResponse)
def terms(request: Request, db: Session = Depends(get_db)):
    """Terms and conditions page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("terms.html", {
        "request": request,
        "user": user
    })

@router.get("/cookies", response_class=HTMLResponse)
def cookies(request: Request, db: Session = Depends(get_db)):
    """Cookie policy page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("cookies.html", {
        "request": request,
        "user": user
    })

@router.get("/impressum", response_class=HTMLResponse)
def impressum(request: Request, db: Session = Depends(get_db)):
    """Imprint/Impressum page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("impressum.html", {
        "request": request,
        "user": user
    })
