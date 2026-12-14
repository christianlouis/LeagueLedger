#!/usr/bin/env python3
from fastapi import FastAPI, Request, Depends, Form
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
import os
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from dotenv import load_dotenv
import logging
import contextlib
import time
import asyncio
import sqlalchemy
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy import text

from .db import engine, get_db
from . import models
from .views import admin_audit as admin_audit_view
from .views import admin_leagues
from .views import admin_pubs
from .views import invitations
from .views import pub_pages
from .views import bookings
from .views import pub_webhooks
from .views import night_mail as night_mail_views
from .views import entitlements
from .views import pub_setup
from .views import night_signups as night_signups_views
from .views import wallet as wallet_views
from .views import api_v1
from .views import api_keys as api_keys_view
from starlette.concurrency import run_in_threadpool
from .custom_domains import CustomDomainMiddleware
from . import tenant
from .templates_config import templates
from .views import qr, redeem, teams, admin, leaderboard, leagues, dashboard, static, pages, auth, convenience, setup, quiz_results, quizmaster, public, checkin, schedule, calendar, health, pwa
from .views import push as push_views
from .views import mobile as mobile_views
from .db_init import init_db
from .auth.middleware import SessionAuthBackend, on_auth_error
from .csrf import OriginCheckMiddleware
from .security_headers import SecurityHeadersMiddleware
from .language import apply_language_switch
from .security_config import get_allowed_origins, get_secret_key, session_cookie_secure
from .monitoring import init_sentry
from .mcp_server import mcp_enabled
from .views import mcp_consent

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

# Optional error monitoring; no-op unless SENTRY_DSN is set (app/monitoring.py)
init_sentry()

# Create the FastAPI application
# No Swagger UI / ReDoc pages: both load their scripts from a CDN, which the
# Content-Security-Policy (app/security_headers.py) blocks, so /docs and /redoc
# were blank pages (#299). The schema itself stays at /openapi.json.
app = FastAPI(title="LeagueLedger", docs_url=None, redoc_url=None)

# Security configuration (fails closed in production, see app/security_config.py)
SECRET_KEY = get_secret_key()
ALLOWED_ORIGINS = get_allowed_origins()

async def add_template_globals(request: Request, call_next):
    """Expose the logged-in user to templates as ``request.state.user``.

    Registered *inside* Session and Authentication middleware (see below), so
    the session is available and ``AuthenticationMiddleware`` has already
    loaded the user - no second DB query per request.
    """
    # ``?lang=en`` / ``?lang=de`` switches the UI language: it sticks for the
    # session and, for a logged-in user, becomes their stored preference.
    apply_language_switch(request)
    user = request.scope.get("user")
    request.state.user = user if getattr(user, "is_authenticated", False) else None
    # White label: the pub this request belongs to (app/tenant.py).
    if tenant.directory.stale():
        await run_in_threadpool(tenant.resolve, request)
        tenant.activate(request)  # the context variable was set in the worker thread
    else:
        tenant.resolve(request)
    return await call_next(request)


# Important: Order of middleware matters! (last added = first executed)
# Request flow: security headers -> CORS -> CSRF origin check -> Session -> Authentication -> template globals -> app
app.add_middleware(BaseHTTPMiddleware, dispatch=add_template_globals)

app.add_middleware(
    AuthenticationMiddleware,
    backend=SessionAuthBackend(),
    on_error=on_auth_error
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    same_site="lax",
    https_only=session_cookie_secure(),
)

# Reject cookie-authenticated state-changing requests from foreign origins.
app.add_middleware(
    OriginCheckMiddleware,
    trusted_origins=ALLOWED_ORIGINS,
    # /mail/unsubscribe (#229): authorised by the signed token alone and touches no
    # session state; its confirm page sends Referrer-Policy: no-referrer, so the
    # browser posts Origin: null, which the check would reject for signed-in users.
    exempt_paths=("/auth/oauth-callback/apple", "/mail/unsubscribe"),
)

# CORS: only explicitly configured origins, never "*" together with credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# MCP server (#178, MCP_ENABLED): /mcp, /oauth/* and the OAuth metadata go to the
# MCP app before session, CSRF and CORS handling - they use bearer tokens and
# client credentials, never the session cookie, and bring their own CORS.
if mcp_enabled():
    from .db import SessionLocal
    from .mcp_server.app import McpApp, McpDispatchMiddleware
    from .security_config import get_base_url

    app.state.mcp = McpApp(SessionLocal, SECRET_KEY, get_base_url(), trusted_origins=ALLOWED_ORIGINS)
    app.add_middleware(McpDispatchMiddleware, mcp_app=app.state.mcp)
