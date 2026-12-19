from fastapi import APIRouter, Request, Depends, Form, HTTPException, status, BackgroundTasks
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from typing import Optional, List, Dict, Any
import logging
import secrets
import os
import time
import uuid
import re
import shutil
from pathlib import Path
from urllib.parse import quote_plus
from starlette.status import HTTP_303_SEE_OTHER, HTTP_302_FOUND
from sqlalchemy import func
from sqlalchemy.orm import Session
from datetime import datetime, timedelta

from ..base_url import public_base_url
from ..db import get_db
from ..models import User
from ..auth.oauth import oauth_manager
from ..auth.linking import (
    OAuthLinkError,
    connected_providers,
    link_identity,
    resolve_oauth_user,
    unlink_identity,
)
from ..auth.apple import open_callback as open_apple_callback, seal_callback as seal_apple_callback
from ..templates_config import templates
from ..security import verify_password, get_password_hash
from ..security_config import get_secret_key, safe_next_url
from ..utils.mail import send_password_reset_email
from ..i18n import SESSION_LANGUAGE_KEY, mail_language, request_language, translate
from ..language import set_user_language, start_session_language
from ..utils.rate_limit import RateLimiter
from ..utils.uploads import (
    MAX_UPLOAD_BYTES,
    UploadRejected,
    declared_body_size,
    delete_profile_picture_file,
    store_profile_picture,
)

logger = logging.getLogger(__name__)

# Session key: where to send the user after login (QR claim, player check-in).
LOGIN_NEXT_KEY = "login_next"
# Session key: the invitation being accepted across the login (#214); kept by the reset below.
PENDING_INVITE_KEY = "pending_invite"
# Session key: a signed-in user is connecting another login provider (profile page).
OAUTH_CONNECT_KEY = "oauth_connect"
OAUTH_CONNECT_TTL_SECONDS = 15 * 60
OAUTH_CONNECT_TOKEN_KEY = "oauth_connect_token"

# 3 to 30 characters; the same rule as the profile form and app/views/invitations.py.
USERNAME_PATTERN = re.compile(r"[a-zA-Z0-9_-]{3,30}")

router = APIRouter(tags=["Auth"])

# Brute-force protection (#68): per targeted account (main defence) and a
# looser per-client-IP cap. Behind a reverse proxy the IP is only meaningful
# with uvicorn --proxy-headers and FORWARDED_ALLOW_IPS set (see Dockerfile).
# A whole pub shares one address (the pub's WiFi), and on a league night many
# players sign in within minutes: the per-address limit must leave room for a
# full house. The per-account limit below is what stops password guessing.
login_ip_limiter = RateLimiter(max_requests=300, window_seconds=300)
login_account_limiter = RateLimiter(max_requests=5, window_seconds=300)
# Mail-sending endpoints (password reset) per client IP.
mail_limiter = RateLimiter(max_requests=5, window_seconds=900)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: Optional[str] = None, message: Optional[str] = None, db: Session = Depends(get_db)):
    """Login page route"""
    # Check if user is already logged in
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
        # If user is already logged in, show a message
        if not message:
            message = "You are already logged in."
    
    # Remember where to go after login (QR claim, check-in); survives the
    # OAuth round trip and the register -> verify -> login detour.
    requested_next = request.query_params.get("next")
    if requested_next and safe_next_url(requested_next, ""):
        request.session[LOGIN_NEXT_KEY] = safe_next_url(requested_next, "")

    # Get available OAuth providers for the login screen
    oauth_providers = oauth_manager.get_available_providers()
    
    return templates.TemplateResponse(
        "auth/login.html", 
        {
            "request": request, 
            "error": error, 
            "message": message,
            "user": user,
            "oauth_providers": oauth_providers
        }
    )

