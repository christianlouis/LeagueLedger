"""Wallet credentials from the environment (#180).

Apple Wallet needs all of ``APPLE_PASS_TYPE_ID``, ``APPLE_TEAM_ID``,
``APPLE_PASS_CERT_PEM``, ``APPLE_PASS_KEY_PEM`` and ``APPLE_WWDR_CERT_PEM``
(``APPLE_PASS_KEY_PASSWORD`` only if the key is encrypted). Google Wallet needs
``GOOGLE_WALLET_ISSUER_ID`` and ``GOOGLE_WALLET_SERVICE_ACCOUNT_JSON``.

PEM and JSON values may be given as-is, with literal ``\\n`` instead of line
breaks (one-line env values), or base64-encoded. A value that is set but cannot
be parsed disables that wallet and logs which variable is wrong - never the
value itself.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

logger = logging.getLogger(__name__)

APPLE_ENV = ("APPLE_PASS_TYPE_ID", "APPLE_TEAM_ID", "APPLE_PASS_CERT_PEM", "APPLE_PASS_KEY_PEM",
             "APPLE_WWDR_CERT_PEM")
GOOGLE_ENV = ("GOOGLE_WALLET_ISSUER_ID", "GOOGLE_WALLET_SERVICE_ACCOUNT_JSON")


@dataclass(frozen=True)
class AppleConfig:
    pass_type_id: str
    team_id: str
    certificate: object  # cryptography x509.Certificate
    private_key: object
    wwdr_certificate: object
    cert_pem: bytes  # for the APNs TLS client certificate
    key_pem: bytes  # unencrypted PKCS#8


@dataclass(frozen=True)
class GoogleConfig:
    issuer_id: str
    client_email: str
    private_key: object  # cryptography RSA private key
    private_key_pem: str


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _text_value(value: str) -> str:
    """Undo one-line env encodings: literal ``\\n`` or base64."""
    if value.startswith("{"):
        return value  # JSON keeps its own "\\n" escapes
    if "-----BEGIN" in value:
        return value.replace("\\n", "\n") if "\n" not in value else value
    try:
        decoded = base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return value
    return decoded


def _signature() -> tuple:
    """Changes whenever a wallet variable changes (cache key; never logged)."""
    return tuple(os.getenv(name) for name in (*APPLE_ENV, "APPLE_PASS_KEY_PASSWORD", *GOOGLE_ENV))


@lru_cache(maxsize=4)
def _apple_config(_key: tuple) -> Optional[AppleConfig]:
    if not all(_env(name) for name in APPLE_ENV):
        return None
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    current = "APPLE_PASS_CERT_PEM"
    try:
        certificate = x509.load_pem_x509_certificate(_text_value(_env(current)).encode())
        current = "APPLE_WWDR_CERT_PEM"
        wwdr = x509.load_pem_x509_certificate(_text_value(_env(current)).encode())
        current = "APPLE_PASS_KEY_PEM"
        password = os.getenv("APPLE_PASS_KEY_PASSWORD") or None
        key = serialization.load_pem_private_key(
            _text_value(_env(current)).encode(), password=password.encode() if password else None
        )
    except Exception:  # noqa: BLE001 - any parse error: wallet stays off
        logger.warning("Apple Wallet disabled: %s could not be read (PEM expected).", current)
        return None
    return AppleConfig(
        pass_type_id=_env("APPLE_PASS_TYPE_ID"),
        team_id=_env("APPLE_TEAM_ID"),
        certificate=certificate,
        private_key=key,
        wwdr_certificate=wwdr,
        cert_pem=certificate.public_bytes(serialization.Encoding.PEM),
        key_pem=key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()),
    )


@lru_cache(maxsize=4)
def _google_config(_key: tuple) -> Optional[GoogleConfig]:
    if not all(_env(name) for name in GOOGLE_ENV):
        return None
    from cryptography.hazmat.primitives import serialization

    try:
        account = json.loads(_text_value(_env("GOOGLE_WALLET_SERVICE_ACCOUNT_JSON")))
        pem = account["private_key"]
        key = serialization.load_pem_private_key(pem.encode(), password=None)
        email = account["client_email"]
    except Exception:  # noqa: BLE001
        logger.warning("Google Wallet disabled: GOOGLE_WALLET_SERVICE_ACCOUNT_JSON could not be read "
                       "(service account key JSON expected).")
        return None
    return GoogleConfig(issuer_id=_env("GOOGLE_WALLET_ISSUER_ID"), client_email=email,
                        private_key=key, private_key_pem=pem)


def apple_config() -> Optional[AppleConfig]:
    return _apple_config(_signature())


def google_config() -> Optional[GoogleConfig]:
    return _google_config(_signature())


def apple_enabled() -> bool:
    return apple_config() is not None


def google_enabled() -> bool:
    return google_config() is not None


def wallet_enabled() -> bool:
    """True once at least one wallet is fully configured."""
    return apple_enabled() or google_enabled()
