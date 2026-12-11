"""Admin view of the audit log of administrative actions (#64): /admin/audit.

Admins only (``require_admin``: anonymous visitors go to the login page,
logged-in non-admins get 403). Read-only; filters by action, target model,
user (username snapshot or id) and date range, newest first, paginated.
"""
import json
from datetime import date, datetime, time, timedelta
from typing import List, Optional, Tuple
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..admin_audit import ACTIONS, RETENTION_DAYS
from ..auth.permissions import require_admin
from ..db import get_db
from ..models import AdminAudit
from ..templates_config import templates

router = APIRouter()

PER_PAGE = 50


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat((value or "").strip()) if value else None
    except ValueError:
        return None


def _change_text(value) -> str:
    """A diff value for display: ``old → new`` or compact JSON."""
    def plain(item):
        if item is None:
            return "∅"
        if isinstance(item, str):
            return item
        return json.dumps(item, ensure_ascii=False, separators=(",", ":"))

    if isinstance(value, list) and len(value) == 2:
        return f"{plain(value[0])} → {plain(value[1])}"
    return plain(value)


def change_rows(changes) -> List[Tuple[str, str]]:
    if not isinstance(changes, dict):
        return []
    return [(str(key), _change_text(value)) for key, value in changes.items()]


@router.get("", response_class=HTMLResponse)
@require_admin(redirect_url="/auth/login?next=/admin/audit")
async def audit_log(
    request: Request,
    action: str = "",
    model: str = "",
    user: str = "",
    date_from: str = "",
    date_to: str = "",
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
):
    query = db.query(AdminAudit)
    action = action.strip()
    model = model.strip()
    user_filter = user.strip()
    if action:
        query = query.filter(AdminAudit.action == action)
    if model:
        query = query.filter(AdminAudit.target_model == model)
    if user_filter:
        if user_filter.isdigit():
            query = query.filter(AdminAudit.user_id == int(user_filter))
        else:
            query = query.filter(func.lower(AdminAudit.username).contains(user_filter.lower(), autoescape=True))
    start, end = _day(date_from), _day(date_to)
    if start:
        query = query.filter(AdminAudit.created_at >= datetime.combine(start, time.min))
    if end:
        query = query.filter(AdminAudit.created_at < datetime.combine(end + timedelta(days=1), time.min))

    total = query.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(page, pages)
    entries = (
        query.order_by(AdminAudit.created_at.desc(), AdminAudit.id.desc())
        .offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    )
    models = [row[0] for row in db.query(AdminAudit.target_model).distinct().order_by(AdminAudit.target_model)]

    filters = {"action": action, "model": model, "user": user_filter,
               "date_from": start.isoformat() if start else "", "date_to": end.isoformat() if end else ""}
    base_query = {key: value for key, value in filters.items() if value}

    def page_url(number: int) -> str:
        return "/admin/audit?" + urlencode({**base_query, "page": number})

    return templates.TemplateResponse("admin/audit.html", {
        "request": request,
        "user": request.user,
        "entries": [(entry, change_rows(entry.changes)) for entry in entries],
        "filters": filters,
        "actions": ACTIONS,
        "models": models,
        "page": page,
        "pages": pages,
        "total": total,
        "prev_url": page_url(page - 1) if page > 1 else None,
        "next_url": page_url(page + 1) if page < pages else None,
        "retention_days": RETENTION_DAYS,
    })