else:
    app.state.mcp = None

# Outermost: per-request CSP nonce + security headers on every response
# (strict Content-Security-Policy; only /embed/ may be framed, see app/security_headers.py).
app.add_middleware(SecurityHeadersMiddleware)

# Outermost of all: a pub's own domain (CUSTOM_DOMAINS_ENABLED) shows its
# showcase; non-public paths there redirect to the main address.
app.add_middleware(CustomDomainMiddleware)

# Function to check database connection
async def check_db_connection(max_retries=10, initial_retry_delay=1):
    """
    Check database connection with retries and exponential backoff
    
    Args:
        max_retries: Maximum number of retry attempts
        initial_retry_delay: Initial delay before first retry in seconds
        
    Returns:
        bool: True if connection succeeded, False otherwise
    """
    retry_delay = initial_retry_delay
    
    for attempt in range(1, max_retries + 1):
        try:
            # Try a simple query to test the connection
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                logger.info(f"Database connection successful on attempt {attempt}")
                return True
        except (OperationalError, ProgrammingError) as e:
            if "Connection refused" in str(e) or "Can't connect" in str(e):
                logger.warning(f"Database connection attempt {attempt}/{max_retries} failed: {str(e)}")
                
                if attempt < max_retries:
                    logger.info(f"Retrying in {retry_delay} seconds...")
                    await asyncio.sleep(retry_delay)
                    # Exponential backoff with a maximum delay of 10 seconds
                    retry_delay = min(retry_delay * 2, 10)
                else:
                    logger.error(f"Failed to connect to database after {max_retries} attempts")
                    return False
            else:
                # For other database errors, log and continue
                logger.error(f"Database error: {str(e)}")
                return False
        except Exception as e:
            logger.error(f"Unexpected error connecting to database: {str(e)}")
            return False
            
    return False

# Initialize database with schema and tables
async def initialize_database():
    """
    Initialize the database schema and seed data
    """
    try:
        # Import models to ensure they're registered with Base before initialization
        from . import models
        
        # Initialize database (applies migrations and seeds data)
        await init_db()  # Added await keyword here
        logger.info("Database initialized and migrated successfully")
        return True
    except Exception as e:
        logger.error(f"Database initialization error: {str(e)}")
        return False

async def _booking_housekeeping_loop():
    """Every 5 minutes: confirm Stripe payments (no webhook needed), free run-out
    holds, purge old booking contacts."""
    from .bookings import run_housekeeping
    from .views.bookings import mail_paid_bookings
    while True:
        try:
            await mail_paid_bookings(await asyncio.to_thread(run_housekeeping))
        except Exception:
            logger.exception("Booking housekeeping round failed")
        await asyncio.sleep(300)


async def _outbound_webhook_loop():
    """Every 30 seconds: send due pub webhooks (#231). Safe with several replicas."""
    from . import outbound_webhooks
    while True:
        try:
            stats = await asyncio.to_thread(outbound_webhooks.run_once)
            if stats.get("sent") or stats.get("failed"):
                logger.info("Pub webhooks: %s", stats)
        except Exception:
            logger.exception("Pub webhook round failed")
        await asyncio.sleep(outbound_webhooks.POLL_SECONDS)


async def _wallet_refresh_loop():
    """Every 10 minutes: refresh Apple/Google Wallet passes whose content changed (#180).
    Does nothing while neither wallet is configured."""
    from .wallet import run_refresh
    while True:
        try:
            await asyncio.to_thread(run_refresh)
        except Exception:
            logger.exception("Wallet refresh round failed")
        await asyncio.sleep(600)