@router.post("/login", response_class=HTMLResponse)
async def login_post(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle login form submission"""
    error = None

    account_key = (username or "").strip().lower()
    ip_allowed = login_ip_limiter.allow(f"ip:{_client_ip(request)}")
    account_allowed = login_account_limiter.allow(f"account:{account_key}")
    if not (ip_allowed and account_allowed):
        logger.warning("Login rate limit hit for %r from %s", account_key, _client_ip(request))
        return templates.TemplateResponse(
            "auth/login.html",
            {
                "request": request,
                "error": "Too many login attempts. Please wait a few minutes and try again.",
                "oauth_providers": oauth_manager.get_available_providers()
            },
            status_code=429,
        )
    
    # Look up the user by username or email
    user = db.query(User).filter(
        (func.lower(User.username) == username.lower()) | (func.lower(User.email) == username.lower())
    ).first()
    
    # Check if user exists and password is correct
    # One generic message so the form does not reveal which accounts exist.
    if not user or not user.hashed_password or not verify_password(password, user.hashed_password):
        error = "Invalid username/email or password"
    elif not user.is_active:
        error = "This account has been deactivated"
    elif not user.is_verified and not user.is_oauth_user:
        # For unverified users, show special error message with option to resend verification
        # Pass user ID in the template to enable resending verification email
        return templates.TemplateResponse(
            "auth/login.html", 
            {
                "request": request, 
                "error": "Please verify your email address before logging in",
                "oauth_providers": oauth_manager.get_available_providers(),
                "unverified_user_id": user.id,
                "unverified_email": user.email
            }
        )
    
    # If any error was detected, return to the login page with the error message
    if error:
        return templates.TemplateResponse(
            "auth/login.html",
            {
                "request": request,
                "error": error,
                "oauth_providers": oauth_manager.get_available_providers()
            }
        )
    
    # Set session data (fresh session: drop the pre-login state)
    pending_next = request.session.get(LOGIN_NEXT_KEY)
    pending_invite = request.session.get(PENDING_INVITE_KEY)
    ui_language = request_language(request)
    request.session.clear()
    if pending_invite:
        request.session[PENDING_INVITE_KEY] = pending_invite
    start_session_language(request, user, ui_language)

    # Update the last login timestamp (and a newly adopted language preference)
    user.last_login = datetime.utcnow()
    db.commit()

    request.session["user_id"] = user.id
    request.session["username"] = user.username
    request.session["is_authenticated"] = True
    request.session["is_admin"] = user.is_admin
    
    # Redirect to dashboard or previously requested page
    next_page = safe_next_url(request.query_params.get("next") or pending_next, _home_after_login(db, user))
    return RedirectResponse(next_page, status_code=HTTP_303_SEE_OTHER)

def _home_after_login(db: Session, user: User) -> str:
    """Where a sign-in without a target lands: at the user's next task.

    Quizmasters, publicans and admins go to the quizmaster page, players to
    their dashboard.
    """
    from ..quiz_results import is_quizmaster

    return "/quizmaster/" if is_quizmaster(db, user) else "/dashboard"


@router.get("/register", response_class=HTMLResponse)
async def register_page(request: Request, error: Optional[str] = None, db: Session = Depends(get_db)):
    """Registration page route"""
    # Check if user is already logged in
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
        # If no specific error is set, inform user they're already registered
        if not error:
            error = "You are already registered and logged in. You can logout first if you want to create a new account."
    
    return templates.TemplateResponse(
        "auth/register.html", 
        {"request": request, "error": error, "user": user}  # Add user to context
    )

@router.post("/register", response_class=HTMLResponse)
async def register_post(
    request: Request,
    background_tasks: BackgroundTasks,
    username: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle registration form submission"""
    # Same rule as the profile and the invitation sign-up (#299): without it a
    # name with spaces or an "@" could be registered but never edited again.
    username = username.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        return templates.TemplateResponse(
            "auth/register.html",
            {"request": request,
             "error": "Usernames have 3 to 30 characters: letters, numbers, underscores and hyphens."}
        )

    # Validate passwords match
    if password != confirm_password:
        return templates.TemplateResponse(
            "auth/register.html", 
            {"request": request, "error": "Passwords do not match"}
        )
    
    # Validate password strength
    password_validation_error = validate_password_strength(password)
    if password_validation_error:
        return templates.TemplateResponse(
            "auth/register.html",
            {"request": request, "error": password_validation_error}
        )
    
    # Check if username already exists
    if db.query(User).filter(func.lower(User.username) == username.lower()).first():
        return templates.TemplateResponse(
            "auth/register.html", 
            {"request": request, "error": "Username already taken"}
        )
    
    # Check if email already exists
    if db.query(User).filter(func.lower(User.email) == email.lower()).first():
        return templates.TemplateResponse(
            "auth/register.html", 
            {"request": request, "error": "Email already registered"}
        )
    
    try:
        # Create the user with verification token
        verification_token = secrets.token_urlsafe(32)
        expiration = datetime.utcnow() + timedelta(hours=24)
        
        new_user = User(
            username=username,
            email=email,
            hashed_password=get_password_hash(password),
            is_verified=False,
            verification_token=verification_token,
            verification_token_expires_at=expiration,
            last_verification_email_sent=datetime.utcnow(),
            language=request_language(request),
        )
        
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        
        # Send verification email
        try:
            from ..utils.mail import send_verification_email
            await send_verification_email(
                email=email,
                username=username,
                verification_token=verification_token,
                background_tasks=background_tasks,
                lang=mail_language(new_user, request),
            )
        except Exception as e:
            print(f"Failed to send verification email: {str(e)}")
            # We'll show success anyway, but log the error
        
        # Return success template
        return templates.TemplateResponse(
            "auth/registration_success.html", 
            {"request": request, "email_verification_required": True}
        )
    except Exception as e:
        print(f"Registration error: {str(e)}")
        return templates.TemplateResponse(
            "auth/register.html", 
            {"request": request, "error": "An error occurred during registration"}
        )

@router.get("/verify-email", response_class=HTMLResponse)
async def verify_email(
    request: Request,
    background_tasks: BackgroundTasks,
    token: str,
    db: Session = Depends(get_db)
):
    """Verify user email address with verification token"""
    # Find user by verification token
    user = db.query(User).filter(User.verification_token == token).first()
    
    # Check if token exists and hasn't expired
    if not user or not user.verification_token_expires_at or user.verification_token_expires_at < datetime.utcnow():
        return templates.TemplateResponse(
            "auth/verification_error.html",
            {"request": request, "error": "Invalid or expired verification link"}
        )
    
    # Mark user as verified and clear verification token
    user.is_verified = True
    user.verification_token = None
    user.verification_token_expires_at = None
    db.commit()
    
    # Send welcome email in the background
    try:
        from ..utils.mail import send_welcome_email
        await send_welcome_email(
            email_to=user.email,
            username=user.username,
            background_tasks=background_tasks,
            lang=mail_language(user, request),
        )
    except Exception as e:
        print(f"Failed to queue welcome email: {str(e)}")
    
    # Redirect to login page with success message
    return templates.TemplateResponse(
        "auth/verification_success.html",
        {"request": request, "username": user.username}
    )

@router.get("/resend-verification", response_class=HTMLResponse)
async def resend_verification(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks()
):
    """Resend verification email with cooldown period"""
    # Get the user
    user = db.query(User).filter(User.id == user_id).first()
    
    if not user:
        return RedirectResponse(
            "/auth/login?error=User+not+found", 
            status_code=HTTP_303_SEE_OTHER
        )
    
    # Check if user is already verified
    if user.is_verified:
        return RedirectResponse(
            "/auth/login?message=Your+account+is+already+verified.+Please+log+in.", 
            status_code=HTTP_303_SEE_OTHER
        )
    
    # Check cooldown period (1 hour)
    if user.last_verification_email_sent and (datetime.utcnow() - user.last_verification_email_sent) < timedelta(hours=1):
        # Calculate time remaining in cooldown
        time_since_last_email = datetime.utcnow() - user.last_verification_email_sent
        minutes_remaining = max(0, 60 - int(time_since_last_email.total_seconds() / 60))
        
        cooldown_error = translate(
            "Verification email was recently sent. Please wait %(minutes)s minutes before requesting another one.",
            request_language(request),
        ) % {"minutes": minutes_remaining}
        return RedirectResponse(
            f"/auth/login?error={quote_plus(cooldown_error)}", 
            status_code=HTTP_303_SEE_OTHER
        )
    
    # Generate new verification token
    verification_token = secrets.token_urlsafe(32)
    expiration = datetime.utcnow() + timedelta(hours=24)
    
    # Update user record
    user.verification_token = verification_token
    user.verification_token_expires_at = expiration
    user.last_verification_email_sent = datetime.utcnow()
    db.commit()
    
    # Send verification email
    try:
        from ..utils.mail import send_verification_email
        await send_verification_email(
            email=user.email,
            username=user.username,
            verification_token=verification_token,
            background_tasks=background_tasks,
            lang=mail_language(user, request),
        )
        
        return RedirectResponse(
            "/auth/login?message=Verification+email+has+been+resent.+Please+check+your+inbox.", 
            status_code=HTTP_303_SEE_OTHER
        )
    except Exception as e:
        print(f"Failed to send verification email: {str(e)}")
        return RedirectResponse(
            "/auth/login?error=Failed+to+send+verification+email.+Please+try+again+later.", 
            status_code=HTTP_303_SEE_OTHER
        )

def oauth_redirect_uri(request: Request, provider_id: str) -> str:
    """Callback URL registered at the identity provider.

    Behind a TLS-terminating ingress ``request.base_url`` is ``http://``, which
    the provider rejects. When LEAGUELEDGER_BASE_URL is set, it is the public
    origin and wins; otherwise (local development) the request URL is used.
    """
    return f"{public_base_url(request)}/auth/oauth-callback/{provider_id}"


@router.get("/oauth-login/{provider_id}")
async def oauth_login(request: Request, provider_id: str):
    """Start the OAuth login flow for the specified provider"""
    # Generate the redirect URI
    redirect_uri = oauth_redirect_uri(request, provider_id)
    
    # Request a login URL from the provider
    try:
        # A plain login never finishes an abandoned "connect" round trip.
        request.session.pop(OAUTH_CONNECT_KEY, None)
        # Set a session ID to validate the callback
        if "session_id" not in request.session:
            request.session["session_id"] = str(uuid.uuid4())
            
        # Get the authorization URL
        auth_url = await oauth_manager.get_login_url(request, provider_id, redirect_uri)
        
        # Redirect to the authorization URL
        return RedirectResponse(auth_url)
    except Exception as e:
        print(f"OAuth login error: {str(e)}")
        return RedirectResponse(
            f"/auth/login?error=OAuth+login+failed:+{str(e)}",
            status_code=HTTP_303_SEE_OTHER
        )

def _profile_redirect(*, message: str = "", error: str = "") -> RedirectResponse:
    key, text = ("error", error) if error else ("message", message)
    return RedirectResponse(
        f"/auth/profile?{key}={quote_plus(text)}#connected-logins",
        status_code=HTTP_303_SEE_OTHER,
    )


def connect_token(request: Request) -> str:
    """Per-session token for the profile's "Connect" links."""
    token = request.session.get(OAUTH_CONNECT_TOKEN_KEY)
    if not token:
        token = secrets.token_urlsafe(24)
        request.session[OAUTH_CONNECT_TOKEN_KEY] = token
    return token


@router.get("/connect/{provider_id}")
async def oauth_connect(
    request: Request, provider_id: str, token: str = "", db: Session = Depends(get_db)
):
    """Signed-in user connects another login provider (e.g. Google/Apple for an admin).

    Both logins are proven: the session belongs to the user, and the provider
    authenticates the identity in the round trip. The callback binds it to the
    session user instead of logging anyone in, so e-mail matching (and the
    admin restriction that comes with it) is not involved.

    A GET link, not a form: the CSP's ``form-action 'self'`` also applies to the
    redirect to the provider, so a form post would be blocked by the browser.
    The per-session ``token`` keeps other sites from starting the round trip.
    """
    user_id = request.session.get("user_id")
    user = db.query(User).filter(User.id == user_id).first() if user_id else None
    if user is None or not user.is_active:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    expected = request.session.get(OAUTH_CONNECT_TOKEN_KEY) or ""
    if not expected or not token or not secrets.compare_digest(str(token), str(expected)):
        return _profile_redirect(error="Connecting the login expired. Please try again.")
    available = {p["id"] for p in oauth_manager.get_available_providers()}
    if provider_id not in available:
        return _profile_redirect(error="This login provider is not available.")
    request.session["session_id"] = str(uuid.uuid4())  # fresh state for this round trip
    request.session[OAUTH_CONNECT_KEY] = {
        "user_id": user.id,
        "provider": provider_id,
        "started": int(time.time()),
    }
    try:
        auth_url = await oauth_manager.get_login_url(
            request, provider_id, oauth_redirect_uri(request, provider_id)
        )
    except Exception:
        logger.exception("Could not start connecting provider %s", provider_id)
        request.session.pop(OAUTH_CONNECT_KEY, None)
        return _profile_redirect(error="Connecting the login failed. Please try again.")
    return RedirectResponse(auth_url, status_code=HTTP_303_SEE_OTHER)


async def _finish_connect(request, db, provider_id, connect, redirect_uri, code):
    """Callback half of ``oauth_connect``: bind the identity to the session user."""
    started = int(connect.get("started") or 0) if isinstance(connect, dict) else 0
    age = int(time.time()) - started
    user_id = request.session.get("user_id")
    if (
        not isinstance(connect, dict)
        or connect.get("provider") != provider_id
        or not user_id
        or connect.get("user_id") != user_id
        or not 0 <= age <= OAUTH_CONNECT_TTL_SECONDS
    ):
        return _profile_redirect(error="Connecting the login expired. Please try again.")
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_active:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    try:
        user_info = await oauth_manager.get_user_info(request, provider_id, redirect_uri, code)
        if not user_info:
            return _profile_redirect(error="Could not retrieve user information")
        added = link_identity(db, user, provider_id, user_info)
    except OAuthLinkError as link_error:
        db.rollback()
        return _profile_redirect(error=str(link_error))
    except Exception:
        db.rollback()
        logger.exception("Connecting provider %s to account %s failed", provider_id, user_id)
        return _profile_redirect(error="Connecting the login failed. Please try again.")
    if added:
        return _profile_redirect(message="Login connected. You can now sign in with it.")
    return _profile_redirect(message="This login was already connected.")


@router.post("/disconnect/{provider_id}")
async def oauth_disconnect(request: Request, provider_id: str, db: Session = Depends(get_db)):
    """Remove a login provider that was connected from the profile."""
    user_id = request.session.get("user_id")
    user = db.query(User).filter(User.id == user_id).first() if user_id else None
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    if unlink_identity(db, user, provider_id):
        return _profile_redirect(message="Login disconnected.")
    return _profile_redirect(error="This login cannot be disconnected here.")


@router.post("/oauth-callback/apple")
async def apple_form_post_callback(request: Request):
    """Apple posts the callback cross-site (response_mode=form_post).

    The SameSite=Lax session cookie is not sent with this POST, so the session
    (state, nonce) is not available here - and touching ``request.session``
    would overwrite the user's cookie. Seal the form fields and bounce to the
    GET callback on our own origin, where the session cookie is sent again.
    """
    form = await request.form()
    sealed = seal_apple_callback(get_secret_key(), dict(form))
    return RedirectResponse(
        f"/auth/oauth-callback/apple?sealed={quote_plus(sealed)}",
        status_code=HTTP_303_SEE_OTHER,
    )


@router.get("/oauth-callback/{provider_id}")
async def oauth_callback(
    request: Request, 
    provider_id: str,
    code: Optional[str] = None, 
    state: Optional[str] = None, 
    error: Optional[str] = None, 
    sealed: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """Handle the OAuth callback for the specified provider"""
    if provider_id == "apple":
        # Apple only ever reaches us through apple_form_post_callback.
        payload = open_apple_callback(get_secret_key(), sealed) if sealed else None
        if payload is None:
            return RedirectResponse(
                "/auth/login?error=Apple+login+expired.+Please+try+again.",
                status_code=HTTP_303_SEE_OTHER
            )
        code = payload.get("code") or None
        state = payload.get("state") or None
        error = payload.get("error") or None
        request.state.apple_user = payload.get("user") or {}

    if error:
        return RedirectResponse(
            f"/auth/login?error={quote_plus('OAuth login failed: ' + error[:100])}",
            status_code=HTTP_303_SEE_OTHER
        )
    
    if not code:
        return RedirectResponse(
            "/auth/login?error=No+authorization+code+received", 
            status_code=HTTP_303_SEE_OTHER
        )
    
    # The state we sent in oauth_login must come back unchanged (login CSRF).
    expected_state = request.session.get("session_id")
    if not expected_state or not state or not secrets.compare_digest(str(state), str(expected_state)):
        return RedirectResponse(
            "/auth/login?error=OAuth+login+failed:+invalid+state.+Please+try+again.",
            status_code=HTTP_303_SEE_OTHER
        )

    # Generate the redirect URI that matches the one used in the initial request
    redirect_uri = oauth_redirect_uri(request, provider_id)

    connect = request.session.pop(OAUTH_CONNECT_KEY, None)
    if connect is not None:
        return await _finish_connect(request, db, provider_id, connect, redirect_uri, code)

    try:
        # Get normalized user info from the provider
        user_info = await oauth_manager.get_user_info(request, provider_id, redirect_uri, code)
        
        if not user_info:
            return RedirectResponse(
                "/auth/login?error=Could+not+retrieve+user+information", 
                status_code=HTTP_303_SEE_OTHER
            )
        
        try:
            user = resolve_oauth_user(db, provider_id, user_info).user
        except OAuthLinkError as link_error:
            db.rollback()
            return RedirectResponse(
                f"/auth/login?error={quote_plus(str(link_error))}",
                status_code=HTTP_303_SEE_OTHER
            )

        # Set session data (fresh session: drop the pre-login state)
        pending_next = request.session.get(LOGIN_NEXT_KEY)
        pending_invite = request.session.get(PENDING_INVITE_KEY)
        ui_language = request_language(request)
        request.session.clear()
        if pending_invite:
            request.session[PENDING_INVITE_KEY] = pending_invite
        start_session_language(request, user, ui_language)
        db.commit()
        request.session["user_id"] = user.id
        request.session["username"] = user.username
        request.session["is_authenticated"] = True
        request.session["is_admin"] = user.is_admin
        request.session["oauth_provider"] = provider_id  # Store the provider for possible UI customization
        
        # Redirect to dashboard or the requested next page
        next_page = safe_next_url(request.query_params.get("next") or pending_next, _home_after_login(db, user))
        return RedirectResponse(next_page, status_code=HTTP_303_SEE_OTHER)
        
    except Exception as e:
        logger.exception("OAuth callback error for provider %s", provider_id)
        return RedirectResponse(
            "/auth/login?error=OAuth+login+failed.+Please+try+again.", 
            status_code=HTTP_303_SEE_OTHER
        )

# Legacy route for backward compatibility
@router.get("/oauth-login")
async def legacy_oauth_login(request: Request):
    """Redirect to Authentik OAuth login for backward compatibility"""
    return RedirectResponse("/auth/oauth-login/authentik", status_code=HTTP_302_FOUND)

@router.get("/oauth-callback")
async def legacy_oauth_callback(
    request: Request, 
    code: Optional[str] = None, 
    state: Optional[str] = None, 
    error: Optional[str] = None, 
    db: Session = Depends(get_db)
):
    """Redirect to Authentik OAuth callback handler for backward compatibility"""
    params = []
    if code:
        params.append(f"code={code}")
    if state:
        params.append(f"state={state}")
    if error:
        params.append(f"error={error}")
    
    query_string = "&".join(params)
    redirect_url = f"/auth/oauth-callback/authentik"
    if query_string:
        redirect_url = f"{redirect_url}?{query_string}"
    
    return RedirectResponse(redirect_url, status_code=HTTP_302_FOUND)

@router.get("/logout")
async def logout(request: Request):
    """Log out the user (the page language stays as it was)"""
    language = request.session.get(SESSION_LANGUAGE_KEY)
    request.session.clear()
    if language:
        request.session[SESSION_LANGUAGE_KEY] = language
    return RedirectResponse("/", status_code=HTTP_303_SEE_OTHER)

@router.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request, db: Session = Depends(get_db)):
    """User profile page"""
    # Get the user ID from the session
    user_id = request.session.get("user_id")
    
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Fetch the actual user data from the database
    user = db.query(User).filter(User.id == user_id).first()
    
    if not user:
        # If user doesn't exist in the database but has a session, clear the session
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    connected = connected_providers(user)
    login_providers = [
        {**provider, "status": connected.get(provider["id"])}
        for provider in oauth_manager.get_available_providers()
    ]
    return templates.TemplateResponse(
        "auth/profile.html",
        {
            "request": request,
            "user": user,
            "error": request.query_params.get("error"),
            "login_providers": login_providers,
            "connect_token": connect_token(request) if login_providers else "",
            "home_pub_choices": home_pub_choices(db, user),
        }
    )


def home_pub_choices(db: Session, user: User):
    """Pubs a player may pick as home pub: where their teams play, plus the current one.

    Never a list of every pub on the platform: the white label keeps players in
    their pubs' world (app/tenant.py).
    """
    from ..models import League, Pub, Team, TeamMembership
    # Ids first: PostgreSQL cannot DISTINCT a row with a JSON column (pubs.feed_posts).
    pub_ids = (db.query(League.pub_id).join(Team, Team.league_id == League.id)
               .join(TeamMembership, TeamMembership.team_id == Team.id)
               .filter(TeamMembership.user_id == user.id, League.pub_id.isnot(None)).distinct())
    pubs = db.query(Pub).filter(Pub.id.in_(pub_ids), Pub.is_active == True).all()  # noqa: E712
    if user.home_pub_id and all(pub.id != user.home_pub_id for pub in pubs):
        current = db.get(Pub, user.home_pub_id)
        if current is not None and current.is_active:
            pubs.append(current)
    return sorted(pubs, key=lambda pub: pub.name.lower())


@router.post("/home-pub", response_class=HTMLResponse)
async def update_home_pub(
    request: Request,
    pub_id: str = Form("", max_length=12),
    db: Session = Depends(get_db),
):
    """The player's home pub: the app shows itself in this pub's look."""
    from .. import tenant
    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    choices = {str(pub.id): pub for pub in home_pub_choices(db, user)}
    if pub_id and pub_id not in choices:
        return _profile_message(request, "Please choose a pub from the list.")
    pub = choices.get(pub_id)
    user.home_pub_id = pub.id if pub is not None else None
    db.commit()
    if pub is not None:
        request.session[tenant.SESSION_KEY] = pub.slug
        request.session.pop("tenant_off", None)
    else:
        request.session.pop(tenant.SESSION_KEY, None)
        request.session["tenant_off"] = True
    return _profile_message(request, "Home pub saved.")


@router.post("/update-profile-picture", response_class=HTMLResponse)
async def update_profile_picture(
    request: Request,
    db: Session = Depends(get_db)
):
    """Handle profile picture upload"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    def reject(message: str, status_code: int = 400):
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": message},
            status_code=status_code,
        )

    # Check the declared length before the multipart body is parsed (Starlette
    # would spool a chunked upload of any size); allowance for multipart overhead.
    problem = declared_body_size(request.headers, MAX_UPLOAD_BYTES + 64 * 1024)
    if problem == "length_required":
        return reject("The upload could not be read. Please try again or use another browser.", 411)
    if problem == "too_large":
        return reject(f"File too large. The maximum size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.", 413)

    form = await request.form()
    file = form.get("file")
    if file is None or isinstance(file, str):
        return reject("Please choose an image.")
    try:
        picture_url = store_profile_picture(file.file)
    except UploadRejected as rejected:
        return reject(str(rejected))

    old_picture = user.picture
    if old_picture and old_picture != picture_url:
        try:
            delete_profile_picture_file(old_picture)
        except OSError as exc:
            logger.warning("Could not delete old profile picture: %s", exc)

    # Update user profile with the picture URL
    user.picture = picture_url
    user.picture_manually_deleted = False  # Reset manual deletion flag
    db.commit()
    
    # Redirect back to profile with success message
    return RedirectResponse(
        "/auth/profile?message=Profile+picture+updated+successfully",
        status_code=HTTP_303_SEE_OTHER
    )

@router.post("/delete-profile-picture", response_class=HTMLResponse)
async def delete_profile_picture(
    request: Request,
    db: Session = Depends(get_db)
):
    """Handle profile picture deletion"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Only proceed if user has a profile picture
    if user.picture:
        # Only files inside our upload folder are ever deleted (never a path
        # derived from an arbitrary URL stored in the profile).
        try:
            delete_profile_picture_file(user.picture)
        except OSError as e:
            logger.warning("Error deleting profile picture file: %s", e)

        # Clear the picture field in the database and set the manually deleted flag
        user.picture = None
        user.picture_manually_deleted = True
        db.commit()
    
    # Redirect back to profile with success message
    return RedirectResponse(
        "/auth/profile?message=Profile+picture+deleted+successfully",
        status_code=HTTP_303_SEE_OTHER
    )

@router.post("/update-username", response_class=HTMLResponse)
async def update_username(
    request: Request,
    username: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle username update"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Check if username is unchanged
    if user.username == username:
        return RedirectResponse(
            "/auth/profile?message=No+changes+made+to+username",
            status_code=HTTP_303_SEE_OTHER
        )
    
    # Validate username
    if len(username) < 3:
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "Username must be at least 3 characters long"}
        )
    
    if len(username) > 30:
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "Username must be less than 30 characters long"}
        )
    
    # Check if username contains only allowed characters (alphanumeric, underscore, hyphen)
    if not re.match(r'^[a-zA-Z0-9_-]+$', username):
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "Username can only contain letters, numbers, underscores and hyphens"}
        )
    
    # Check if username already exists
    existing_user = db.query(User).filter(func.lower(User.username) == username.lower(),
                                          User.id != user.id).first()
    if existing_user:
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "Username already taken"}
        )
    
    # Update user's username
    old_username = user.username
    user.username = username
    
    # Update session with new username
    request.session["username"] = username
    
    try:
        db.commit()
        return RedirectResponse(
            "/auth/profile?message=Username+updated+successfully",
            status_code=HTTP_303_SEE_OTHER
        )
    except Exception as e:
        db.rollback()
        print(f"Error updating username: {str(e)}")
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "An error occurred while updating your username"}
        )

