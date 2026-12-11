#!/usr/bin/env python3
from fastapi import APIRouter, Request, Depends, Form, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from typing import Optional
from sqlalchemy.orm import Session
from starlette.status import HTTP_303_SEE_OTHER, HTTP_401_UNAUTHORIZED
from datetime import datetime
import logging

# Set up logging
logger = logging.getLogger(__name__)

from .. import admin_audit
from ..db import get_db
from ..models import User, SystemSettings
from ..templates_config import templates
from ..security import verify_password
from ..auth.oauth import oauth_manager
from ..db_init import get_configured_admin_email
from ..i18n import request_language, translate

# Create router
router = APIRouter(tags=["Setup"])

@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request, db: Session = Depends(get_db)):
    """
    Setup page that allows a logged-in user to elevate themselves to admin.
    Only available once before being deactivated.
    """
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        logger.warning("Unauthorized access attempt to setup page")
        # Add a query parameter for redirect back to setup after login
        return RedirectResponse("/auth/login?next=/setup", status_code=HTTP_303_SEE_OTHER)
    
    # Get the logged-in user
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        logger.warning(f"User ID {user_id} found in session but not in database")
        request.session.clear()
        return RedirectResponse("/auth/login?next=/setup", status_code=HTTP_303_SEE_OTHER)
    
    # Check if setup has already been completed
    settings = db.query(SystemSettings).first()
    setup_completed = settings and settings.setup_completed
    
    # Check if the current user is already admin
    is_admin = user.is_admin
    
    return templates.TemplateResponse(
        "admin/setup.html", 
        {
            "request": request,
            "user": user,
            "setup_completed": setup_completed,
            "is_admin": is_admin
        }
    )

@router.post("/setup/elevate", response_class=JSONResponse)
async def elevate_to_admin(request: Request, db: Session = Depends(get_db)):
    """
    API endpoint to elevate current user to admin and mark setup as completed.
    Returns JSON response for AJAX handling.
    """
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        logger.warning("Unauthorized API call to elevate_to_admin")
        return JSONResponse(
            status_code=HTTP_401_UNAUTHORIZED,
            content={"success": False, "message": translate("Authentication required", request_language(request))}
        )
    
    # Check if setup has already been completed
    settings = db.query(SystemSettings).first()
    if settings and settings.setup_completed:
        logger.warning("Setup already completed, but elevate_to_admin was called")
        return JSONResponse(
            content={
                "success": False,
                "message": translate("Setup has already been completed", request_language(request))
            }
        )
    
    try:
        # Get the logged-in user
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            logger.warning(f"User ID {user_id} not found in database during elevate_to_admin")
            return JSONResponse(
                status_code=HTTP_401_UNAUTHORIZED,
                content={"success": False, "message": translate("User not found", request_language(request))}
            )
        
        # Fail closed: only the operator-configured ADMIN_EMAIL may claim admin
        # rights here. Otherwise the first person to register on a fresh
        # instance could take it over.
        admin_email = get_configured_admin_email()
        if not admin_email or not user.email or user.email.strip().lower() != admin_email.lower():
            logger.warning(f"User {user.username} tried to claim admin via setup without matching ADMIN_EMAIL")
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "success": False,
                    "message": translate("Only the account configured via ADMIN_EMAIL can complete setup.", request_language(request))
                }
            )
        if not user.is_verified:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"success": False, "message": translate("Please verify your email address first.", request_language(request))}
            )

        # Elevate user to admin
        admin_audit.audit(db, user, admin_audit.ELEVATE, user, {"is_admin": [bool(user.is_admin), True]})
        user.is_admin = True
        user.last_login = datetime.utcnow()
        
        # Mark setup as completed in system settings
        if not settings:
            settings = SystemSettings(setup_completed=True)
            db.add(settings)
        else:
            settings.setup_completed = True
        
        # Save the changes with explicit commit
        db.commit()
        logger.info(f"User {user.username} (ID: {user.id}) elevated to admin in setup")
        
        # Update the session to reflect admin status
        request.session["is_admin"] = True
        
        return JSONResponse(
            content={
                "success": True,
                "message": translate("You have been successfully promoted to administrator", request_language(request))
            }
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Error during admin elevation: {str(e)}")
        return JSONResponse(
            content={
                "success": False,
                "message": translate("An error occurred during setup.", request_language(request))
            }
        )