# Initialize database on startup
@app.on_event("startup")
async def startup_db_client():
    from .db import SQLALCHEMY_DATABASE_URL, describe
    logger.info("Starting database initialization (%s)", describe(SQLALCHEMY_DATABASE_URL))
    
    # First, ensure database server is available with polling
    max_retries = 15  # Try up to 15 times (with exponential backoff, this could be ~2 minutes)
    connected = await check_db_connection(max_retries=max_retries)
    
    if connected:
        # Once connected, initialize the database
        success = await initialize_database()
        # Demo pubs for the white label (sales showcase), only with DEMO_PUBS_ENABLED.
        from .tools import seed_demo_pubs
        if success and seed_demo_pubs.enabled():
            try:
                await run_in_threadpool(seed_demo_pubs.seed_at_startup)
            except Exception:  # e.g. the second pod raced the first: the demo pubs exist anyway
                logger.warning("Seeding the demo pubs failed", exc_info=True)
        # Ready once startup is through, even after logged init warnings:
        # /healthz then still checks the database on every probe.
        health.mark_ready()
        # Release expired payment holds and delete booking contacts 28 days after the night.
        app.state.booking_housekeeping = asyncio.create_task(_booking_housekeeping_loop())
        # Outbound webhooks of the pubs (published/corrected nights).
        app.state.outbound_webhooks = asyncio.create_task(_outbound_webhook_loop())
        # Wallet passes follow the league table (push to iPhones, PATCH to Google).
        app.state.wallet_refresh = asyncio.create_task(_wallet_refresh_loop())
        if success:
            logger.info("Database setup completed successfully")
        else:
            logger.warning("Database initialization completed with errors")
    else:
        logger.error("Failed to connect to database, application may not function correctly")
    if app.state.mcp is not None:
        await app.state.mcp.start()


@app.on_event("shutdown")
async def stop_mcp():
    if app.state.mcp is not None:
        await app.state.mcp.stop()

# Mount static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Configure static files
static.configure_static_files(app)

# Templates: the shared instance from templates_config (has ``_()`` and the
# legacy TemplateResponse(name, context) signature). A plain Jinja2Templates
# here made every 404 crash into a 500.

# Handle exceptions
@app.exception_handler(404)
async def not_found_exception_handler(request: Request, exc):
    """Handle 404 errors with a custom template."""
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "error": "Page not found"},
        status_code=404
    )


# Pages opened in the browser or the installed app get an HTML error page with
# the navigation, not raw JSON: in the app there is no back arrow, so a bare
# {"detail": ...} was a dead end (e.g. /admin for a non-admin). API clients
# (no text/html in Accept, or an API path) keep the JSON answer.
_JSON_ERROR_PREFIXES = ("/api/", "/mcp", "/oauth", "/push/", "/wallet/", "/.well-known/")
_ERROR_TITLES = {
    400: "Bad request",
    401: "Please sign in",
    403: "Access denied",
    405: "This page cannot be opened like this",
    409: "Conflict",
    410: "This link has expired",
    413: "The file is too large",
    429: "Too many attempts. Please wait a moment.",
}


def _wants_html(request: Request) -> bool:
    if request.method not in ("GET", "HEAD", "POST"):
        return False
    path = request.url.path
    if path.startswith(_JSON_ERROR_PREFIXES) or path.endswith(".json"):
        return False
    return "text/html" in request.headers.get("accept", "")


@app.exception_handler(StarletteHTTPException)
async def html_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code < 400 or exc.status_code == 404 or not _wants_html(request):
        return await http_exception_handler(request, exc)
    detail = exc.detail if isinstance(exc.detail, str) else None
    title = _ERROR_TITLES.get(exc.status_code, "An error occurred")
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "error": title, "details": detail if detail and detail != title else None},
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )

# Routers
app.include_router(health.router, tags=["Health"])  # /livez, /healthz for Kubernetes probes (#217)
app.include_router(setup.router, tags=["Setup"])  # Setup router for initial admin setup
app.include_router(pages.router, tags=["Pages"])  # Pages router for index and static pages
app.include_router(auth.router, prefix="/auth", tags=["auth"])  # Include the auth router
app.include_router(qr.router, prefix="/qr", tags=["QR"])  # admin-only
app.include_router(qr.public_router, prefix="/qr", tags=["QR"])
app.include_router(redeem.router, prefix="/redeem", tags=["Redeem"])
app.include_router(night_signups_views.router, prefix="/teams", tags=["teams"])  # night sign-ups, team news
app.include_router(teams.router, prefix="/teams", tags=["teams"])
app.include_router(admin_leagues.router, prefix="/admin/leagues", tags=["Admin"])  # before admin.router: its /{model_name} would shadow /admin/leagues
app.include_router(admin_pubs.router, prefix="/admin/pubs", tags=["Admin"])  # multi-pub (before admin.router)
app.include_router(admin_pubs.groups_router, prefix="/admin/pub-groups", tags=["Admin"])  # PUB_GROUPS_ENABLED
app.include_router(admin_audit_view.router, prefix="/admin/audit", tags=["Admin"])  # audit log (#64), before admin.router
app.include_router(admin.router, prefix="/admin", tags=["Admin"])
app.include_router(admin_pubs.public_router, prefix="/leaderboard", tags=["leaderboard"])  # group tables
app.include_router(leaderboard.router, prefix="/leaderboard", tags=["leaderboard"])
app.include_router(leagues.router, prefix="/leagues", tags=["leagues"])  # public league page (#212)
app.include_router(pub_pages.router, prefix="/pubs", tags=["pubs"])  # pub showcase (public)
app.include_router(pub_pages.manage_router, prefix="/quizmaster/pubs", tags=["Quizmaster"])  # showcase + social kit
app.include_router(pub_pages.embed_router, tags=["Embed"])  # showcase as iframe for the pub's own website
app.include_router(bookings.router, prefix="/pubs", tags=["pubs"])  # table booking (public)
app.include_router(bookings.guest_router, prefix="/bookings", tags=["pubs"])  # guest's own booking
app.include_router(bookings.webhook_router, prefix="/api/stripe", tags=["Payments"])  # Stripe webhook (signed)
app.include_router(bookings.manage_router, prefix="/quizmaster/pubs", tags=["Quizmaster"])  # seat plan, bookings, payout
app.include_router(pub_webhooks.manage_router, prefix="/quizmaster/pubs", tags=["Quizmaster"])  # outbound webhooks (#231)
app.include_router(dashboard.router, prefix="/dashboard", tags=["Dashboard"])
app.include_router(public.api_router, prefix="/api/public", tags=["Public API"])  # read-only league tables (JSON)
app.include_router(public.embed_router, tags=["Embed"])  # iframe widget for pub websites
api_v1.install(app)  # stable public API v1 with API keys and rate limits (#177)
app.include_router(api_keys_view.router, prefix="/quizmaster/api-keys", tags=["Quizmaster"])  # key management (#177)
app.include_router(checkin.router, prefix="/checkin", tags=["Check-in"])  # player check-in per quiz night
app.include_router(quiz_results.router, prefix="/api", tags=["Quiz results"])  # Signed result webhook (#187)
app.include_router(entitlements.router, prefix="/api", tags=["Entitlements"])  # Pub-Abo from KaufDeinQuiz (#221)
app.include_router(schedule.router, prefix="/quizmaster/schedule", tags=["Quizmaster"])  # Season plan (#213)
app.include_router(pub_setup.router, prefix="/quizmaster/setup", tags=["Quizmaster"])  # setup wizard (#220)
app.include_router(quizmaster.router, prefix="/quizmaster", tags=["Quizmaster"])  # Manual result entry (#187)
app.include_router(calendar.router, prefix="/leagues", tags=["Calendar"])  # ICS feed per league (#213)
app.include_router(invitations.router, prefix="/invitations", tags=["Invitations"])  # send/resend/revoke (#214)
app.include_router(invitations.accept_router, prefix="/invite", tags=["Invitations"])  # link from the mail
app.include_router(night_mail_views.router, prefix="/mail", tags=["Night mail"])  # unsubscribe link (#229)
app.include_router(pwa.router, tags=["PWA"])  # manifest, /sw.js, offline pages (#181)
app.include_router(push_views.router, prefix="/push", tags=["PWA"])  # Web Push opt-in (#279)
app.include_router(mobile_views.router, prefix="/mobile", tags=["Mobile app"])  # native app: login hand-over, push
app.include_router(mobile_views.well_known_router, tags=["Mobile app"])  # universal links / app links
app.include_router(wallet_views.router, prefix="/wallet", tags=["Wallet"])  # add/remove team passes (#180)
app.include_router(wallet_views.apple_router, prefix="/wallet/apple", tags=["Wallet"])  # PassKit web service
if mcp_enabled():
    app.include_router(mcp_consent.router, prefix="/mcp", tags=["MCP"])  # consent + connected apps (#178)
app.include_router(static.router, tags=["Static"])  # Include the static router
app.include_router(convenience.router, tags=["Convenience"])  # Include convenience routes