def _profile_message(request: Request, message: str, error: bool = False) -> RedirectResponse:
    text = quote_plus(translate(message, request_language(request)))
    key = "error" if error else "message"
    return RedirectResponse(f"/auth/profile?{key}={text}", status_code=HTTP_303_SEE_OTHER)


def _session_user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or user.is_active is False:
        request.session.clear()
        return None
    return user


@router.post("/update-display-name", response_class=HTMLResponse)
async def update_display_name(
    request: Request,
    display_name: str = Form("", max_length=200),
    db: Session = Depends(get_db),
):
    """Set (or clear) the name shown in public tables instead of the username."""
    from ..player_privacy import validate_display_name

    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    clean, error = validate_display_name(display_name, db=db, user=user)
    if error:
        return templates.TemplateResponse(
            "auth/profile.html", {"request": request, "user": user, "error": error}, status_code=400
        )
    user.chosen_display_name = clean
    db.commit()
    if clean is None:
        return _profile_message(request, "Display name removed. Public tables show your username again.")
    return _profile_message(request, "Display name saved.")


@router.post("/save-profile", response_class=HTMLResponse)
async def save_profile(
    request: Request,
    display_name: str = Form("", max_length=200),
    language: str = Form("", max_length=10),
    pub_id: str = Form("", max_length=12),
    has_home_pub: str = Form("", max_length=1),
    night_mail: str = Form("", max_length=5),
    db: Session = Depends(get_db),
):
    """One form, one button (#328): name, language, home pub and the mail after the quiz night."""
    from .. import tenant
    from ..night_mail import set_opt_in
    from ..player_privacy import validate_display_name

    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    clean, error = validate_display_name(display_name, db=db, user=user)
    if error:
        return _profile_message(request, error, error=True)
    choices = {str(pub.id): pub for pub in home_pub_choices(db, user)}
    if has_home_pub and pub_id and pub_id not in choices:
        return _profile_message(request, "Please choose a pub from the list.", error=True)
    if language and not set_user_language(request, user, language):
        return _profile_message(request, "Please choose a language from the list.", error=True)
    user.chosen_display_name = clean
    if has_home_pub:
        pub = choices.get(pub_id)
        if (pub.id if pub is not None else None) != user.home_pub_id:
            user.home_pub_id = pub.id if pub is not None else None
            if pub is not None:
                request.session[tenant.SESSION_KEY] = pub.slug
                request.session.pop("tenant_off", None)
            else:
                request.session.pop(tenant.SESSION_KEY, None)
                request.session["tenant_off"] = True
    wants_mail = night_mail == "1"
    if wants_mail != bool(user.night_mail_opt_in):  # a consent record only when it changes
        set_opt_in(user, wants_mail, source="profile")
    db.commit()
    return _profile_message(request, "Profile saved.")


