"""Apple Wallet: ``.pkpass`` files and update pushes (#180).

A ``.pkpass`` is a zip with ``pass.json``, the images, ``manifest.json``
(SHA-1 of every file) and ``signature``: a detached PKCS#7 (CMS) signature of
``manifest.json`` with the Pass Type ID certificate, carrying Apple's WWDR
intermediate certificate. Signed with ``cryptography`` (no openssl binary).

Updates: the pass names our PassKit web service (``webServiceURL``,
``app/views/wallet.py``). When points change we send an empty push to every
registered device through APNs, authenticated with the same Pass Type ID
certificate (Wallet pushes use certificate-based APNs; no extra key needed).
The device then asks the web service which passes changed and downloads them.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import tempfile
import zipfile
from typing import Dict, Iterable, Optional

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7

from ..security_config import get_base_url
from .config import AppleConfig
from .images import pass_images
from .service import BACKGROUND_RGB, FOREGROUND_RGB, LABEL_RGB, PassContent

logger = logging.getLogger(__name__)

APNS_HOST = "https://api.push.apple.com"
WEB_SERVICE_PATH = "/wallet/apple"


def _rgb(value: tuple) -> str:
    return "rgb({}, {}, {})".format(*value)


def _field(item) -> dict:
    data = {"key": item.key, "label": item.label, "value": item.value}
    if item.change_message:
        data["changeMessage"] = item.change_message
    return data


def pass_json(apple: AppleConfig, serial: str, auth_token: str, content: PassContent) -> dict:
    """The ``pass.json`` of a generic pass. Only public data from ``content``."""
    data = {
        "formatVersion": 1,
        "passTypeIdentifier": apple.pass_type_id,
        "teamIdentifier": apple.team_id,
        "serialNumber": serial,
        "organizationName": "LeagueLedger",
        "description": content.description,
        "logoText": "LeagueLedger",
        "foregroundColor": _rgb(FOREGROUND_RGB),
        "backgroundColor": _rgb(BACKGROUND_RGB),
        "labelColor": _rgb(LABEL_RGB),
        "webServiceURL": get_base_url() + WEB_SERVICE_PATH,
        "authenticationToken": auth_token,
        "sharingProhibited": True,
        "generic": {
            "headerFields": [],
            "primaryFields": [{"key": "name", "label": content.header_label, "value": content.header}],
            "secondaryFields": [_field(item) for item in content.secondary],
            "auxiliaryFields": [_field(item) for item in content.auxiliary],
            "backFields": [_field(item) for item in content.back],
        },
    }
    if content.subheader and not content.secondary:
        data["generic"]["secondaryFields"] = [{"key": "league", "label": "", "value": content.subheader}]
    if content.voided:
        data["voided"] = True
    else:
        barcode = {"format": "PKBarcodeFormatQR", "message": content.url, "messageEncoding": "iso-8859-1"}
        data["barcodes"] = [barcode]
        data["barcode"] = barcode  # iOS < 9
    return data


def manifest(files: Dict[str, bytes]) -> bytes:
    return json.dumps(
        {name: hashlib.sha1(data).hexdigest() for name, data in sorted(files.items())},  # noqa: S324 - Apple's format
        indent=2,
    ).encode()


def sign_manifest(apple: AppleConfig, manifest_bytes: bytes) -> bytes:
    """Detached DER PKCS#7 signature of ``manifest.json`` (cert + WWDR intermediate)."""
    return (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(manifest_bytes)
        .add_signer(apple.certificate, apple.private_key, hashes.SHA256())
        .add_certificate(apple.wwdr_certificate)
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )


def build_pkpass(apple: AppleConfig, serial: str, auth_token: str, content: PassContent) -> bytes:
    files: Dict[str, bytes] = {
        "pass.json": json.dumps(pass_json(apple, serial, auth_token, content), ensure_ascii=False,
                                indent=2).encode("utf-8"),
        **pass_images(),
    }
    manifest_bytes = manifest(files)
    files["manifest.json"] = manifest_bytes
    files["signature"] = sign_manifest(apple, manifest_bytes)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# APNs
# --------------------------------------------------------------------------- #

def push_update(apple: Optional[AppleConfig], push_tokens: Iterable[str], client=None) -> int:
    """Empty push to each device token; returns how many APNs accepted.

    Needs HTTP/2 (the ``h2`` package); without it the push is skipped and the
    devices pick the change up on their next manual refresh.
    """
    tokens = sorted({token for token in push_tokens if token})
    if apple is None or not tokens:
        return 0
    own_client = client is None
    cert_path = key_path = None
    if own_client:
        try:
            import h2  # noqa: F401
        except ImportError:
            logger.info("Apple Wallet push skipped: the h2 package (HTTP/2) is not installed.")
            return 0
        import ssl

        import httpx

        # The TLS client certificate has to come from files; written 0600 and removed right after.
        with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".pem") as cert_file:
            cert_file.write(apple.cert_pem)
            cert_path = cert_file.name
        with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".pem") as key_file:
            os.chmod(key_file.name, 0o600)
            key_file.write(apple.key_pem)
            key_path = key_file.name
        context = ssl.create_default_context()
        context.load_cert_chain(cert_path, key_path)
        client = httpx.Client(http2=True, verify=context, timeout=10)
    accepted = 0
    try:
        for token in tokens:
            try:
                response = client.post(f"{APNS_HOST}/3/device/{token}", content=b"{}",
                                       headers={"apns-topic": apple.pass_type_id})
            except Exception:  # noqa: BLE001
                logger.warning("Apple Wallet push failed (network)")
                continue
            if response.status_code == 200:
                accepted += 1
            else:
                logger.info("Apple Wallet push refused with HTTP %s", response.status_code)
    finally:
        if own_client:
            client.close()
            for path in (cert_path, key_path):
                if path:
                    try:
                        os.unlink(path)
                    except OSError:  # pragma: no cover
                        pass
    return accepted
