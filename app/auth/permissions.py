import inspect
from functools import wraps
from typing import List, Optional, Callable, Union
from starlette.authentication import requires
from fastapi import Request, HTTPException, status
from fastapi.responses import RedirectResponse

def require_auth(redirect_url: Optional[str] = None):
    """
    Decorator to require authentication for FastAPI route handlers.
    This uses Starlette's requires decorator with the "authenticated" scope.
    
    Args:
        redirect_url: URL to redirect to if user is not authenticated (optional).
                     If not provided, returns a 401 Unauthorized error.
                     
    Example:
        @router.get("/protected")
        @require_auth(redirect_url="/auth/login")
        async def protected_route(request: Request):
            return {"user": request.user.display_name}
    """
    return requires(
        "authenticated", 
        status_code=status.HTTP_401_UNAUTHORIZED,
        redirect=redirect_url
    )

def _request_from_call(args, kwargs) -> Optional[Request]:
    request = kwargs.get("request")
    if isinstance(request, Request):
        return request
    for arg in args:
        if isinstance(arg, Request):
            return arg
    return None


def require_admin(redirect_url: Optional[str] = None):
    """
    Decorator to require admin privileges for FastAPI route handlers.

    Unlike Starlette's ``requires`` (whose ``redirect`` argument is a *route
    name* and raised ``NoMatchFound`` -> HTTP 500 when given a path), this
    takes a plain URL path:

    * anonymous visitors are redirected to ``redirect_url`` (or get 401),
    * logged-in users without the ``admin`` scope always get 403 - sending
      them to the login page again would just loop.

    Example:
        @router.get("/admin-only")
        @require_admin(redirect_url="/auth/login?next=/admin/")
        async def admin_only_route(request: Request):
            return {"message": "You are an admin"}
    """
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request = _request_from_call(args, kwargs)
            if request is None:
                raise RuntimeError(f"{func.__name__} needs a 'request: Request' parameter for require_admin")
            user = request.scope.get("user")
            scopes = getattr(request.scope.get("auth"), "scopes", []) or []
            if user is None or not getattr(user, "is_authenticated", False):
                if redirect_url:
                    return RedirectResponse(redirect_url, status_code=status.HTTP_303_SEE_OTHER)
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Login required")
            if "admin" not in scopes:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
            result = func(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        return wrapper
    return decorator

def require_verified(redirect_url: Optional[str] = None):
    """
    Decorator to require verified users for FastAPI route handlers.
    This uses Starlette's requires decorator with the "verified" scope.
    
    Args:
        redirect_url: URL to redirect to if user is not verified (optional).
                     If not provided, returns a 403 Forbidden error.
                     
    Example:
        @router.get("/verified-only")
        @require_verified(redirect_url="/auth/verify-email")
        async def verified_only_route(request: Request):
            return {"message": "Your email is verified"}
    """
    return requires(
        "verified", 
        status_code=status.HTTP_403_FORBIDDEN,
        redirect=redirect_url
    )

def require_team_captain(team_id_param: str = "team_id"):
    """
    Decorator to require team captain privileges for a specific team.
    This decorator doesn't use Starlette's requires as it needs access to
    path parameters and the database to check team captain status.
    
    Args:
        team_id_param: Name of the path parameter that contains the team ID.
                      
    Example:
        @router.get("/teams/{team_id}/manage")
        @require_team_captain()
        async def manage_team(request: Request, team_id: int):
            return {"message": f"You are the captain of team {team_id}"}
    """
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request = kwargs.get("request") or next(
                (arg for arg in args if isinstance(arg, Request)), None
            )
            
            if not request:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Request object not found in endpoint arguments"
                )
                
            # Check if user is authenticated
            if not request.user.is_authenticated:
                return RedirectResponse(
                    url=f"/auth/login?next={request.url.path}", 
                    status_code=status.HTTP_303_SEE_OTHER
                )
                
            # Get team_id from path parameters
            team_id = kwargs.get(team_id_param)
            if not team_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Team ID parameter '{team_id_param}' not found"
                )
                
            # Get database session
            from sqlalchemy.orm import Session
            from ..db import SessionLocal
            from ..models import TeamMembership
            
            db = SessionLocal()
            try:
                # Check if user is team captain
                membership = db.query(TeamMembership).filter(
                    TeamMembership.team_id == team_id,
                    TeamMembership.user_id == int(request.user.identity),
                    TeamMembership.is_captain == True
                ).first()
                
                if not membership:
                    return RedirectResponse(
                        url=f"/teams/{team_id}", 
                        status_code=status.HTTP_303_SEE_OTHER
                    )
            finally:
                db.close()
                
            return await func(*args, **kwargs)
        return wrapper
    return decorator

def get_admin_user(request: Request):
    """FastAPI dependency: the authenticated admin user, or 401/403.

    Unlike the decorator-based ``require_admin`` this does not need a route
    name for redirects and works on sync and async endpoints alike. It relies
    on ``AuthenticationMiddleware`` having populated ``request.user`` /
    ``request.auth``.
    """
    user = request.user if "user" in request.scope else None
    if user is None or not getattr(user, "is_authenticated", False):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Login required")
    scopes = getattr(request.scope.get("auth"), "scopes", []) or []
    if "admin" not in scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
    return user