@router.post("/update-language", response_class=HTMLResponse)
async def update_language(
    request: Request,
    language: str = Form(..., max_length=10),
    db: Session = Depends(get_db),
):
    """Preferred language for pages and e-mails."""
    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    if not set_user_language(request, user, language):
        return _profile_message(request, "Please choose a language from the list.")
    db.commit()
    return _profile_message(request, "Language saved.")


@router.post("/player-table-visibility", response_class=HTMLResponse)
async def update_player_table_visibility(
    request: Request,
    visible: str = Form(..., max_length=5),
    db: Session = Depends(get_db),
):
    """One-click switch for the privacy setting "points" (player table)."""
    from ..player_privacy import set_points_visibility

    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    show = visible == "1"
    set_points_visibility(user, show)
    db.commit()
    if show:
        return _profile_message(request, "You are listed in the player table again.")
    return _profile_message(request, "You are hidden from the player table.")


@router.post("/night-mail", response_class=HTMLResponse)
async def update_night_mail(
    request: Request,
    enabled: str = Form("", max_length=5),
    source: str = Form("profile", max_length=20),
    db: Session = Depends(get_db),
):
    """Opt in to (or out of) the mail after every quiz night (#229). Off by default."""
    from ..night_mail import set_opt_in

    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    on = enabled == "1"
    set_opt_in(user, on, source=source)
    db.commit()
    if on:
        return _profile_message(request, "Saved: you get a mail the morning after every quiz night you played.")
    return _profile_message(request, "Saved: you no longer get a mail after the quiz night.")


