"""Admin UI for multi-pub operation: pubs, their publicans and leagues, pub groups.

Every admin route requires the ``admin`` scope and a CSRF token on POST (the
same session token as the league admin). Pub groups are hidden (404) until
``PUB_GROUPS_ENABLED`` is set.
"""
import re
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import admin_audit
from ..auth.permissions import require_admin
from ..db import get_db
from ..entitlements import PLAN_SUBSCRIPTION
from ..i18n import request_language, translate
from ..league_context import slugify
from ..models import League, Pub, PubGroup, PubGroupMember, PubPublican, User
from ..pubs import PLAN_ACTIVE, PLAN_FROZEN, group_members, group_standings, pub_groups_enabled
from ..seasons import current_season, league_seasons, resolve_season, season_window
from ..templates_config import templates
from .admin_leagues import SLUG_PATTERN, get_csrf_token, verify_csrf_token

router = APIRouter()
groups_router = APIRouter()
public_router = APIRouter()

PUBS_URL = "/admin/pubs"
GROUPS_URL = "/admin/pub-groups"
FLASH_KEY = "admin_pubs_flash"


def _clean(value: Optional[str], limit: int) -> str:
    return " ".join((value or "").split())[:limit]


def _t(request: Request, message: str, **kwargs) -> str:
    """``message`` (an English msgid) in the request language, ``%(name)s`` filled in."""
    text = translate(message, request_language(request))
    return text % kwargs if kwargs else text


def _flash(request: Request, message: str, kind: str = "success", **kwargs) -> None:
    request.session[FLASH_KEY] = {"message": _t(request, message, **kwargs), "kind": kind}


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _validate(request: Request, db: Session, model, name: str, slug: str,
              record_id: Optional[int] = None) -> Dict[str, str]:
    errors: Dict[str, str] = {}
    if len(name) < 2:
        errors["name"] = _t(request, "Please enter a name (at least 2 characters).")
    if not SLUG_PATTERN.match(slug or ""):
        errors["slug"] = _t(request, "Use lowercase letters, digits and hyphens only.")
    clash = db.query(model).filter(or_(func.lower(model.name) == name.casefold(), model.slug == slug))
    if record_id is not None:
        clash = clash.filter(model.id != record_id)
    if not errors and clash.first() is not None:
        errors["name"] = _t(request, "This name or slug is already taken.")
    return errors


def _find_users(db: Session, identifier: str) -> List[User]:
    """Active accounts whose username or e-mail is ``identifier`` (at most two)."""
    identifier = (identifier or "").strip()
    if not identifier:
        return []
    return (
        db.query(User)
        .filter(or_(func.lower(User.username) == identifier.casefold(),
                    func.lower(User.email) == identifier.casefold()))
        .filter(User.is_active != False)  # noqa: E712
        .limit(2)
        .all()
    )


# --- Pubs ---------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
@require_admin()
async def list_pubs(request: Request, db: Session = Depends(get_db)):
    pubs = db.query(Pub).order_by(Pub.is_active.desc(), Pub.name).all()
    return templates.TemplateResponse("admin/pubs/list.html", {
        "request": request, "user": request.user, "pubs": pubs, "flash": request.session.pop(FLASH_KEY, None),
        "groups_enabled": pub_groups_enabled(),
    })


def _pub_page(request, db, pub, values, errors=None, status_code=200):
    linkable = []
    if pub is not None:
        linkable = (
            db.query(League)
            .filter(League.pub_id.is_(None), League.pub_group_id.is_(None), League.is_active == True)  # noqa: E712
            .order_by(League.name)
            .all()
        )
    return templates.TemplateResponse("admin/pubs/form.html", {
        "request": request, "user": request.user, "pub": pub, "values": values, "errors": errors or {},
        "csrf_token": get_csrf_token(request), "flash": request.session.pop(FLASH_KEY, None),
        "linkable_leagues": linkable,
        "invite_panel": _invite_panel(request, db, pub),
    }, status_code=status_code)


