"""Google Wallet: "Save to Google Wallet" links and object updates (#180).

Configuration:
    GOOGLE_WALLET_ISSUER_ID            numeric issuer id from the Google Pay & Wallet Console
    GOOGLE_WALLET_SERVICE_ACCOUNT      service account key JSON (or GOOGLE_WALLET_SERVICE_ACCOUNT_FILE)

The pass is a Generic pass. The class (``<issuer>.leagueledger_team``) travels
inside the save link, so nothing has to be created in the console by hand.
Updates PATCH the object through the Wallet REST API with the same service
account (scope ``wallet_object.issuer``).
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

import jwt

from . import wallet

logger = logging.getLogger(__name__)

CLASS_SUFFIX = "leagueledger_team"
SAVE_URL = "https://pay.google.com/gp/v/save/"
API = "https://walletobjects.googleapis.com/walletobjects/v1"
SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
TOKEN_URI = "https://oauth2.googleapis.com/token"


@dataclass(frozen=True)
class GoogleWalletConfig:
    issuer_id: str
    client_email: str
    private_key: str
    private_key_id: Optional[str]
    token_uri: str

    @classmethod
    def from_env(cls) -> Optional["GoogleWalletConfig"]:
        issuer = (os.getenv("GOOGLE_WALLET_ISSUER_ID") or "").strip()
        raw = (os.getenv("GOOGLE_WALLET_SERVICE_ACCOUNT") or "").strip()
        path = (os.getenv("GOOGLE_WALLET_SERVICE_ACCOUNT_FILE") or "").strip()
        if not raw and path and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                raw = handle.read()
        if not (issuer and raw):
            return None
        try:
            account = json.loads(raw)
            return cls(issuer, account["client_email"], account["private_key"], account.get("private_key_id"),
                       account.get("token_uri") or TOKEN_URI)
        except (ValueError, KeyError, TypeError):
            logger.error("GOOGLE_WALLET_SERVICE_ACCOUNT is not a service account key JSON")
            return None


def config() -> Optional[GoogleWalletConfig]:
    return GoogleWalletConfig.from_env()


def class_id(cfg: GoogleWalletConfig) -> str:
    return f"{cfg.issuer_id}.{CLASS_SUFFIX}"


def object_id(cfg: GoogleWalletConfig, wallet_pass) -> str:
    return f"{cfg.issuer_id}.{wallet_pass.serial}"


def _text(value: str, lang: str) -> dict:
    return {"defaultValue": {"language": lang, "value": value or "–"}}


def generic_class(cfg: GoogleWalletConfig) -> dict:
    return {"id": class_id(cfg)}


def generic_object(cfg: GoogleWalletConfig, wallet_pass, content: dict) -> dict:
    lang = content.get("lang") or "de"
    base = wallet.base_url()
    obj = {
        "id": object_id(cfg, wallet_pass),
        "classId": class_id(cfg),
        "state": "ACTIVE",
        "hexBackgroundColor": "#{:02x}{:02x}{:02x}".format(*wallet.COLOR_BACKGROUND),
        "logo": {"sourceUri": {"uri": f"{base}/static/images/logos/monogram.png"}},
        "cardTitle": _text(content["league"], lang),
        "header": _text(content["team"], lang),
        "barcode": {"type": "QR_CODE", "value": content["team_url"]},
    }
    if content.get("voided"):
        obj["state"] = "INACTIVE"
        obj["subheader"] = _text(content["note"], lang)
        return obj
    labels = content["labels"]
    place = content["place"]
    if content.get("is_guest") and place == "–":
        place = labels["guest"]
    if content.get("next_night"):
        from datetime import datetime

        moment = datetime.fromisoformat(content["next_night"])
        next_text = moment.strftime("%d.%m.%Y %H:%M")
        if content.get("next_venue"):
            next_text += f", {content['next_venue']}"
    else:
        next_text = labels["none_planned"]
    obj["subheader"] = _text(f"{labels['place']} {place}", lang)
    obj["textModulesData"] = [
        {"id": "points", "header": labels["points"], "body": content["points"]},
        {"id": "rank", "header": labels["rank"], "body": content["rank"] or "–"},
        {"id": "next", "header": labels["next"], "body": next_text},
        {"id": "nights", "header": labels["nights"], "body": str(content["season_nights"])},
        {"id": "privacy", "header": labels["privacy"], "body": labels["privacy_text"]},
    ]
    if content.get("news"):
        obj["textModulesData"].insert(0, {"id": "news", "header": labels["news"], "body": content["news"]["text"]})
    obj["linksModuleData"] = {"uris": [{"id": "team", "uri": content["team_url"], "description": labels["team_page"]}]}
    return obj


def save_url(cfg: GoogleWalletConfig, wallet_pass, content: dict) -> str:
    """The "Save to Google Wallet" link: a JWT signed with the service account key."""
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(wallet.base_url()))
    claims = {
        "iss": cfg.client_email,
        "aud": "google",
        "typ": "savetowallet",
        "iat": int(time.time()),
        "origins": [origin],
        "payload": {
            "genericClasses": [generic_class(cfg)],
            "genericObjects": [generic_object(cfg, wallet_pass, content)],
        },
    }
    headers = {"kid": cfg.private_key_id} if cfg.private_key_id else None
    token = jwt.encode(claims, cfg.private_key, algorithm="RS256", headers=headers)
    return SAVE_URL + token


_token_cache: dict = {}


def access_token(cfg: GoogleWalletConfig, client) -> str:
    cached = _token_cache.get(cfg.client_email)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    now = int(time.time())
    assertion = jwt.encode({"iss": cfg.client_email, "scope": SCOPE, "aud": cfg.token_uri,
                            "iat": now, "exp": now + 3600}, cfg.private_key, algorithm="RS256")
    response = client.post(cfg.token_uri, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                                "assertion": assertion})
    response.raise_for_status()
    data = response.json()
    _token_cache[cfg.client_email] = (data["access_token"], now + int(data.get("expires_in", 3600)))
    return data["access_token"]


def patch_object(wallet_pass, content: dict, cfg: Optional[GoogleWalletConfig] = None, client=None) -> bool:
    """Send the new content to Google. False when the player never saved the pass (404)."""
    import httpx

    cfg = cfg or config()
    if cfg is None:
        return False
    own_client = client is None
    client = client or httpx.Client(timeout=10)
    try:
        body = generic_object(cfg, wallet_pass, content)
        response = client.patch(f"{API}/genericObject/{body['id']}", json=body,
                                headers={"Authorization": f"Bearer {access_token(cfg, client)}"})
        if response.status_code == 404:
            return False
        if response.status_code >= 400:
            logger.info("Google Wallet update: %s %s", response.status_code, response.text[:200])
            return False
        return True
    finally:
        if own_client:
            client.close()


def add_message(wallet_pass, news: dict, cfg: Optional[GoogleWalletConfig] = None, client=None) -> bool:
    """Show ``news`` as a Google Wallet message with a notification on the phone.

    Google allows a few notifying messages per pass and day; when it refuses,
    the line is still on the pass (text module), only without a notification.
    """
    import httpx

    cfg = cfg or config()
    if cfg is None or not news:
        return False
    own_client = client is None
    client = client or httpx.Client(timeout=10)
    try:
        body = {"message": {
            "id": f"news-{news['key']}"[:64],
            "header": (news.get("title") or "LeagueLedger")[:60],
            "body": news["text"],
            "messageType": "TEXT_AND_NOTIFY",
        }}
        response = client.post(f"{API}/genericObject/{object_id(cfg, wallet_pass)}/addMessage", json=body,
                               headers={"Authorization": f"Bearer {access_token(cfg, client)}"})
        if response.status_code >= 400:
            logger.info("Google Wallet message: %s %s", response.status_code, response.text[:200])
            return False
        return True
    finally:
        if own_client:
            client.close()