@router.get("/export-data")
async def export_data(request: Request, db: Session = Depends(get_db)):
    """Download everything stored about the logged-in user as JSON."""
    import json

    from fastapi.responses import Response

    from ..player_privacy import export_user_data

    user = _session_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    data = export_user_data(db, user)
    filename = f"leagueledger-data-{user.id}-{datetime.now():%Y%m%d}.json"
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2, default=str),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )

@router.get("/change-password", response_class=HTMLResponse)
async def change_password_page(request: Request, error: Optional[str] = None, message: Optional[str] = None):
    """Change password page"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login?next=/auth/change-password", status_code=HTTP_303_SEE_OTHER)
    
    return templates.TemplateResponse(
        "auth/change_password.html", 
        {"request": request, "error": error, "message": message}
    )

@router.post("/change-password", response_class=HTMLResponse)
async def change_password_post(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle change password form submission"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Validate form data
    if new_password != confirm_password:
        return templates.TemplateResponse(
            "auth/change_password.html",
            {"request": request, "error": "New passwords do not match"}
        )
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Check if this is an OAuth user without a password
    if user.is_oauth_user and not user.hashed_password:
        return templates.TemplateResponse(
            "auth/change_password.html",
            {"request": request, "error": "OAuth users cannot change passwords this way"}
        )
    
    # Verify current password
    if not verify_password(current_password, user.hashed_password):
        return templates.TemplateResponse(
            "auth/change_password.html",
            {"request": request, "error": "Current password is incorrect"}
        )
    
    # Check if new password is the same as current password
    if current_password == new_password:
        return templates.TemplateResponse(
            "auth/change_password.html",
            {"request": request, "error": "New password must be different from your current password"}
        )
    
    # Server-side password strength validation
    password_validation_error = validate_password_strength(new_password)
    if password_validation_error:
        return templates.TemplateResponse(
            "auth/change_password.html",
            {"request": request, "error": password_validation_error}
        )
    
    # Update password
    user.hashed_password = get_password_hash(new_password)
    db.commit()
    
    # Redirect to profile page with success message
    return RedirectResponse(
        "/auth/profile?message=Password+changed+successfully",
        status_code=HTTP_303_SEE_OTHER
    )

@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request, error: Optional[str] = None, message: Optional[str] = None):
    """Forgot password page"""
    return templates.TemplateResponse(
        "auth/forgot_password.html",
        {"request": request, "error": error, "message": message}
    )

@router.post("/forgot-password", response_class=HTMLResponse)
async def forgot_password_post(
    request: Request,
    background_tasks: BackgroundTasks,
    email: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle forgot password form submission"""
    if not mail_limiter.allow(f"ip:{_client_ip(request)}"):
        return templates.TemplateResponse(
            "auth/forgot_password.html",
            {"request": request, "error": "Too many requests. Please wait a few minutes and try again."},
            status_code=429,
        )

    try:
        # Find user by email
        user = db.query(User).filter(func.lower(User.email) == (email or "").strip().lower()).first()
        
        # Always show success message even if email doesn't exist (security best practice)
        if not user:
            return templates.TemplateResponse(
                "auth/forgot_password.html",
                {
                    "request": request,
                    "message": "If your email is in our system, you will receive a password reset link shortly."
                }
            )
        
        # Generate reset token
        reset_token = secrets.token_urlsafe(32)
        user.reset_token = reset_token
        user.reset_token_expires_at = datetime.utcnow() + timedelta(hours=24)
        db.commit()
        
        try:
            # Send reset email
            await send_password_reset_email(
                email_to=user.email,
                username=user.username,
                reset_token=reset_token,
                background_tasks=background_tasks,
                lang=mail_language(user, request),
            )
        except Exception as e:
            print(f"Failed to send password reset email: {str(e)}")
            # We don't show this error to the user for security reasons
            # In a production app, you would log this error properly
        
        return templates.TemplateResponse(
            "auth/forgot_password.html",
            {
                "request": request,
                "message": "If your email is in our system, you will receive a password reset link shortly."
            }
        )
    except Exception as e:
        print(f"Password reset error: {str(e)}")
        return templates.TemplateResponse(
            "auth/forgot_password.html",
            {
                "request": request,
                "error": "An error occurred. Please try again later."
            }
        )