def _invite_panel(request, db, pub):
    if pub is None:
        return None
    from .invitations import invitation_panel

    user = db.get(User, request.session.get("user_id") or 0)
    return invitation_panel(request, db, user, pub=pub, return_to=f"{PUBS_URL}/{pub.id}#invitations")


@router.get("/new", response_class=HTMLResponse)
@require_admin()
async def new_pub_form(request: Request, db: Session = Depends(get_db)):
    return _pub_page(request, db, None, {"name": "", "slug": "", "city": "", "website": "", "is_active": True})


def _pub_values(name, slug, city, website, is_active):
    name = _clean(name, 200)
    return {
        "name": name,
        "slug": _clean(slug, 120).lower() or slugify(name)[:120].strip("-"),
        "city": _clean(city, 100),
        "website": _clean(website, 255),
        "is_active": bool(is_active),
    }


@router.post("/new")
@require_admin()
async def create_pub(request: Request, name: str = Form(""), slug: str = Form(""), city: str = Form(""),
                     website: str = Form(""), is_active: Optional[str] = Form(None),
                     csrf_token: str = Form(""), db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    values = _pub_values(name, slug, city, website, is_active)
    errors = _validate(request, db, Pub, values["name"], values["slug"])
    if values["website"] and not values["website"].startswith(("https://", "http://")):
        errors["website"] = _t(request, "The website must start with https://")
    if errors:
        return _pub_page(request, db, None, values, errors, status_code=400)
    pub = Pub(name=values["name"], slug=values["slug"], city=values["city"] or None,
              website=values["website"] or None, is_active=values["is_active"])
    db.add(pub)
    try:
        db.flush()
        admin_audit.audit(db, request.user, admin_audit.CREATE, pub, admin_audit.created(pub))
        db.commit()
    except IntegrityError:
        db.rollback()
        return _pub_page(request, db, None, values, {"name": _t(request, "This name or slug is already taken.")}, 400)
    _flash(request, "Pub \"%(pub)s\" created. Add its publicans and its league below.", pub=pub.name)
    return _redirect(f"{PUBS_URL}/{pub.id}")


def _get_pub(db: Session, pub_id: int) -> Pub:
    pub = db.get(Pub, pub_id)
    if pub is None:
        raise HTTPException(status_code=404, detail="Pub not found")
    return pub


@router.get("/{pub_id:int}", response_class=HTMLResponse)
@require_admin()
async def edit_pub_form(request: Request, pub_id: int, db: Session = Depends(get_db)):
    pub = _get_pub(db, pub_id)
    values = {"name": pub.name, "slug": pub.slug, "city": pub.city or "", "website": pub.website or "",
              "is_active": pub.is_active}
    return _pub_page(request, db, pub, values)


@router.post("/{pub_id:int}")
@require_admin()
async def update_pub(request: Request, pub_id: int, name: str = Form(""), slug: str = Form(""),
                     city: str = Form(""), website: str = Form(""), is_active: Optional[str] = Form(None),
                     csrf_token: str = Form(""), db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    values = _pub_values(name, slug, city, website, is_active)
    errors = _validate(request, db, Pub, values["name"], values["slug"], record_id=pub.id)
    if values["name"] != pub.name and pub.leagues:
        # The name is the venue on quiz nights, quizmaster grants and branding;
        # renaming it would cut the publicans off from the existing records.
        errors["name"] = _t(request, "Unlink the pub's leagues before renaming it; its name is the venue of its quiz nights.")
    if values["website"] and not values["website"].startswith(("https://", "http://")):
        errors["website"] = _t(request, "The website must start with https://")
    if errors:
        return _pub_page(request, db, pub, values, errors, status_code=400)
    before = admin_audit.values(pub)
    pub.name, pub.slug = values["name"], values["slug"]
    pub.city, pub.website = values["city"] or None, values["website"] or None
    pub.is_active = values["is_active"]
    changes = admin_audit.diff(before, admin_audit.values(pub))
    if changes:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, pub, changes)
    db.commit()
    _flash(request, "Pub saved.")
    return _redirect(f"{PUBS_URL}/{pub.id}")


SUBSCRIPTION_REF_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{8,64}$")


def _audit_subscription(db: Session, request: Request, pub: Pub, before: dict) -> None:
    """Linking, pausing and unlinking a subscription decides whether a pub can
    work at all, so it belongs in the audit log like every other admin change (#299)."""
    changes = admin_audit.diff(before, admin_audit.values(pub))
    if changes:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, pub, changes)


