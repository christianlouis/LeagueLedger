"""
Email utility module for LeagueLedger using Python's built-in email and smtplib packages
"""
import os
import smtplib
import asyncio
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate
from pathlib import Path
from typing import List, Dict, Any, Optional, Union
from fastapi import BackgroundTasks
from pydantic import EmailStr
from dotenv import load_dotenv
from jinja2 import Environment, FileSystemLoader, select_autoescape
import contextlib
import logging
import re
from ..base_url import public_base_url
from ..i18n import DEFAULT_LANGUAGE, normalize_language, translate
from bs4 import BeautifulSoup

# Setup logging
logger = logging.getLogger(__name__)

# Load environment variables if not already loaded
load_dotenv()

# Get mail settings from environment variables or use default values
MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
MAIL_FROM = os.getenv("MAIL_FROM", "noreply@leagueledger.net")
MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.example.com")
MAIL_PORT = int(os.getenv("MAIL_PORT", "587"))
MAIL_FROM_NAME = os.getenv("MAIL_FROM_NAME", "LeagueLedger")
MAIL_STARTTLS = os.getenv("MAIL_STARTTLS", "True").lower() == "true"
MAIL_SSL_TLS = os.getenv("MAIL_SSL_TLS", "False").lower() == "true"


def _mail_timeout() -> float:
    """Seconds to wait for the mail server (connect and every reply), ``MAIL_TIMEOUT``.

    Without a timeout smtplib waits forever on a server that accepts the
    connection and then goes silent, and the worker thread never comes back (#299).
    """
    try:
        value = float(os.getenv("MAIL_TIMEOUT", "20"))
    except ValueError:
        return 20.0
    return value if value > 0 else 20.0


MAIL_TIMEOUT = _mail_timeout()
APP_BASE_URL = public_base_url()

# Configure Jinja2 for email templates
template_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
# Autoescape: team names, usernames and messages are user input and must not
# be able to inject HTML/links into outgoing mail (Bandit B701).
env = Environment(
    loader=FileSystemLoader(template_dir),
    autoescape=select_autoescape(["html", "htm", "xml"], default_for_string=True),
)

def _translator(lang: str):
    """``_()`` for mail templates; mails go out in the recipient's request language."""
    def gettext(message, **kwargs):
        if not isinstance(message, str):
            return message
        text = translate(message, lang)
        return text % kwargs if kwargs else text

    return gettext


env.globals["_"] = _translator(DEFAULT_LANGUAGE)


def render_mail(template_name: str, lang: str = DEFAULT_LANGUAGE, **context) -> str:
    """Render an e-mail template in ``lang`` (German unless the request said otherwise)."""
    lang = normalize_language(lang)
    return env.get_template(template_name).render(_=_translator(lang), lang=lang, **context)


def safe_header(value: str) -> str:
    """Collapse CR/LF so user-controlled text cannot inject mail headers."""
    return re.sub(r"[\r\n]+", " ", value or "").strip()


