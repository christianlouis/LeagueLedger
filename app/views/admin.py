#!/usr/bin/env python3
"""
Admin interface for managing database records.
"""
from fastapi import APIRouter, Depends, Request, Form, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import inspect, func, desc, text
import json
from typing import Dict, Any, List, Type, Optional
import inspect as py_inspect
from datetime import datetime, timedelta
import time
import os
import psutil
from dateutil.relativedelta import relativedelta

from ..db import SessionLocal, Base
from ..models import (
    User, League, Team, TeamMembership, QRCode, QRSet, TeamAchievement, Event,
    OAuthAccount, TeamJoinRequest, EventAttendee, UserPoints, QRRedemption,
    EventResult, LeagueQuizmaster, EventPlayer, SheetCheckin, VenuePublican, EventChange, LeagueChange, PubPublican,
    NightMailDelivery, TableBooking,
)
from .. import admin_audit, bookings
from ..templates_config import templates
from ..quiz_results import STATUS_CANCELLED
from ..auth.permissions import require_admin
from .admin_leagues import get_csrf_token, verify_csrf_token

router = APIRouter()

# Dictionary of model classes with their display names
MODELS = {
    'user': (User, "Users"),
    'league': (League, "Leagues"),
    'team': (Team, "Teams"),
    'team_membership': (TeamMembership, "Team Memberships"),
    'qr_code': (QRCode, "QR Codes"),
    'qr_set': (QRSet, "QR Sets"),
    'team_achievement': (TeamAchievement, "Team Achievements"),
    'event': (Event, "Events"),
    'event_result': (EventResult, "Event Results"),
    'league_quizmaster': (LeagueQuizmaster, "League Quizmasters"),
    'venue_publican': (VenuePublican, "Venue Publicans"),
    'oauth_account': (OAuthAccount, "OAuth Accounts"),
    'team_join_request': (TeamJoinRequest, "Team Join Requests"),
    'event_attendee': (EventAttendee, "Event Attendees"),
    'user_points': (UserPoints, "User Points"),
    'qr_redemption': (QRRedemption, "QR Redemptions (audit)"),
}

# Rows that are role grants: creating/deleting them is logged as a grant/revoke.
ROLE_MODELS = {'league_quizmaster', 'venue_publican'}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Get user statistics for the dashboard
def get_user_statistics(db: Session) -> Dict[str, Any]:
    """Get user statistics for the admin dashboard."""
    stats = {}
    
    # Total users
    stats["total_users"] = db.query(User).count()
    
    # Active users (not disabled)
    stats["active_users"] = db.query(User).filter(User.is_active == True).count()
    
    # Verified users
    stats["verified_users"] = db.query(User).filter(User.is_verified == True).count()
    
    # Admin users
    stats["admin_users"] = db.query(User).filter(User.is_admin == True).count()
    
    # New registrations in the last 30 days
    thirty_days_ago = datetime.utcnow() - timedelta(days=30)
    stats["new_registrations_30d"] = db.query(User).filter(
        User.created_at >= thirty_days_ago
    ).count()
    
    # Monthly user registration data for the chart (last 6 months)
    monthly_data = []
    month_labels = []
    
    # Get the current month and year
    current_date = datetime.now()
    
    # Loop through the last 6 months
    for i in range(5, -1, -1):
        # Calculate month and year for this data point
        month_date = current_date - relativedelta(months=i)
        start_of_month = datetime(month_date.year, month_date.month, 1)
        
        # For the current month, only count until today
        if i == 0:
            end_of_month = current_date
        else:
            # Calculate the end of the month
            if month_date.month == 12:
                end_of_month = datetime(month_date.year + 1, 1, 1) - timedelta(days=1)
            else:
                end_of_month = datetime(month_date.year, month_date.month + 1, 1) - timedelta(days=1)
        
        # Format month as abbreviated month name
        month_name = month_date.strftime('%b')
        month_labels.append(month_name)
        
        # Count users registered in this month
        monthly_count = db.query(User).filter(
            User.created_at >= start_of_month,
            User.created_at <= end_of_month
        ).count()
        
        monthly_data.append(monthly_count)
    
    # Add the data to the stats
    stats["monthly_registrations"] = monthly_data
    stats["month_labels"] = month_labels
    
    return stats