@router.post("/{pub_id:int}/subscription")
@require_admin()
async def update_subscription(request: Request, pub_id: int, subscription_ref: str = Form(""),
                              plan_status: str = Form(PLAN_ACTIVE), csrf_token: str = Form(""),
                              db: Session = Depends(get_db)):
    """Link a pub to a KaufDeinQuiz Pub-Abo (or unlink it), e.g. after a 409 pub_name_taken."""
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    ref = (subscription_ref or "").strip()
    before = admin_audit.values(pub)
    if not ref:
        pub.subscription_ref = None
        pub.plan = None
        pub.plan_status = PLAN_ACTIVE
        pub.entitlement_issued_at = None
        pub.entitlement_event_id = None
        _audit_subscription(db, request, pub, before)
        db.commit()
        _flash(request, "Subscription link removed. The pub is no longer paused by a subscription.")
        return _redirect(f"{PUBS_URL}/{pub.id}")
    if not SUBSCRIPTION_REF_PATTERN.match(ref):
        _flash(request, "The subscription reference looks wrong (8 to 64 letters, digits, - _ . :).", "error")
        return _redirect(f"{PUBS_URL}/{pub.id}")
    taken = db.query(Pub.id).filter(Pub.subscription_ref == ref, Pub.id != pub.id).first()
    if taken is not None:
        _flash(request, "This subscription reference already belongs to another pub.", "error")
        return _redirect(f"{PUBS_URL}/{pub.id}")
    if pub.subscription_ref != ref:
        # A new link: the next delivery from the shop is applied in full.
        pub.entitlement_issued_at = None
        pub.entitlement_event_id = None
    pub.subscription_ref = ref
    pub.plan = PLAN_SUBSCRIPTION
    pub.plan_status = PLAN_FROZEN if plan_status == PLAN_FROZEN else PLAN_ACTIVE
    _audit_subscription(db, request, pub, before)
    db.commit()
    _flash(request, "Subscription saved.")
    return _redirect(f"{PUBS_URL}/{pub.id}")


