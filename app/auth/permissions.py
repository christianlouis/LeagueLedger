import inspect
from functools import wraps
from typing import Callable, Optional

from fastapi import HTTPException, Request, status
from fastapi.responses import RedirectResponse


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
