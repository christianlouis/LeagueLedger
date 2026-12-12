"""Google Wallet: "Save to Google Wallet" links and object updates (#180).

The link is ``https://pay.google.com/gp/v/save/<jwt>``: an RS256 JWT signed
with the service account key, carrying the (shared) ``GenericClass`` and the
pass's ``GenericObject``. Google creates both on the first save; nothing is
sent to Google before the user clicks.

When points change (or the pass is revoked) we PATCH the object through the
Wallet REST API, best effort: a 404 simply means the user never saved it.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

import jwt
from sqlalchemy.orm import Session

from ..models import WalletPass
from ..security_config import get_base_url
from .config import GoogleConfig
from .service import BACKGROUND_HEX, PassContent, pass_content

logger = logging.getLogger(__name__)

SAVE_URL = "https://pay.google.com/gp/v/save/"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://walletobjects.googleapis.com/walletobjects/v1"
SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
CLASS_SUFFIX = "leagueledger_pass_v1"


def class_id(google: GoogleConfig) -> str:
    return f"{google.issuer_id}.{CLASS_SUFFIX}"


def object_id(google: GoogleConfig, serial: str) -> str:
    return f"{google.issuer_id}.{serial}"


def _text(value: str, language: str) -> dict:
    return {"defaultValue": {"language": language, "value": value}}


def generic_class(google: GoogleConfig) -> dict:
    return {"id": class_id(google)}


def generic_object(google: GoogleConfig, serial: str, content: PassContent) -> dict:
    """The ``GenericObject``: public data from ``content`` only."""
    rows = content.secondary + content.auxiliary
    data = {
        "id": object_id(google, serial),
        "classId": class_id(google),
        "state": "INACTIVE" if content.voided else "ACTIVE",
        "cardTitle": _text("LeagueLedger", content.language),
        "header": _text(content.header, content.language),
        "subheader": _text(content.header_label, content.language),
        "hexBackgroundColor": BACKGROUND_HEX,
        "logo": {"sourceUri": {"uri": f"{get_base_url()}/wallet/logo.png"}},
        "textModulesData": [{"id": item.key, "header": item.label, "body": item.value} for item in rows],
    }
    if not content.voided:
        data["barcode"] = {"type": "QR_CODE", "value": content.url}
        data["linksModuleData"] = {"uris": [{"uri": content.url, "description": content.header, "id": "page"}]}
    return data


def save_jwt(google: GoogleConfig, serial: str, content: PassContent, now: Optional[int] = None) -> str:
    claims = {
        "iss": google.client_email,
        "aud": "google",
        "typ": "savetowallet",
        "iat": int(now if now is not None else time.time()),
        "origins": [get_base_url()],
        "payload": {
            "genericClasses": [generic_class(google)],
            "genericObjects": [generic_object(google, serial, content)],
        },
    }
    return jwt.encode(claims, google.private_key, algorithm="RS256")


def save_url(google: GoogleConfig, serial: str, content: PassContent) -> str:
    return SAVE_URL + save_jwt(google, serial, content)


def _access_token(google: GoogleConfig, client) -> Optional[str]:
    now = int(time.time())
    assertion = jwt.encode(
        {"iss": google.client_email, "scope": SCOPE, "aud": TOKEN_URL, "iat": now, "exp": now + 3600},
        google.private_key, algorithm="RS256",
    )
    response = client.post(TOKEN_URL, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion,
    })
    if response.status_code != 200:
        logger.info("Google Wallet token request refused with HTTP %s", response.status_code)
        return None
    return response.json().get("access_token")


def patch_object(google: Optional[GoogleConfig], db: Session, wallet_pass: WalletPass, client=None) -> bool:
    """Send the current content to Google; False when skipped or refused."""
    if google is None:
        return False
    import httpx

    own_client = client is None
    client = client or httpx.Client(timeout=10)
    try:
        token = _access_token(google, client)
        if not token:
            return False
        body = generic_object(google, wallet_pass.serial, pass_content(db, wallet_pass))
        response = client.patch(f"{API_URL}/genericObject/{body['id']}", json=body,
                                headers={"Authorization": f"Bearer {token}"})
        if response.status_code == 404:
            return False  # never saved to Google Wallet
        if response.status_code >= 400:
            logger.info("Google Wallet update refused with HTTP %s", response.status_code)
            return False
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Google Wallet update failed (network)")
        return False
    finally:
        if own_client:
            client.close()
