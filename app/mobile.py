"""Native iOS/Android app (``mobile/``): push tokens, login hand-over, app links.

The app is a thin Expo shell around this web app (one UI, built once). What the
web view cannot do on its own lives here:

* **Push** - the app registers its Expo push token (``POST /mobile/push``,
  called by ``static/js/pwa.js`` inside the web view with the session cookie).
  :func:`send` delivers through Expo's push service, which forwards to
  APNs/FCM; ``app/push.py`` calls it next to Web Push, so every message
  (results are out, join requests, team news) reaches the app too.
  Switched on by default; ``MOBILE_PUSH_ENABLED=0`` turns it off.
  ``EXPO_ACCESS_TOKEN`` is only needed once "enhanced push security" is on
  in the Expo project.
* **Login hand-over** - Google and Apple refuse sign-ins inside embedded web
  views. The app signs in in the system browser (``/mobile/login/...``), gets a
  one-time code back through its URL scheme and trades it, together with a PKCE
  verifier only the app knows, for a session in its web view.
* **App links** - ``/.well-known/apple-app-site-association`` and
  ``/.well-known/assetlinks.json`` so links to app.leagueledger.net open in the
  app once it is installed. Configured with ``MOBILE_IOS_APP_IDS`` (e.g.
  ``975U2ZESBM.net.leagueledger.app``) and ``MOBILE_ANDROID_PACKAGE`` +
  ``MOBILE_ANDROID_SHA256`` (signing certificate fingerprints, comma separated).

Privacy: per device only the Expo token, the platform and the app version are
stored. The push text goes through Expo (USA) like Web Push goes through
Apple/Google/Mozilla; it holds team names and places, no contact data.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import MobileDevice, MobileLoginCode, User

logger = logging.getLogger(__name__)

APP_SCHEME = "leagueledger"
APP_CALLBACK = f"{APP_SCHEME}://auth"
# Sent by the app on the web view request that trades the code. A cross-site page
# cannot add headers to a top-level navigation, so a planted code cannot log a
# victim's browser into someone else's account (login CSRF).
APP_HEADER = "x-leagueledger-app"

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
EXPO_BATCH = 100
MAX_DEVICES_PER_USER = 10
CODE_TTL = timedelta(minutes=2)
TOKEN_RE = re.compile(r"^(ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_-]{10,120}\]$")
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # base64url(sha256) without padding
VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")  # RFC 7636
PLATFORMS = {"ios", "android"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Push devices
# --------------------------------------------------------------------------- #

def push_enabled() -> bool:
    return (os.getenv("MOBILE_PUSH_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"))


class InvalidDevice(ValueError):
    pass


def save_device(db: Session, user: User, data) -> MobileDevice:
    if not isinstance(data, dict):
        raise InvalidDevice("not an object")
    token = data.get("token")
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        raise InvalidDevice("bad token")
    platform = data.get("platform") if data.get("platform") in PLATFORMS else None
    version = data.get("appVersion")
    version = version[:20] if isinstance(version, str) and re.match(r"^[0-9A-Za-z.+-]{1,20}$", version) else None

    row = db.query(MobileDevice).filter(MobileDevice.token == token).first()
    if row is None:
        count = db.query(MobileDevice).filter(MobileDevice.user_id == user.id).count()
        if count >= MAX_DEVICES_PER_USER:
            oldest = (db.query(MobileDevice).filter(MobileDevice.user_id == user.id)
                      .order_by(MobileDevice.created_at, MobileDevice.id).first())
            db.delete(oldest)
        row = MobileDevice(token=token)
        db.add(row)
    # The same phone after a logout/login belongs to whoever is signed in now.
    row.user_id = user.id
    row.platform = platform
    row.app_version = version
    row.failures = 0
    try:
        db.commit()
    except IntegrityError:  # the same phone registered twice at once
        db.rollback()
        row = db.query(MobileDevice).filter(MobileDevice.token == token).one()
    return row


def remove_devices(db: Session, user: User, token: Optional[str] = None) -> int:
    query = db.query(MobileDevice).filter(MobileDevice.user_id == user.id)
    if token:
        query = query.filter(MobileDevice.token == token)
    removed = query.delete(synchronize_session=False)
    db.commit()
    return removed


def has_device(db: Session, user_id: int, token: Optional[str] = None) -> bool:
    query = db.query(MobileDevice.id).filter(MobileDevice.user_id == user_id)
    if token:
        query = query.filter(MobileDevice.token == token)
    return query.first() is not None


def _expo_post(messages: List[dict]) -> Optional[List[dict]]:
    """POST one batch to Expo. Returns the per-message tickets, None on failure."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = (os.getenv("EXPO_ACCESS_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(EXPO_PUSH_URL, data=json.dumps(messages).encode("utf-8"),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed https URL
            body = json.loads(response.read().decode("utf-8") or "{}")
    except Exception:  # network trouble must never break the caller
        logger.exception("Expo push failed")
        return None
    data = body.get("data")
    return data if isinstance(data, list) and len(data) == len(messages) else None


SEND = _expo_post  # tests replace this


def send(db: Session, user_id: int, title: str, body: str, url: str, tag: str) -> int:
    """Push to every app install of ``user_id``. Returns how many Expo accepted."""
    if not push_enabled():
        return 0
    devices = db.query(MobileDevice).filter(MobileDevice.user_id == user_id).all()
    if not devices:
        return 0
    delivered = 0
    for start in range(0, len(devices), EXPO_BATCH):
        batch = devices[start:start + EXPO_BATCH]
        messages = [{
            "to": device.token, "title": title[:120], "body": body[:240], "sound": "default",
            "data": {"url": url, "tag": tag[:64]}, "ttl": 12 * 3600,
            "channelId": "default",  # created by the app (mobile/src/push.ts)
        } for device in batch]
        tickets = SEND(messages)
        for index, device in enumerate(batch):
            ticket = tickets[index] if tickets else None
            if isinstance(ticket, dict) and ticket.get("status") == "ok":
                delivered += 1
                device.last_success_at = _utcnow()
                device.failures = 0
            elif isinstance(ticket, dict) and (ticket.get("details") or {}).get("error") == "DeviceNotRegistered":
                db.delete(device)  # app deleted or push switched off on the phone
            else:
                device.failures = (device.failures or 0) + 1
                if device.failures >= 5:
                    db.delete(device)
    db.commit()
    return delivered


def delete_user(db: Session, user_id: int) -> None:
    """Account deletion: no device and no pending login code stays behind."""
    db.query(MobileDevice).filter(MobileDevice.user_id == user_id).delete(synchronize_session=False)
    db.query(MobileLoginCode).filter(MobileLoginCode.user_id == user_id).delete(synchronize_session=False)


# --------------------------------------------------------------------------- #
# Login hand-over (system browser -> app web view)
# --------------------------------------------------------------------------- #

def valid_challenge(value: Optional[str]) -> bool:
    return isinstance(value, str) and bool(CHALLENGE_RE.match(value))


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def issue_code(db: Session, user: User, challenge: str) -> str:
    """A fresh one-time code for ``user``; expired codes are swept on the way."""
    now = _utcnow()
    db.query(MobileLoginCode).filter(MobileLoginCode.expires_at < now - timedelta(hours=1)) \
        .delete(synchronize_session=False)
    code = secrets.token_urlsafe(32)
    db.add(MobileLoginCode(code_hash=_sha256(code), challenge=challenge, user_id=user.id,
                           expires_at=now + CODE_TTL))
    db.commit()
    return code


def redeem_code(db: Session, code: Optional[str], verifier: Optional[str]) -> Optional[User]:
    """The user behind a valid, unused, unexpired code whose challenge matches ``verifier``.

    The code is spent with a compare-and-set UPDATE, so two replicas (or a
    replayed request) can never both log in with it.
    """
    if not isinstance(code, str) or not 20 <= len(code) <= 100:
        return None
    if not isinstance(verifier, str) or not VERIFIER_RE.match(verifier):
        return None
    now = _utcnow()
    row = db.query(MobileLoginCode).filter(MobileLoginCode.code_hash == _sha256(code)).first()
    if row is None or row.used_at is not None or row.expires_at < now:
        return None
    if not secrets.compare_digest(row.challenge, challenge_for(verifier)):
        return None
    spent = (db.query(MobileLoginCode)
             .filter(MobileLoginCode.id == row.id, MobileLoginCode.used_at.is_(None))
             .update({MobileLoginCode.used_at: now}, synchronize_session=False))
    db.commit()
    if spent != 1:
        return None
    user = db.get(User, row.user_id)
    return user if user is not None and user.is_active is not False else None


# --------------------------------------------------------------------------- #
# App links
# --------------------------------------------------------------------------- #

def _csv(name: str) -> List[str]:
    return [part.strip() for part in (os.getenv(name) or "").split(",") if part.strip()]


# Paths the app opens itself. Everything else (admin, API, OAuth callbacks,
# downloads) stays in the browser.
APP_LINK_PATHS = ["/", "/dashboard*", "/teams/*", "/leaderboard*", "/leagues/*", "/pubs/*",
                  "/qr/*", "/redeem/*", "/checkin/*", "/quizmaster*", "/invite/*"]


def apple_app_site_association() -> Optional[Dict]:
    app_ids = _csv("MOBILE_IOS_APP_IDS")
    if not app_ids:
        return None
    components = [{"/": path} for path in APP_LINK_PATHS]
    return {
        "applinks": {"details": [{"appIDs": app_ids, "components": components}]},
        "webcredentials": {"apps": app_ids},
    }


def asset_links() -> Optional[List[Dict]]:
    package = (os.getenv("MOBILE_ANDROID_PACKAGE") or "").strip()
    fingerprints = _csv("MOBILE_ANDROID_SHA256")
    if not package or not fingerprints:
        return None
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": package,
                   "sha256_cert_fingerprints": fingerprints},
    }]