@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(
    request: Request,
    token: str,
    error: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """Reset password page"""
    # Validate token
    user = db.query(User).filter(User.reset_token == token).first()
    
    # Check if token exists and hasn't expired
    if not user or not user.reset_token_expires_at or user.reset_token_expires_at < datetime.utcnow():
        return templates.TemplateResponse(
            "auth/reset_password_error.html",
            {"request": request, "error": "Invalid or expired reset token."}
        )
    
    return templates.TemplateResponse(
        "auth/reset_password.html",
        {"request": request, "token": token, "error": error}
    )

@router.post("/reset-password", response_class=HTMLResponse)
async def reset_password_post(
    request: Request,
    token: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle reset password form submission"""
    # Validate token
    user = db.query(User).filter(User.reset_token == token).first()
    
    # Check if token exists and hasn't expired
    if not user or not user.reset_token_expires_at or user.reset_token_expires_at < datetime.utcnow():
        return templates.TemplateResponse(
            "auth/reset_password_error.html",
            {"request": request, "error": "Invalid or expired reset token."}
        )
    
    # Validate passwords
    if new_password != confirm_password:
        return templates.TemplateResponse(
            "auth/reset_password.html",
            {"request": request, "token": token, "error": "Passwords do not match."}
        )
    
    # Server-side password strength validation
    password_validation_error = validate_password_strength(new_password)
    if password_validation_error:
        return templates.TemplateResponse(
            "auth/reset_password.html",
            {"request": request, "token": token, "error": password_validation_error}
        )
    
    # Update password and clear reset token
    user.hashed_password = get_password_hash(new_password)
    user.reset_token = None
    user.reset_token_expires_at = None  # Clear the token after use
    db.commit()
    
    # Redirect to login page with success message
    return RedirectResponse(
        "/auth/login?message=Your+password+has+been+reset.+Please+log+in+with+your+new+password.",
        status_code=HTTP_303_SEE_OTHER
    )

@router.post("/delete-account", response_class=HTMLResponse)
async def delete_account(
    request: Request,
    db: Session = Depends(get_db)
):
    """Handle account deletion"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Don't allow admins to delete their accounts through this flow
    # to prevent accidentally removing the only admin account
    if user.is_admin:
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "Admin accounts cannot be deleted through this page. Please contact the system administrator."}
        )

    try:
        # Handle team memberships (anonymize rather than delete)
        from ..models import TeamMembership, TeamJoinRequest, UserPoints, EventAttendee
        
        # Get all team memberships
        memberships = db.query(TeamMembership).filter(TeamMembership.user_id == user_id).all()
        
        # Clean up any pending join requests
        db.query(TeamJoinRequest).filter(TeamJoinRequest.user_id == user_id).delete()
        
        # Instead of deleting data completely, we'll anonymize it to keep integrity
        # Update the username and email to indicate this is a deleted account
        anonymous_username = f"deleted_user_{user_id}"
        anonymous_email = f"deleted_{user_id}@deleted.user"

        # Player-table rows keep the night's attendance but drop the name
        # (also typed duplicates on the nights the user was checked into).
        # Runs before the names are overwritten: it needs them to match.
        from ..player_privacy import anonymise_player_rows
        anonymise_player_rows(db, user, anonymous_username)

        # Admin audit log: entries by or about this account lose the name (#64)
        from .. import admin_audit
        admin_audit.forget_user(db, user_id, anonymous_username, old_username=user.username)

        # Wallet passes (#180): voided on the phones, deleted a few days later
        from ..wallet import revoke_user
        revoke_user(db, user_id)

        user.chosen_display_name = None
        from ..night_mail import delete_user_deliveries, set_opt_in
        set_opt_in(user, False)
        delete_user_deliveries(db, user_id)
        from ..push import delete_user_push
        delete_user_push(db, user_id)
        user.username = anonymous_username
        user.email = anonymous_email

        # A deleted account keeps no quizmaster or publican role
        from ..models import LeagueQuizmaster, VenuePublican
        db.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id == user_id).delete(synchronize_session=False)
        db.query(VenuePublican).filter(VenuePublican.user_id == user_id).delete(synchronize_session=False)
        from ..models import PubPublican
        db.query(PubPublican).filter(PubPublican.user_id == user_id).delete(synchronize_session=False)
        # API keys act with the account's rights: a deleted account keeps none (#177)
        from ..models import ApiKey
        db.query(ApiKey).filter(ApiKey.user_id == user_id).delete(synchronize_session=False)
        db.query(PubPublican).filter(PubPublican.created_by == user_id).update(
            {"created_by": None}, synchronize_session=False
        )
        db.query(LeagueQuizmaster).filter(LeagueQuizmaster.created_by == user_id).update(
            {"created_by": None}, synchronize_session=False
        )
        # Connected MCP apps (#178) lose access with the account
        from ..mcp_server.oauth import forget_user as forget_mcp_user
        forget_mcp_user(db, user_id)
        user.is_active = False
        user.hashed_password = None
        user.picture = None
        user.first_name = None
        user.last_name = None
        user.oauth_id = None
        user.oauth_provider = None
        user.additional_oauth_providers = None
        
        # Mark account as deactivated
        db.commit()
        
        # Clear session
        request.session.clear()
        
        # Show success page
        return templates.TemplateResponse(
            "auth/account_deleted.html",
            {"request": request}
        )
    except Exception as e:
        db.rollback()
        print(f"Error deleting account: {str(e)}")
        return templates.TemplateResponse(
            "auth/profile.html",
            {"request": request, "user": user, "error": "An error occurred while deleting your account. Please try again later."}
        )

