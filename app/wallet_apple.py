"""Apple Wallet: build and sign ``.pkpass`` files, push updates via APNs (#180).

Configuration (all PEM values may also be given as ``*_FILE`` paths):
    APPLE_WALLET_PASS_TYPE_ID   e.g. ``pass.net.leagueledger.team``
    APPLE_WALLET_TEAM_ID        Apple developer team id (falls back to APPLE_TEAM_ID)
    APPLE_WALLET_CERT           Pass Type ID certificate (PEM)
    APPLE_WALLET_KEY            its private key (PEM)
    APPLE_WALLET_KEY_PASSWORD   optional password of the key
    APPLE_WALLET_WWDR_CERT      Apple WWDR intermediate G4 (PEM)

Without all of these the Apple button is hidden and nothing is pushed.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import ssl
import tempfile
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7

from . import wallet

logger = logging.getLogger(__name__)

APNS_HOST = "https://api.push.apple.com"
CONTENT_TYPE = "application/vnd.apple.pkpass"
MONOGRAM = Path(__file__).resolve().parent / "static" / "images" / "logos" / "monogram.png"


def _env_pem(name: str) -> Optional[bytes]:
    value = (os.getenv(name) or "").strip()
    if not value:
        path = (os.getenv(f"{name}_FILE") or "").strip()
        if path and os.path.isfile(path):
            return Path(path).read_bytes()
        return None
    # Kubernetes secrets and .env files sometimes carry literal "\n".
    return value.replace("\\n", "\n").encode()


@dataclass(frozen=True)
class AppleWalletConfig:
    pass_type_id: str
    team_id: str
    cert_pem: bytes
    key_pem: bytes
    key_password: Optional[bytes]
    wwdr_pem: bytes

    @classmethod
    def from_env(cls) -> Optional["AppleWalletConfig"]:
        pass_type_id = (os.getenv("APPLE_WALLET_PASS_TYPE_ID") or "").strip()
        team_id = (os.getenv("APPLE_WALLET_TEAM_ID") or os.getenv("APPLE_TEAM_ID") or "").strip()
        cert, key, wwdr = _env_pem("APPLE_WALLET_CERT"), _env_pem("APPLE_WALLET_KEY"), _env_pem("APPLE_WALLET_WWDR_CERT")
        if not (pass_type_id and team_id and cert and key and wwdr):
            return None
        password = (os.getenv("APPLE_WALLET_KEY_PASSWORD") or "").encode() or None
        return cls(pass_type_id, team_id, cert, key, password, wwdr)


def config() -> Optional[AppleWalletConfig]:
    return AppleWalletConfig.from_env()


# --- images ------------------------------------------------------------------------------


@lru_cache(maxsize=None)
def _images() -> dict:
    """icon/logo in the sizes Wallet asks for, cut from the LL monogram."""
    from PIL import Image

    source = Image.open(MONOGRAM).convert("RGB")
    width, height = source.size
    square = source.crop((int(width * 0.25), int(height * 0.25), int(width * 0.75), int(height * 0.75)))
    files = {}
    for name, size in (("icon.png", 29), ("icon@2x.png", 58), ("icon@3x.png", 87),
                       ("logo.png", 50), ("logo@2x.png", 100), ("logo@3x.png", 150)):
        buffer = io.BytesIO()
        square.resize((size, size), Image.LANCZOS).save(buffer, format="PNG", optimize=True)
        files[name] = buffer.getvalue()
    return files


# --- pass.json -----------------------------------------------------------------------------


def _rgb(color) -> str:
    return "rgb({},{},{})".format(*color)


def pass_json(cfg: AppleWalletConfig, wallet_pass, content: dict) -> dict:
    data = {
        "formatVersion": 1,
        "passTypeIdentifier": cfg.pass_type_id,
        "serialNumber": wallet_pass.serial,
        "teamIdentifier": cfg.team_id,
        "organizationName": "LeagueLedger",
        "description": f"LeagueLedger: {content['team']}",
        "webServiceURL": f"{wallet.base_url()}/wallet/apple",
        "authenticationToken": wallet.auth_token(wallet_pass.serial),
        "backgroundColor": _rgb(wallet.COLOR_BACKGROUND),
        "foregroundColor": _rgb(wallet.COLOR_FOREGROUND),
        "labelColor": _rgb(wallet.COLOR_LABEL),
        "logoText": content["league"],
        "sharingProhibited": True,
        "barcodes": [{"format": "PKBarcodeFormatQR", "message": content["team_url"],
                      "messageEncoding": "iso-8859-1"}],
    }
    if content.get("voided"):
        data["voided"] = True
        data["generic"] = {
            "primaryFields": [{"key": "team", "label": "", "value": content["team"]}],
            "backFields": [{"key": "note", "label": "", "value": content["note"]}],
        }
        return data
    labels = content["labels"]
    place = content["place"]
    if content.get("is_guest") and place == "–":
        place = labels["guest"]
    next_field = {"key": "next", "label": labels["next"], "value": labels["none_planned"]}
    if content.get("next_night"):
        next_field = {"key": "next", "label": labels["next"], "value": content["next_night"],
                      "dateStyle": "PKDateStyleMedium", "timeStyle": "PKDateStyleShort",
                      "changeMessage": labels["next"] + ": %@"}
        data["relevantDate"] = content["next_night"]
    back = [
        {"key": "season", "label": labels["season"], "value": content["season"] or "–"},
        {"key": "venue", "label": labels["venue"], "value": content["venue"] or "–"},
        {"key": "nights", "label": labels["nights"], "value": str(content["season_nights"])},
        {"key": "wins", "label": labels["wins"], "value": str(content["wins"])},
        {"key": "link", "label": labels["team_page"], "value": content["team_url"],
         "attributedValue": f"<a href='{content['team_url']}'>{content['team_url']}</a>"},
        {"key": "privacy", "label": labels["privacy"], "value": labels["privacy_text"]},
    ]
    if content.get("news"):
        # First back field; its changeMessage makes the phone show the line as a notification.
        back.insert(0, {"key": "news", "label": labels["news"], "value": content["news"]["text"],
                        "changeMessage": "%@"})
    data["generic"] = {
        "headerFields": [{"key": "place", "label": labels["place"], "value": place,
                          "changeMessage": labels["new_place"]}],
        "primaryFields": [{"key": "team", "label": labels["team"], "value": content["team"]}],
        "secondaryFields": [
            {"key": "points", "label": labels["points"], "value": content["points"],
             "changeMessage": labels["points"] + ": %@"},
            {"key": "rank", "label": labels["rank"], "value": content["rank"] or "–"},
        ],
        "auxiliaryFields": [next_field],
        "backFields": back,
    }
    return data


# --- signing --------------------------------------------------------------------------------


def _sign(cfg: AppleWalletConfig, manifest: bytes) -> bytes:
    cert = x509.load_pem_x509_certificate(cfg.cert_pem)
    key = serialization.load_pem_private_key(cfg.key_pem, password=cfg.key_password)
    wwdr = x509.load_pem_x509_certificate(cfg.wwdr_pem)
    return (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(manifest)
        .add_signer(cert, key, hashes.SHA256())
        .add_certificate(wwdr)
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )


def build_pkpass(cfg: AppleWalletConfig, wallet_pass, content: dict) -> bytes:
    files = {"pass.json": json.dumps(pass_json(cfg, wallet_pass, content), ensure_ascii=False).encode("utf-8")}
    files.update(_images())
    manifest = json.dumps({name: hashlib.sha1(data).hexdigest() for name, data in files.items()},
                          sort_keys=True).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", manifest)
        archive.writestr("signature", _sign(cfg, manifest))
    return buffer.getvalue()


# --- APNs ------------------------------------------------------------------------------------


def _ssl_context(cfg: AppleWalletConfig) -> ssl.SSLContext:
    context = ssl.create_default_context()
    # load_cert_chain wants files: write them to a private temp dir for the moment.
    with tempfile.TemporaryDirectory() as folder:
        cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
        for path, data in ((cert_path, cfg.cert_pem), (key_path, cfg.key_pem)):
            with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as handle:
                handle.write(data)
        context.load_cert_chain(cert_path, key_path, password=cfg.key_password)
    return context


def push_updates(tokens: Iterable[str], cfg: Optional[AppleWalletConfig] = None) -> List[str]:
    """Tell the devices to fetch the pass again (empty payload, topic = pass type id).

    Returns the tokens APNs reports as gone (410 / BadDeviceToken): their
    registrations can be dropped.
    """
    import httpx

    cfg = cfg or config()
    tokens = [token for token in dict.fromkeys(tokens) if token]
    if cfg is None or not tokens:
        return []
    dead = []
    with httpx.Client(http2=True, verify=_ssl_context(cfg), timeout=10) as client:
        for token in tokens:
            response = client.post(f"{APNS_HOST}/3/device/{token}", content=b"{}",
                                   headers={"apns-topic": cfg.pass_type_id})
            if response.status_code == 200:
                continue
            if response.status_code == 410 or "BadDeviceToken" in response.text:
                dead.append(token)
            else:
                logger.info("APNs push for a wallet pass: %s %s", response.status_code, response.text[:200])
    return dead
