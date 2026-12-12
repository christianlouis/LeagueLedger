from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ...db import SessionLocal, get_db  # actions.py imports get_db from here during the circular import
from . import actions, views

router = APIRouter()

# TODO(#116): duplicate of app.db.get_db; drop it once the import cycle is untangled.
def get_db():  # noqa: F811
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Main routes for teams
@router.get("/", response_class=HTMLResponse)
def list_teams(request: Request, db: Session = Depends(get_db)):
    """List all available teams"""
    # No need to explicitly get current user - it's in request.state.user 
    # from middleware and will be passed to the template
    return views.list_teams_view(request, db)

@router.get("/{team_id}", response_class=HTMLResponse)
def team_detail(request: Request, team_id: int, db: Session = Depends(get_db)):
    """Show details for a specific team."""
    # User is already available in request.state.user
    return views.team_detail_view(request, team_id, db)

@router.get("/{team_id}/join", response_class=HTMLResponse)
async def join_team_page(request: Request, team_id: int, db: Session = Depends(get_db)):
    """Page for joining a team"""
    # User is already available in request.state.user
    return await views.join_team_page_view(request, team_id, db)

# Action routes
router.add_api_route("/create", actions.create_team_post, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/{team_id}/join", actions.join_team_request, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/join/{team_id}", actions.direct_join_team, methods=["POST"])
router.add_api_route("/{team_id}/leave", actions.leave_team, methods=["POST"])
router.add_api_route("/{team_id}/update", actions.update_team, methods=["POST"])

# Add these new routes for handling join requests
@router.get("/approve-request/{token}", response_class=HTMLResponse)
async def approve_join_request(request: Request, token: str, background_tasks: BackgroundTasks,
                               db: Session = Depends(get_db)):
    """Approve a team join request using the provided token"""
    # User is already available in request.state.user
    # The mail to the player goes out on the request's own background tasks; a
    # fresh BackgroundTasks() object is never run by anyone (#299).
    return await actions.approve_join_request(request, token, db, background_tasks)

@router.get("/deny-request/{token}", response_class=HTMLResponse)
async def deny_join_request(request: Request, token: str, background_tasks: BackgroundTasks,
                            db: Session = Depends(get_db)):
    """Deny a team join request using the provided token"""
    # User is already available in request.state.user
    # The mail to the player goes out on the request's own background tasks; a
    # fresh BackgroundTasks() object is never run by anyone (#299).
    return await actions.deny_join_request(request, token, db, background_tasks)