# Get team statistics for the dashboard
def get_team_statistics(db: Session) -> Dict[str, Any]:
    """Get team statistics for the admin dashboard."""
    stats = {}
    
    # Total teams
    stats["total_teams"] = db.query(Team).count()
    
    # Active teams
    stats["active_teams"] = db.query(Team).filter(Team.is_active == True).count()
    
    # Public teams
    stats["public_teams"] = db.query(Team).filter(Team.is_public == True).count()
    
    # Team size distribution - teams grouped by member count
    # Modified query to correctly count team members and group by team
    team_sizes = db.query(
        TeamMembership.team_id,
        func.count(TeamMembership.user_id).label('member_count')
    ).group_by(TeamMembership.team_id).subquery()
    
    # Now we can query the distribution from the subquery
    team_distribution = db.query(
        team_sizes.c.member_count,
        func.count().label('count')
    ).group_by(team_sizes.c.member_count).all()
    
    # Convert to a list of dictionaries for easier handling in the template
    team_dist_list = [{"member_count": size[0], "count": size[1]} for size in team_distribution]
    
    stats["team_distribution"] = team_dist_list
    
    return stats

# Get event statistics for the dashboard
def get_event_statistics(db: Session) -> Dict[str, Any]:
    """Get event statistics for the admin dashboard."""
    stats = {}
    
    # Total events
    stats["total_events"] = db.query(Event).count()
    
    # Past events
    today = datetime.now().date()
    stats["past_events"] = db.query(Event).filter(Event.event_date < today).count()
    
    # Upcoming events (cancelled nights are not coming up)
    not_cancelled = Event.status != STATUS_CANCELLED
    stats["upcoming_events_count"] = db.query(Event).filter(Event.event_date >= today, not_cancelled).count()
    
    # List of upcoming events
    upcoming_events = db.query(Event).filter(
        Event.event_date >= today, not_cancelled
    ).order_by(Event.event_date).limit(5).all()
    
    stats["upcoming_events"] = upcoming_events
    
    # Events with highest attendance: players on the night's player list
    # (check-in, QR scan, score sheet). EventAttendee is never written (#299).
    attendance_rates = db.query(
        Event.id.label('event_id'),
        Event.name.label('event_name'),
        func.count(EventPlayer.id).label('attendee_count')
    ).join(EventPlayer, EventPlayer.event_id == Event.id).group_by(Event.id, Event.name).order_by(
        desc('attendee_count')
    ).limit(5).all()
    
    stats["attendance_rates"] = attendance_rates
    
    return stats