@router.post("/{pub_id:int}/publicans")
@require_admin()
async def add_publican(request: Request, pub_id: int, identifier: str = Form(""),
                       csrf_token: str = Form(""), db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    matches = _find_users(db, identifier)
    user = matches[0] if len(matches) == 1 else None
    if len(matches) > 1:
        # One account's username is another account's e-mail: never guess.
        _flash(request, "This matches more than one account. Use the exact e-mail address instead.", "error")
    elif user is None:
        _flash(request, "No active account with this username or e-mail. The publican must register first.",
               "error")
    elif any(link.user_id == user.id for link in pub.publicans):
        _flash(request, "%(user)s is already a publican of %(pub)s.", "error", user=user.username, pub=pub.name)
    else:
        link = PubPublican(pub_id=pub.id, user_id=user.id, created_by=request.session.get("user_id"))
        db.add(link)
        admin_audit.audit(db, request.user, admin_audit.ROLE_GRANT, link,
                          {"role": "pub_publican", "pub_id": pub.id, "user_id": user.id},
                          label=f"{user.username} @ {pub.name}")
        db.commit()
        _flash(request, "%(user)s is now a publican of %(pub)s.", user=user.username, pub=pub.name)
    return _redirect(f"{PUBS_URL}/{pub.id}")


@router.post("/{pub_id:int}/publicans/{link_id:int}/delete")
@require_admin()
async def remove_publican(request: Request, pub_id: int, link_id: int, csrf_token: str = Form(""),
                          db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    link = db.query(PubPublican).filter(PubPublican.id == link_id, PubPublican.pub_id == pub.id).first()
    if link is not None:
        admin_audit.audit(db, request.user, admin_audit.ROLE_REVOKE, link,
                          {"role": "pub_publican", "pub_id": pub.id, "user_id": link.user_id},
                          label=f"{link.user.username if link.user else link.user_id} @ {pub.name}")
        db.delete(link)
        db.commit()
        _flash(request, "Publican removed.")
    return _redirect(f"{PUBS_URL}/{pub.id}")


@router.post("/{pub_id:int}/leagues")
@require_admin()
async def link_league(request: Request, pub_id: int, league_id: str = Form(""), csrf_token: str = Form(""),
                      db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    try:
        league = db.get(League, int(league_id))
    except (TypeError, ValueError):
        league = None
    if league is None or league.pub_id is not None or league.pub_group_id is not None:
        _flash(request, "This league cannot be linked (it already belongs to a pub or group).", "error")
    else:
        league.pub_id = pub.id
        admin_audit.audit(db, request.user, admin_audit.UPDATE, league, {"pub_id": [None, pub.id]})
        db.commit()
        _flash(request, "League \"%(league)s\" now belongs to %(pub)s.", league=league.name, pub=pub.name)
    return _redirect(f"{PUBS_URL}/{pub.id}")


@router.post("/{pub_id:int}/leagues/{league_id:int}/unlink")
@require_admin()
async def unlink_league(request: Request, pub_id: int, league_id: int, csrf_token: str = Form(""),
                        db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    league = db.get(League, league_id)
    if league is not None and league.pub_id == pub.id:
        league.pub_id = None
        admin_audit.audit(db, request.user, admin_audit.UPDATE, league, {"pub_id": [pub.id, None]})
        db.commit()
        _flash(request, "League \"%(league)s\" no longer belongs to %(pub)s.", league=league.name, pub=pub.name)
    return _redirect(f"{PUBS_URL}/{pub.id}")


@router.post("/{pub_id:int}/house-league")
@require_admin()
async def create_house_league(request: Request, pub_id: int, csrf_token: str = Form(""),
                              db: Session = Depends(get_db)):
    verify_csrf_token(request, csrf_token)
    pub = _get_pub(db, pub_id)
    name, slug = pub.name[:100], pub.slug
    if db.query(League.id).filter(or_(func.lower(League.name) == name.casefold(), League.slug == slug)).first():
        _flash(request, "A league with this pub's name or slug already exists. Link it instead.", "error")
        return _redirect(f"{PUBS_URL}/{pub.id}")
    league = League(name=name, slug=slug, publisher_name=pub.name[:100], is_active=True, pub_id=pub.id)
    db.add(league)
    db.flush()
    admin_audit.audit(db, request.user, admin_audit.CREATE, league, admin_audit.created(league))
    db.commit()
    _flash(request, "League \"%(league)s\" created for %(pub)s. Add a season on the league page.", league=league.name,
           pub=pub.name)
    return _redirect(f"{PUBS_URL}/{pub.id}")


# --- Pub groups (feature flag) ------------------------------------------------

def _require_groups() -> None:
    if not pub_groups_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def _get_group(db: Session, group_id: int) -> PubGroup:
    group = db.get(PubGroup, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def _group_page(request, db, group, values, errors=None, status_code=200):
    pubs = db.query(Pub).filter(Pub.is_active == True).order_by(Pub.name).all()  # noqa: E712
    members = group_members(db, group) if group is not None else []
    return templates.TemplateResponse("admin/pubs/group_form.html", {
        "request": request, "user": request.user, "group": group, "values": values, "errors": errors or {},
        "csrf_token": get_csrf_token(request), "flash": request.session.pop(FLASH_KEY, None),
        "members": members, "candidates": [pub for pub in pubs if pub not in members],
    }, status_code=status_code)


@groups_router.get("", response_class=HTMLResponse)
@require_admin()
async def list_groups(request: Request, db: Session = Depends(get_db)):
    _require_groups()
    groups = db.query(PubGroup).order_by(PubGroup.name).all()
    return templates.TemplateResponse("admin/pubs/groups.html", {
        "request": request, "user": request.user, "groups": groups, "flash": request.session.pop(FLASH_KEY, None),
    })


@groups_router.get("/new", response_class=HTMLResponse)
@require_admin()
async def new_group_form(request: Request, db: Session = Depends(get_db)):
    _require_groups()
    return _group_page(request, db, None, {"name": "", "slug": "", "description": "", "is_active": False,
                                           "exchange_points": False})


def _group_values(name, slug, description, is_active, exchange_points):
    name = _clean(name, 100)
    return {"name": name, "slug": _clean(slug, 120).lower() or slugify(name),
            "description": (description or "").strip()[:2000], "is_active": bool(is_active),
            "exchange_points": bool(exchange_points)}


@groups_router.post("/new")
@require_admin()
async def create_group(request: Request, name: str = Form(""), slug: str = Form(""), description: str = Form(""),
                       is_active: Optional[str] = Form(None), exchange_points: Optional[str] = Form(None),
                       csrf_token: str = Form(""), db: Session = Depends(get_db)):
    _require_groups()
    verify_csrf_token(request, csrf_token)
    values = _group_values(name, slug, description, is_active, exchange_points)
    errors = _validate(request, db, PubGroup, values["name"], values["slug"])
    if errors:
        return _group_page(request, db, None, values, errors, status_code=400)
    group = PubGroup(**values)
    group.description = group.description or None
    db.add(group)
    db.flush()
    admin_audit.audit(db, request.user, admin_audit.CREATE, group, admin_audit.created(group))
    db.commit()
    _flash(request, "Group \"%(group)s\" created.", group=group.name)
    return _redirect(f"{GROUPS_URL}/{group.id}")


@groups_router.get("/{group_id:int}", response_class=HTMLResponse)
@require_admin()
async def edit_group_form(request: Request, group_id: int, db: Session = Depends(get_db)):
    _require_groups()
    group = _get_group(db, group_id)
    values = {"name": group.name, "slug": group.slug, "description": group.description or "",
              "is_active": group.is_active, "exchange_points": group.exchange_points}
    return _group_page(request, db, group, values)


@groups_router.post("/{group_id:int}")
@require_admin()
async def update_group(request: Request, group_id: int, name: str = Form(""), slug: str = Form(""),
                       description: str = Form(""), is_active: Optional[str] = Form(None),
                       exchange_points: Optional[str] = Form(None), csrf_token: str = Form(""),
                       db: Session = Depends(get_db)):
    _require_groups()
    verify_csrf_token(request, csrf_token)
    group = _get_group(db, group_id)
    values = _group_values(name, slug, description, is_active, exchange_points)
    errors = _validate(request, db, PubGroup, values["name"], values["slug"], record_id=group.id)
    if errors:
        return _group_page(request, db, group, values, errors, status_code=400)
    before = admin_audit.values(group)
    for key, value in values.items():
        setattr(group, key, value)
    group.description = group.description or None
    changes = admin_audit.diff(before, admin_audit.values(group))
    if changes:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, group, changes)
    db.commit()
    _flash(request, "Group saved.")
    return _redirect(f"{GROUPS_URL}/{group.id}")


@groups_router.post("/{group_id:int}/members")
@require_admin()
async def add_member(request: Request, group_id: int, pub_id: str = Form(""), csrf_token: str = Form(""),
                     db: Session = Depends(get_db)):
    _require_groups()
    verify_csrf_token(request, csrf_token)
    group = _get_group(db, group_id)
    try:
        pub = db.get(Pub, int(pub_id))
    except (TypeError, ValueError):
        pub = None
    if pub is not None and not any(member.pub_id == pub.id for member in group.members):
        db.add(PubGroupMember(group_id=group.id, pub_id=pub.id))
        admin_audit.audit(db, request.user, admin_audit.UPDATE, group, {"member_added": {"pub_id": pub.id,
                                                                                          "pub": pub.name}})
        db.commit()
        _flash(request, "%(pub)s joined %(group)s.", pub=pub.name, group=group.name)
    return _redirect(f"{GROUPS_URL}/{group.id}")


@groups_router.post("/{group_id:int}/members/{pub_id:int}/delete")
@require_admin()
async def remove_member(request: Request, group_id: int, pub_id: int, csrf_token: str = Form(""),
                        db: Session = Depends(get_db)):
    _require_groups()
    verify_csrf_token(request, csrf_token)
    group = _get_group(db, group_id)
    member = db.query(PubGroupMember).filter_by(group_id=group.id, pub_id=pub_id).first()
    if member is not None:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, group, {"member_removed": {"pub_id": pub_id}})
        db.delete(member)
        db.commit()
        _flash(request, "Pub removed from the group.")
    return _redirect(f"{GROUPS_URL}/{group.id}")


@groups_router.post("/{group_id:int}/league")
@require_admin()
async def create_group_league(request: Request, group_id: int, csrf_token: str = Form(""),
                              db: Session = Depends(get_db)):
    """The group league carries the seasons of the group table (no nights of its own)."""
    _require_groups()
    verify_csrf_token(request, csrf_token)
    group = _get_group(db, group_id)
    if group.leagues:
        _flash(request, "This group already has a group league.", "error")
        return _redirect(f"{GROUPS_URL}/{group.id}")
    name, slug = group.name[:100], f"group-{group.slug}"[:120]
    if db.query(League.id).filter(or_(func.lower(League.name) == name.casefold(), League.slug == slug)).first():
        _flash(request, "A league with this group's name or slug already exists.", "error")
        return _redirect(f"{GROUPS_URL}/{group.id}")
    league = League(name=name, slug=slug, publisher_name=name, is_active=True, pub_group_id=group.id)
    db.add(league)
    db.flush()
    admin_audit.audit(db, request.user, admin_audit.CREATE, league, admin_audit.created(league))
    db.commit()
    _flash(request, "Group league created. Add its season on the league page.")
    return _redirect(f"{GROUPS_URL}/{group.id}")


# --- Public group table (feature flag) -----------------------------------------

@public_router.get("/groups/{slug}", response_class=HTMLResponse)
async def group_table(request: Request, slug: str, year: Optional[int] = None, season: Optional[str] = None,
                      db: Session = Depends(get_db)):
    _require_groups()
    group = db.query(PubGroup).filter(PubGroup.slug == slug.lower(), PubGroup.is_active == True).first()  # noqa: E712
    if group is None:
        raise HTTPException(status_code=404, detail="Not Found")
    from datetime import date, datetime, timedelta

    year = year if year and 2000 <= year <= 2100 else date.today().year
    cutoff, until = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    group_league = next((league for league in group.leagues if league.is_active), None)
    seasons, selected = [], None
    if group_league is not None:
        # A group with a group league uses its seasons, also for past seasons
        # (?season=<id>); ?year= without a season picks the season starting that year.
        seasons = league_seasons(db, group_league.id)
        if season:
            selected = resolve_season(db, group_league.id, season)
        elif "year" in request.query_params:
            selected = next((s for s in seasons if s.start_date.year == year), None)
        else:
            selected = current_season(db, group_league.id)
        if selected is not None:
            window = season_window(selected)
            cutoff, until = window.cutoff, window.until
    period_end = (until - timedelta(days=1)).date()
    return templates.TemplateResponse("group_table.html", {
        "request": request, "user": request.user, "group": group, "members": group_members(db, group), "year": year,
        "seasons": seasons, "season": selected, "period_start": cutoff.date(), "period_end": period_end,
        "rows": group_standings(db, group, cutoff=cutoff, until=until),
    })