@router.get("/privacy-settings", response_class=HTMLResponse)
async def privacy_settings_page(request: Request, db: Session = Depends(get_db)):
    """Display privacy settings page"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get current privacy settings
    privacy_settings = user.get_privacy_settings()
    
    return templates.TemplateResponse(
        "auth/privacy_settings.html", 
        {
            "request": request, 
            "user": user,
            "privacy_settings": privacy_settings,
            "privacy_options": [
                {"value": "public", "label": "Everyone", "description": "Visible to all users"},
                {"value": "friends", "label": "Team Members", "description": "Only visible to members of your teams"},
                {"value": "private", "label": "Private", "description": "Only visible to you and admins"}
            ]
        }
    )

@router.post("/privacy-settings", response_class=HTMLResponse)
async def update_privacy_settings(
    request: Request,
    email_visibility: str = Form(...),
    full_name_visibility: str = Form(...),
    teams_visibility: str = Form(...),
    points_visibility: str = Form(...),
    achievements_visibility: str = Form(...),
    events_visibility: str = Form(...),
    db: Session = Depends(get_db)
):
    """Handle privacy settings update"""
    # Check if user is logged in
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Get user from database
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=HTTP_303_SEE_OTHER)
    
    # Validate inputs
    valid_options = ["public", "friends", "private"]
    privacy_settings = {
        "email": email_visibility if email_visibility in valid_options else "private",
        "full_name": full_name_visibility if full_name_visibility in valid_options else "friends",
        "teams": teams_visibility if teams_visibility in valid_options else "public",
        "points": points_visibility if points_visibility in valid_options else "public",
        "achievements": achievements_visibility if achievements_visibility in valid_options else "public",
        "events": events_visibility if events_visibility in valid_options else "friends"
    }
    
    # Update user privacy settings
    user.privacy_settings = privacy_settings
    db.commit()
    
    # Redirect back to privacy settings with success message
    return RedirectResponse(
        "/auth/privacy-settings?message=Privacy+settings+updated+successfully",
        status_code=HTTP_303_SEE_OTHER
    )

@router.get("/user/{user_id}", response_class=HTMLResponse)
async def view_user_profile(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db)
):
    """View another user's profile with privacy settings applied"""
    # Check if the requested user exists
    profile_user = db.query(User).filter(User.id == user_id).first()
    if not profile_user:
        return templates.TemplateResponse(
            "error.html",
            {"request": request, "error": "User not found"}
        )
    
    # Get current logged-in user (if any)
    current_user_id = request.session.get("user_id")
    current_user = None
    if current_user_id:
        current_user = db.query(User).filter(User.id == current_user_id).first()
    
    # Check if the user is viewing their own profile
    if current_user_id and current_user_id == user_id:
        return RedirectResponse("/auth/profile", status_code=HTTP_303_SEE_OTHER)
    
    # Import privacy utilities
    from ..utils.auth import get_viewable_profile_data, check_privacy_permission
    
    # Get viewable profile data based on privacy settings
    profile_data = get_viewable_profile_data(db, profile_user, current_user_id)
    
    # If the user can view teams, fetch team data
    teams = []
    if profile_data["can_view_teams"]:
        from ..models import TeamMembership, Team
        team_memberships = db.query(TeamMembership, Team).join(
            Team, TeamMembership.team_id == Team.id
        ).filter(
            TeamMembership.user_id == user_id
        ).all()
        
        teams = [
            {
                "id": team.id,
                "name": team.name,
                "is_captain": membership.is_captain
            } for membership, team in team_memberships
        ]
    
    # If the user can view points, fetch points data
    total_points = 0
    if profile_data["can_view_points"]:
        from ..models import UserPoints
        points_records = db.query(UserPoints).filter(UserPoints.user_id == user_id).all()
        total_points = sum(record.points for record in points_records)
    
    return templates.TemplateResponse(
        "auth/view_profile.html", 
        {
            "request": request, 
            "profile": profile_data,
            "profile_user_id": user_id,
            "user": current_user,  # Pass the current user for menu display
            "teams": teams,
            "total_points": total_points,
        }
    )

def validate_password_strength(password: str) -> Optional[str]:
    """
    Validates password strength based on the following criteria:
    - At least 8 characters long
    - Contains at least one lowercase letter
    - Contains at least one uppercase letter
    - Contains at least one digit
    - Contains at least one special character
    
    Returns error message if validation fails, None if password is valid
    """
    if len(password) < 8:
        return "Password must be at least 8 characters long"
    
    if not re.search(r"[a-z]", password):
        return "Password must contain at least one lowercase letter"
    
    if not re.search(r"[A-Z]", password):
        return "Password must contain at least one uppercase letter"
    
    if not re.search(r"\d", password):
        return "Password must contain at least one number"
    
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>]", password):
        return "Password must contain at least one special character"
    
    return None