# Get system health information
def get_system_health(db: Session) -> Dict[str, Any]:
    """Get system health information for the admin dashboard."""
    health_info = {}
    
    # Database status
    try:
        result = db.execute(text("SELECT 'online' as status")).fetchall()
        health_info["database_status"] = "online" if result else "offline"
    except Exception as e:
        health_info["database_status"] = "error"
        health_info["database_error"] = str(e)
    
    # System uptime
    try:
        uptime_seconds = time.time() - psutil.boot_time()
        days, remainder = divmod(uptime_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        health_info["uptime"] = f"{int(days)} days, {int(hours)} hours, {int(minutes)} minutes"
    except Exception:
        health_info["uptime"] = "Unknown"
    
    return health_info

def _scalar_default(column):
    """The column's plain Python default (``True`` for ``is_active``), else ``None``."""
    default = column.default
    if default is not None and getattr(default, "is_scalar", False):
        return default.arg
    return None


def other_active_admins(db: Session, user_id: int) -> int:
    """Active admins besides ``user_id`` (stored state; the session does not autoflush)."""
    return db.query(User).filter(User.is_admin == True, User.is_active == True,  # noqa: E712
                                 User.id != user_id).count()


def get_model_info(model_class: Type[Base]) -> Dict[str, Dict[str, Any]]:
    """Get column information for a model, keyed by the mapped attribute name.

    The attribute name can differ from the DB column name (``User.chosen_display_name``
    lives in the ``display_name`` column, while ``User.display_name`` is a read-only
    property), so forms, prefill and saving all go through the attribute key.
    """
    mapper = inspect(model_class)
    columns = {}

    for attr in mapper.column_attrs:
        column = attr.columns[0]
        is_primary = column.primary_key
        is_foreign_key = bool(column.foreign_keys)
        foreign_key_target = None

        if is_foreign_key:
            for fk in column.foreign_keys:
                foreign_key_target = fk.target_fullname

        columns[attr.key] = {
            'type': str(column.type),
            'default': _scalar_default(column),
            'nullable': column.nullable,
            'primary_key': is_primary,
            'foreign_key': is_foreign_key,
            'foreign_key_target': foreign_key_target,
        }

    return columns

LABEL_ATTRS = ("name", "username", "title", "code", "slug")
HIDDEN_PARTS = ("password", "secret", "token", "hash")


def record_label(record: Any) -> str:
    """A name a person recognises for a row: its name, username, title or code."""
    for attr in LABEL_ATTRS:
        value = getattr(record, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"#{getattr(record, 'id', '?')}"


def foreign_key_labels(db: Session, columns_info: Dict[str, Dict[str, Any]],
                       records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """For every foreign key column: the admin list it points to and a label per id on this page.

    One query per foreign key column, only for the ids that are shown.
    """
    result: Dict[str, Dict[str, Any]] = {}
    for col_name, info in columns_info.items():
        if not (info["foreign_key"] and info["foreign_key_target"]):
            continue
        target_table, _, target_col = info["foreign_key_target"].partition(".")
        target = next(((key, cls) for key, (cls, _name) in MODELS.items()
                       if cls.__tablename__ == target_table), None)
        if target is None or target_col != "id":
            continue
        model_key, model_cls = target
        ids = {row[col_name] for row in records if row.get(col_name) is not None}
        labels = {}
        if ids:
            labels = {row.id: record_label(row) for row in db.query(model_cls).filter(model_cls.id.in_(ids)).all()}
        result[col_name] = {"model": model_key, "labels": labels}
    return result


def get_relationships(model_class: Type[Base]) -> Dict[str, str]:
    """Get relationship information for a model."""
    relationships = {}
    for name, rel in py_inspect.getmembers(model_class, lambda o: hasattr(o, 'prop')):
        if hasattr(rel.prop, 'target'):
            relationships[name] = rel.prop.target.name
    return relationships

@router.get("/", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login?next=/admin/")
async def admin_home(request: Request, db: Session = Depends(get_db)):
    """Admin dashboard home."""
    # Get statistics
    user_stats = get_user_statistics(db)
    team_stats = get_team_statistics(db)
    event_stats = get_event_statistics(db)
    system_health = get_system_health(db)
    
    return templates.TemplateResponse(
        "admin/dashboard.html", 
        {
            "request": request, 
            "user": request.user,
            "user_stats": user_stats,
            "team_stats": team_stats,
            "event_stats": event_stats,
            "system_health": system_health
        }
    )

@router.get("/models", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login?next=/admin/models")
async def admin_models(request: Request, db: Session = Depends(get_db)):
    """Admin models overview."""
    # Since we're using Starlette's authentication, the user is now available in request.user
    model_list = [(key, name) for key, (_, name) in MODELS.items()]
    return templates.TemplateResponse(
        "admin/index.html", 
        {"request": request, "models": model_list, "user": request.user, "csrf_token": get_csrf_token(request)}
    )

@router.get("/{model_name}", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login")
async def list_records(
    request: Request, 
    model_name: str, 
    page: int = Query(1, ge=1),
    per_page: int = Query(10, ge=5, le=100),
    db: Session = Depends(get_db)
):
    """List records for a model with pagination."""
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, display_name = MODELS[model_name]
    
    # Get total count for pagination
    total_records = db.query(model_class).count()
    total_pages = (total_records + per_page - 1) // per_page
    
    # Get records with pagination
    # A fixed order, otherwise Postgres may repeat or skip rows between pages.
    primary_key = inspect(model_class).primary_key[0]
    records = db.query(model_class).order_by(primary_key).offset((page - 1) * per_page).limit(per_page).all()
    
    # Get column information
    columns_info = get_model_info(model_class)
    
    # Prepare column names for display
    column_names = list(columns_info.keys())
    
    # Extract values for each record
    records_data = []
    for record in records:
        record_data = {}
        for col in column_names:
            record_data[col] = getattr(record, col)
        records_data.append(record_data)
    
    return templates.TemplateResponse(
        "admin/list.html", 
        {
            "request": request, 
            "model_name": model_name,
            "display_name": display_name,
            "records": records_data,
            "columns": column_names,
            "columns_info": columns_info,
            "fk_labels": foreign_key_labels(db, columns_info, records_data),
            "hidden_columns": {col for col in column_names if any(part in col.lower() for part in HIDDEN_PARTS)},
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
            "total_records": total_records,
            "csrf_token": get_csrf_token(request),
            "user": request.user  # Add user to the context
        }
    )

@router.get("/{model_name}/new", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login")
async def create_record_form(
    request: Request, 
    model_name: str,
    db: Session = Depends(get_db)
):
    """Show form for creating a new record."""
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, display_name = MODELS[model_name]
    
    # Get column information
    columns_info = get_model_info(model_class)
    
    # For foreign keys, fetch possible values
    foreign_key_options = {}
    for col_name, info in columns_info.items():
        if info['foreign_key'] and info['foreign_key_target']:
            target_table, target_col = info['foreign_key_target'].split('.')
            # Try to find the corresponding model class
            for model_key, (model_cls, _) in MODELS.items():
                if model_cls.__tablename__ == target_table:
                    # Fetch options for this foreign key
                    options = db.query(model_cls).all()
                    foreign_key_options[col_name] = [(getattr(option, 'id'), str(option)) for option in options]
    
    return templates.TemplateResponse(
        "admin/edit.html", 
        {
            "request": request, 
            "model_name": model_name,
            "display_name": display_name,
            "columns_info": columns_info,
            "record": None,  # No record for new form
            "foreign_key_options": foreign_key_options,
            "is_new": True,
            "csrf_token": get_csrf_token(request),
            "user": request.user  # Use request.user from Starlette authentication
        }
    )

@router.post("/{model_name}/new")
@require_admin(redirect_url="/auth/login")
async def create_record(
    request: Request,
    model_name: str,
    db: Session = Depends(get_db)
):
    """Create a new record."""
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, _ = MODELS[model_name]
    
    # Get form data from request
    form_data = await request.form()
    verify_csrf_token(request, form_data.get("csrf_token"))

    # Convert form data to appropriate types
    columns_info = get_model_info(model_class)
    record_data = {}
    
    for field_name, value in form_data.items():
        if field_name in columns_info:
            col_type = columns_info[field_name]['type'].lower()
            
            # Skip empty values for nullable fields
            if value == '' and columns_info[field_name]['nullable']:
                continue
                
            # Convert values based on column type
            if 'int' in col_type:
                if value:
                    record_data[field_name] = int(value)
            elif 'bool' in col_type or 'boolean' in col_type:
                record_data[field_name] = value.lower() in ('true', 'yes', 'y', '1', 'on', 'checked')
            else:
                record_data[field_name] = value
    
    # Skip primary key for new records if it's auto-increment
    for col_name, info in columns_info.items():
        if info['primary_key'] and col_name not in record_data:
            pass  # Skip primary key
    
    # Create record
    new_record = model_class(**record_data)
    db.add(new_record)
    db.flush()
    action = admin_audit.ROLE_GRANT if model_name in ROLE_MODELS else admin_audit.CREATE
    admin_audit.audit(db, request.user, action, new_record, admin_audit.created(new_record))
    db.commit()
    
    return RedirectResponse(f"/admin/{model_name}", status_code=303)

@router.get("/{model_name}/{record_id}", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login")
async def edit_record_form(
    request: Request, 
    model_name: str,
    record_id: int,
    db: Session = Depends(get_db)
):
    """Show form for editing an existing record."""
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, display_name = MODELS[model_name]
    
    # Get the record
    record = db.query(model_class).filter_by(id=record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail=f"Record not found")
    
    # Get column information
    columns_info = get_model_info(model_class)
    
    # For foreign keys, fetch possible values
    foreign_key_options = {}
    for col_name, info in columns_info.items():
        if info['foreign_key'] and info['foreign_key_target']:
            target_table, target_col = info['foreign_key_target'].split('.')
            # Try to find the corresponding model class
            for model_key, (model_cls, _) in MODELS.items():
                if model_cls.__tablename__ == target_table:
                    # Fetch options for this foreign key
                    options = db.query(model_cls).all()
                    foreign_key_options[col_name] = [(getattr(option, 'id'), str(option)) for option in options]
    
    # Prepare record data
    record_data = {}
    for col_name in columns_info:
        record_data[col_name] = getattr(record, col_name)
    
    return templates.TemplateResponse(
        "admin/edit.html", 
        {
            "request": request, 
            "model_name": model_name,
            "display_name": display_name,
            "columns_info": columns_info,
            "record": record_data,
            "foreign_key_options": foreign_key_options,
            "is_new": False,
            "csrf_token": get_csrf_token(request),
            "user": request.user  # Use request.user from Starlette authentication
        }
    )

@router.post("/{model_name}/{record_id}")
@require_admin(redirect_url="/auth/login")
async def update_record(
    request: Request,
    model_name: str,
    record_id: int,
    db: Session = Depends(get_db)
):
    """Update an existing record."""
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, _ = MODELS[model_name]
    
    # Get the record
    record = db.query(model_class).filter_by(id=record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail=f"Record not found")
    
    # Get form data from request
    form_data = await request.form()
    verify_csrf_token(request, form_data.get("csrf_token"))

    # Convert form data to appropriate types and update record
    columns_info = get_model_info(model_class)
    before = admin_audit.values(record)
    was_active_admin = model_name == 'user' and bool(record.is_admin and record.is_active)
    if was_active_admin:
        # Lock the admin rows: two admins demoting each other at the same moment
        # must not both pass the "last admin" check below.
        db.query(User.id).filter(User.is_admin == True, User.is_active == True).order_by(  # noqa: E712
            User.id).with_for_update().all()
    
    for field_name, value in form_data.items():
        if field_name in columns_info and not columns_info[field_name]['primary_key']:
            col_type = columns_info[field_name]['type'].lower()
            
            # Handle nullable fields
            if value == '' and columns_info[field_name]['nullable']:
                setattr(record, field_name, None)
                continue
                
            # Convert values based on column type
            if 'int' in col_type:
                if value:
                    setattr(record, field_name, int(value))
            elif 'bool' in col_type or 'boolean' in col_type:
                bool_value = value.lower() in ('true', 'yes', 'y', '1', 'on', 'checked')
                setattr(record, field_name, bool_value)
            else:
                setattr(record, field_name, value)
    
    if was_active_admin and not (record.is_admin and record.is_active):
        # Unticking now really switches a flag off: never lock everybody out.
        # (No flush here: it would stamp updated_at and show up in the audit diff.)
        if other_active_admins(db, record.id) == 0:
            db.rollback()
            raise HTTPException(status_code=400, detail="The last active admin cannot be demoted or deactivated")

    changes = admin_audit.diff(before, admin_audit.values(record))
    if model_name == 'user' and 'is_admin' in changes:
        # Admin rights are logged as their own action (easy to filter for)
        is_admin_change = changes.pop('is_admin')
        action = admin_audit.ELEVATE if is_admin_change[1] else admin_audit.DEMOTE
        admin_audit.audit(db, request.user, action, record, {'is_admin': is_admin_change})
    if changes:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, record, changes)
    # Save changes
    db.commit()
    
    return RedirectResponse(f"/admin/{model_name}", status_code=303)

@router.post("/{model_name}/{record_id}/delete")
@require_admin(redirect_url="/auth/login")
async def delete_record(
    request: Request,
    model_name: str,
    record_id: int,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db)
):
    """Delete a record (POST with the admin CSRF token only: a GET link or an
    image tag on another site must not delete anything)."""
    verify_csrf_token(request, csrf_token)
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail=f"Model {model_name} not found")
    
    model_class, _ = MODELS[model_name]
    
    # Get the record
    record = db.query(model_class).filter_by(id=record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail=f"Record not found")
    
    # Audit entry first, while the record's values can still be read
    action = admin_audit.ROLE_REVOKE if model_name in ROLE_MODELS else admin_audit.DELETE
    if model_name == 'team':
        # A team with night results is league history (#299): it is never deleted
        # by one click here. Duplicates are merged, which moves the results.
        nights = db.query(EventResult).filter(EventResult.team_id == record_id).count()
        if nights:
            raise HTTPException(
                status_code=409,
                detail=(f"This team has results from {nights} quiz night(s) and cannot be deleted. "
                        "Merge it into another team instead (Quizmaster > Teams)."),
            )
    if model_name == 'event':
        # Deleting a night cascades to its table bookings. Bookings with money on
        # them are the record for the refund and the pub's payout, so such a night
        # is called off in the schedule (paid tables become "refund due") and
        # stays in the database (#299).
        paid = db.query(TableBooking).filter(
            TableBooking.event_id == record_id,
            TableBooking.status.in_(bookings.MONEY + (bookings.PENDING,)),
        ).count()
        if paid:
            raise HTTPException(
                status_code=409,
                detail=(f"This night has {paid} table booking(s) with a payment and cannot be deleted. "
                        "Call the night off in the season plan instead (Quizmaster > Season plan); "
                        "paid tables are then listed for a refund."),
            )
    admin_audit.audit(db, request.user, action, record, admin_audit.deleted(record))

    # Special handling for different models due to foreign key constraints
    if model_name == 'team':
        from ..models import TeamNightSignup, WalletNews
        db.query(TeamNightSignup).filter(TeamNightSignup.team_id == record_id).delete(
            synchronize_session=False
        )
        db.query(WalletNews).filter(WalletNews.team_id == record_id).delete(
            synchronize_session=False
        )
        # First clear any QR code references to this team
        db.query(QRCode).filter(QRCode.redeemed_at_team == record_id).update(
            {"redeemed_at_team": None}, synchronize_session=False
        )
        # Winner cards registered by this team become unbound (next scan binds again)
        db.query(QRCode).filter(QRCode.bound_team_id == record_id).update(
            {"bound_team_id": None, "join_by_request": False}, synchronize_session=False
        )
        # Keep the redemption audit rows, detached from the deleted team
        db.query(QRRedemption).filter(QRRedemption.team_id == record_id).update(
            {"team_id": None}, synchronize_session=False
        )
        
        # Clear any team achievements
        db.query(TeamAchievement).filter(TeamAchievement.team_id == record_id).delete(
            synchronize_session=False
        )

        # Handle team memberships (should be auto-deleted via cascade, but just to be safe)
        db.query(TeamMembership).filter(TeamMembership.team_id == record_id).delete(
            synchronize_session=False
        )
        
        # Handle pending join requests
        db.query(TeamJoinRequest).filter(TeamJoinRequest.team_id == record_id).delete(
            synchronize_session=False
        )

        # Player rows of this team (event_players.team_id is NOT NULL)
        db.query(EventPlayer).filter(EventPlayer.team_id == record_id).delete(
            synchronize_session=False
        )
    
    elif model_name == 'user':
        # Roles and audit references (quizmaster/publican grants, change log)
        db.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id == record_id).delete(
            synchronize_session=False
        )
        db.query(LeagueQuizmaster).filter(LeagueQuizmaster.created_by == record_id).update(
            {"created_by": None}, synchronize_session=False
        )
        db.query(PubPublican).filter(PubPublican.user_id == record_id).delete(synchronize_session=False)
        db.query(PubPublican).filter(PubPublican.created_by == record_id).update(
            {"created_by": None}, synchronize_session=False
        )
        db.query(VenuePublican).filter(VenuePublican.user_id == record_id).delete(
            synchronize_session=False
        )
        db.query(EventChange).filter(EventChange.user_id == record_id).update(
            {"user_id": None}, synchronize_session=False
        )
        db.query(LeagueChange).filter(LeagueChange.user_id == record_id).update(
            {"user_id": None}, synchronize_session=False
        )
        # Audit entries stay, but without the link to the account and without its
        # name: they show the anonymised name, entries about the account only "User #<id>"
        admin_audit.forget_user(db, record_id, f"deleted_user_{record_id}", old_username=record.username,
                                unlink=True)
        db.query(Event).filter(Event.quizmaster_id == record_id).update(
            {"quizmaster_id": None}, synchronize_session=False
        )
        db.query(EventResult).filter(EventResult.entered_by == record_id).update(
            {"entered_by": None}, synchronize_session=False
        )
        # Clear QR code references to this user
        db.query(QRCode).filter(QRCode.redeemed_by == record_id).update(
            {"redeemed_by": None}, synchronize_session=False
        )
        db.query(QRRedemption).filter(QRRedemption.user_id == record_id).update(
            {"user_id": None}, synchronize_session=False
        )
        
        # Handle QR sets created by this user - set created_by to NULL
        db.query(QRSet).filter(QRSet.created_by == record_id).update(
            {"created_by": None}, synchronize_session=False
        )
        
        # Handle team ownerships - could set to None or reassign
        db.query(Team).filter(Team.owner_id == record_id).update(
            {"owner_id": None}, synchronize_session=False
        )
        
        # Remove team memberships
        db.query(TeamMembership).filter(TeamMembership.user_id == record_id).delete(
            synchronize_session=False
        )
        
        # Remove team join requests
        db.query(TeamJoinRequest).filter(TeamJoinRequest.user_id == record_id).delete(
            synchronize_session=False
        )
        
        # Remove OAuth accounts
        db.query(OAuthAccount).filter(OAuthAccount.user_id == record_id).delete(
            synchronize_session=False
        )
        
        # Remove event attendance records
        db.query(EventAttendee).filter(EventAttendee.user_id == record_id).delete(
            synchronize_session=False
        )

        # Remove the user's player-table rows (name is personal data)
        db.query(EventPlayer).filter(EventPlayer.user_id == record_id).delete(
            synchronize_session=False
        )
        db.query(SheetCheckin).filter(SheetCheckin.user_id == record_id).delete(
            synchronize_session=False
        )
        
        # Remove user points
        db.query(UserPoints).filter(UserPoints.user_id == record_id).delete(
            synchronize_session=False
        )

        # Night mail delivery log (#229)
        db.query(NightMailDelivery).filter(NightMailDelivery.user_id == record_id).delete(
            synchronize_session=False
        )
        # Night sign-ups and wallet news keep the team's entry, not the author
        from ..models import TeamNightSignup, WalletNews
        db.query(TeamNightSignup).filter(TeamNightSignup.user_id == record_id).update(
            {"user_id": None}, synchronize_session=False
        )
        db.query(WalletNews).filter(WalletNews.user_id == record_id).update(
            {"user_id": None}, synchronize_session=False
        )
    
    elif model_name == 'qr_code':
        # Deleting a code revokes its points; the audit rows stay (code string kept)
        db.query(QRRedemption).filter(QRRedemption.qr_code_id == record_id).update(
            {"qr_code_id": None}, synchronize_session=False
        )
        db.query(TeamAchievement).filter(TeamAchievement.qr_code_id == record_id).update(
            {"qr_code_id": None}, synchronize_session=False
        )

    elif model_name == 'event':
        # Clear QR code references to this event
        db.query(QRCode).filter(QRCode.event_id == record_id).update(
            {"event_id": None}, synchronize_session=False
        )
        
        # Clear team achievements associated with this event
        db.query(TeamAchievement).filter(TeamAchievement.event_id == record_id).update(
            {"event_id": None}, synchronize_session=False
        )
        
        # Remove event attendees
        db.query(EventAttendee).filter(EventAttendee.event_id == record_id).delete(
            synchronize_session=False
        )
        db.query(EventPlayer).filter(EventPlayer.event_id == record_id).delete(
            synchronize_session=False
        )
        db.query(SheetCheckin).filter(SheetCheckin.event_id == record_id).delete(
            synchronize_session=False
        )
        db.query(NightMailDelivery).filter(NightMailDelivery.event_id == record_id).delete(
            synchronize_session=False
        )
        from ..models import TeamNightSignup, WalletNews
        db.query(TeamNightSignup).filter(TeamNightSignup.event_id == record_id).delete(
            synchronize_session=False
        )
        db.query(WalletNews).filter(WalletNews.event_id == record_id).delete(
            synchronize_session=False
        )
    
    # Delete record
    db.delete(record)
    db.commit()
    
    return RedirectResponse(f"/admin/{model_name}", status_code=303)