def html_to_plain_text(html_content):
    """
    Convert HTML content to plain text for email alternatives.
    This helps improve email deliverability by providing a plain text version.
    """
    if not html_content:
        return ""
    
    # Use BeautifulSoup to parse HTML
    try:
        soup = BeautifulSoup(html_content, 'html.parser')
        
        # Get text from HTML
        text = soup.get_text(separator='\n', strip=True)
        
        # Clean up extra whitespace and handle links
        text = re.sub(r'\n\s+\n', '\n\n', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        
        return text
    except Exception as e:
        logger.error(f"Error converting HTML to plain text: {str(e)}")
        # Fallback: Basic HTML tag removal
        plain = re.sub('<.*?>', '', html_content)
        return plain.replace('&nbsp;', ' ').strip()

def build_message(
    recipients: List[str],
    subject: str,
    html_content: str,
    plain_text_content: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> MIMEMultipart:
    """multipart/alternative with a plain text and an HTML part (HTML last = preferred)."""
    if plain_text_content is None:
        plain_text_content = html_to_plain_text(html_content)
    msg = MIMEMultipart('alternative')
    msg['Subject'] = safe_header(subject)
    msg['From'] = f"{MAIL_FROM_NAME} <{MAIL_FROM}>"
    msg['To'] = ", ".join(recipients)
    msg['Date'] = formatdate(localtime=True)
    for name, value in (headers or {}).items():
        msg[safe_header(name)] = safe_header(value)
    # RFC 2046: the last part is preferred, so plain text first.
    msg.attach(MIMEText(plain_text_content, 'plain', 'utf-8'))
    msg.attach(MIMEText(html_content, 'html', 'utf-8'))
    return msg


def send_email_now(
    email_to: Union[str, List[str]],
    subject: str,
    html_content: str,
    plain_text_content: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> bool:
    """Send right away (blocking), for jobs outside a request such as the night mail."""
    recipients = [email_to] if isinstance(email_to, str) else email_to
    try:
        msg = build_message(recipients, subject, html_content, plain_text_content, headers)
    except Exception as e:
        logger.error(f"Failed to build email: {str(e)}")
        return False
    return _send_smtp_email(msg, recipients)


async def _send_email_async(
    email_to: Union[str, List[str]],
    subject: str,
    html_content: str,
    plain_text_content: Optional[str] = None
) -> bool:
    """
    Asynchronous function to send emails using Python's built-in email and smtplib packages.
    This function handles the actual sending of the email.
    """
    # Convert single email to list if needed
    recipients = [email_to] if isinstance(email_to, str) else email_to
    try:
        msg = build_message(recipients, subject, html_content, plain_text_content)
        # Run SMTP connection in a separate thread to avoid blocking
        result = await asyncio.to_thread(_send_smtp_email, msg, recipients)
        return result
    except Exception as e:
        logger.error(f"Failed to send email: {str(e)}")
        return False

def _send_smtp_email(msg, recipients):
    """
    Helper function to handle SMTP connection and sending.
    This runs in a separate thread to avoid blocking the main event loop.
    """
    server = None
    try:
        # Choose the appropriate SMTP connection method
        if MAIL_SSL_TLS:
            server = smtplib.SMTP_SSL(MAIL_SERVER, MAIL_PORT, timeout=MAIL_TIMEOUT)
        else:
            server = smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=MAIL_TIMEOUT)
            
            # Use STARTTLS if configured
            if MAIL_STARTTLS:
                server.starttls()
        
        # Login if credentials provided
        if MAIL_USERNAME and MAIL_PASSWORD:
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
        
        # Send email
        server.send_message(msg)
        server.quit()
        
        logger.info(f"Email sent successfully to {recipients}")
        return True
    except Exception as e:
        logger.error(f"SMTP error: {str(e)}")
        if server is not None:
            with contextlib.suppress(Exception):
                server.close()
        return False

async def send_email(
    email_to: Union[str, List[str]],
    subject: str,
    html_content: str,
    background_tasks: BackgroundTasks,
    plain_text_content: Optional[str] = None
) -> bool:
    """Generic function to send emails"""
    try:
        # Add email sending to background tasks
        background_tasks.add_task(
            _send_email_async,
            email_to=email_to,
            subject=subject,
            html_content=html_content,
            plain_text_content=plain_text_content
        )
        logger.info(f"Email queued for sending to {email_to}")
        return True
    except Exception as e:
        logger.error(f"Failed to queue email: {str(e)}")
        return False

async def send_password_reset_email(
    email_to: str,
    username: str,
    reset_token: str,
    background_tasks: BackgroundTasks,
    lang: str = DEFAULT_LANGUAGE,
):
    """Send password reset email with a reset link"""
    try:
        # Create reset URL with token
        reset_url = f"{APP_BASE_URL}/auth/reset-password?token={reset_token}"
        
        html_content = render_mail(
            "email/password_reset.html", lang,
            username=username,
            reset_url=reset_url,
            token=reset_token
        )

        subject = translate("Password Reset Request - LeagueLedger", lang)
        await send_email(
            email_to=email_to,
            subject=subject,
            html_content=html_content,
            background_tasks=background_tasks
        )
        logger.info(f"Password reset email sent to {email_to}")
        return True
    except Exception as e:
        logger.error(f"Failed to send password reset email: {str(e)}")
        return False

async def send_team_join_request_notification(
    captain_email: str,
    captain_name: str, 
    requester_name: str,
    team_name: str,
    message: str,
    approval_token: str,
    background_tasks: BackgroundTasks,
    lang: str = DEFAULT_LANGUAGE,
):
    """Send email notification to team captain about join request"""
    try:
        # Create approval/denial URLs
        approve_url = f"{APP_BASE_URL}/teams/approve-request/{approval_token}"
        deny_url = f"{APP_BASE_URL}/teams/deny-request/{approval_token}"
        
        html_content = render_mail(
            "email/team_join_request.html", lang,
            captain_name=captain_name,
            requester_name=requester_name,
            team_name=team_name,
            message=message,
            approve_url=approve_url,
            deny_url=deny_url
        )
        
        # Send email
        subject = translate("Team Join Request - %(requester)s wants to join %(team)s", lang) % {
            "requester": requester_name, "team": team_name,
        }
        await send_email(
            email_to=captain_email,
            subject=subject,
            html_content=html_content,
            background_tasks=background_tasks
        )
        logger.info(f"Team join request notification sent to {captain_email}")
        return True
    except Exception as e:
        logger.error(f"Failed to send team join request notification: {str(e)}")
        return False

async def send_verification_email(
    email_to=None,
    username: str = None,
    verification_token: str = None,
    background_tasks: BackgroundTasks = None,
    email=None,  # Added for backward compatibility
    lang: str = DEFAULT_LANGUAGE,
):
    """Send email verification link to newly registered users"""
    try:
        # Use email parameter if email_to is not provided
        recipient_email = email_to if email_to is not None else email
        
        if not recipient_email:
            logger.error("No email address provided for verification email")
            return False
            
        # Create verification URL with token
        verification_link = f"{APP_BASE_URL}/auth/verify-email?token={verification_token}"
        
        html_content = render_mail(
            "email/email_verification.html", lang,
            username=username,
            verification_link=verification_link
        )
        plain_text = html_to_plain_text(html_content)

        # Send email with both HTML and plain text versions
        subject = translate("Verify Your Email Address - LeagueLedger", lang)
        await send_email(
            email_to=recipient_email,
            subject=subject,
            html_content=html_content,
            plain_text_content=plain_text,
            background_tasks=background_tasks
        )
        logger.info(f"Verification email sent to {recipient_email}")
        return True
    except Exception as e:
        logger.error(f"Failed to send verification email: {str(e)}")
        return False

async def send_join_request_response(
    user_email: str,
    username: str = None,
    team_name: str = None,
    is_approved: bool = None,
    background_tasks: BackgroundTasks = None,
    lang: str = DEFAULT_LANGUAGE,
    user_name: str = None,  # aliases used by app/views/teams/actions.py
    approved: bool = None,
):
    """Send email notification about join request approval/denial"""
    try:
        username = username if username is not None else user_name
        is_approved = bool(is_approved if is_approved is not None else approved)
        html_content = render_mail(
            "email/join_request_response.html", lang,
            username=username,
            team_name=team_name,
            is_approved=is_approved,
            base_url=APP_BASE_URL
        )
        
        # Send email
        if is_approved:
            subject = translate("Team Join Request Approved - %(team)s", lang) % {"team": team_name}
        else:
            subject = translate("Team Join Request Denied - %(team)s", lang) % {"team": team_name}
        await send_email(
            email_to=user_email,
            subject=subject,
            html_content=html_content,
            background_tasks=background_tasks
        )
        logger.info(f"Join request response email sent to {user_email}")
        return True
    except Exception as e:
        logger.error(f"Failed to send join request response email: {str(e)}")
        return False

async def send_welcome_email(
    email_to: str,
    username: str,
    background_tasks: BackgroundTasks,
    lang: str = DEFAULT_LANGUAGE,
):
    """Send welcome email to newly registered users after verification"""
    try:
        html_content = render_mail(
            "email/welcome.html", lang,
            username=username,
            base_url=APP_BASE_URL
        )
        
        # Generate plain text version
        plain_text_content = html_to_plain_text(html_content)
        
        # Send email
        subject = translate("Welcome to LeagueLedger!", lang)
        await send_email(
            email_to=email_to,
            subject=subject,
            html_content=html_content,
            plain_text_content=plain_text_content,
            background_tasks=background_tasks
        )
        logger.info(f"Welcome email sent to {email_to}")
        return True
    except Exception as e:
        logger.error(f"Failed to send welcome email: {str(e)}")
        return False

async def send_invitation_email(
    email_to: str,
    invite_url: str,
    role: str,
    place: str,
    league_wide: bool,
    inviter_name: str,
    expires_at,
    background_tasks: BackgroundTasks,
    lang: str = DEFAULT_LANGUAGE,
):
    """Invitation to a role (quizmaster, publican) with the one-time link (#214).

    ``role`` is the English msgid of the role ("Quizmaster", "Publican").
    """
    try:
        role_text = translate(role, lang)
        html_content = render_mail(
            "email/invitation.html", lang,
            invite_url=invite_url,
            role=role_text,
            place=place,
            league_wide=league_wide,
            inviter_name=inviter_name,
            expires_on=expires_at.strftime("%d.%m.%Y") if expires_at else "",
            base_url=APP_BASE_URL,
        )
        if league_wide:
            subject = translate("You're invited: %(role)s in the league %(place)s", lang)
        else:
            subject = translate("You're invited: %(role)s at %(place)s", lang)
        await send_email(
            email_to=email_to,
            subject=subject % {"role": role_text, "place": place},
            html_content=html_content,
            plain_text_content=html_to_plain_text(html_content),
            background_tasks=background_tasks,
        )
        logger.info("Invitation email queued")
        return True
    except Exception as e:
        logger.error(f"Failed to send invitation email: {str(e)}")
        return False
