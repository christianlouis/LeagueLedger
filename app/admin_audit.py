#!/usr/bin/env python3
"""Audit log of administrative actions (#64).

``audit(db, user, action, target, changes)`` adds one ``AdminAudit`` row to the
caller's session; it never commits, so the entry is written in the same
transaction as the action (and rolled back with it).

``changes`` is a small dict. By convention an update stores
``{"field": [old, new]}`` (see ``diff``); a create or delete stores the
non-empty fields as ``[None, value]`` / ``[value, None]``. Every value passes
``redact``: fields named like a password, token, secret, key, hash or code
(QR codes and invite links are bearer tokens) are replaced by ``"***"``,
binary columns by ``"<binary>"``, long strings are cut. E-mail fields are
masked (``a***@example.de``). For user accounts only ``USER_FIELDS`` (no names,
no addresses) are kept and the label is ``User #<id>``; ``forget_user`` scrubs
the remaining traces when an account is deleted or anonymised.

Retention: entries older than ``RETENTION_DAYS`` are deleted by ``prune``.
Production runs it as a daily Kubernetes CronJob; by hand::

    python -m app.admin_audit prune            # older than 365 days
    python -m app.admin_audit prune --days 180
"""
import argparse
import datetime as dt
import decimal
import re
import sys
from typing import Any, Dict, Iterable, Optional

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import types as sa_types
from sqlalchemy.orm import Session

from .models import AdminAudit, User

RETENTION_DAYS = 365

CREATE = "create"
UPDATE = "update"
DELETE = "delete"
ELEVATE = "elevate"
ROLE_GRANT = "role_grant"
ROLE_REVOKE = "role_revoke"
MERGE = "merge"
INVITE = "invite"
INVITE_REVOKE = "invite_revoke"
ARCHIVE = "archive"
RESTORE = "restore"
DEMOTE = "demote"
CANCEL = "cancel"
PAID_OUT = "paid_out"
REFUND = "refund"
RENAME = "rename"
ADMIN_LINK = "admin_link"
LINK = "link"

ACTIONS = (CREATE, UPDATE, DELETE, ELEVATE, DEMOTE, ROLE_GRANT, ROLE_REVOKE, MERGE, INVITE, INVITE_REVOKE, ARCHIVE,
           RESTORE, CANCEL, PAID_OUT, REFUND, RENAME, ADMIN_LINK, LINK)

# Personal data minimisation (GDPR): for user accounts only these fields are
# stored, the label is "User #<id>"; e-mail addresses anywhere are masked.
USERS_MODEL = "users"
USER_FIELDS = ("id", "is_admin", "is_active", "is_verified", "language")
INVITATIONS_MODEL = "invitations"

REDACTED = "***"
BINARY = "<binary>"
MAX_VALUE_LENGTH = 200
LABEL_LENGTH = 200

# Name parts (split at "_") that mark a secret. "hashed_password", "token_hash",
# "reset_token", "api_key", "code" (a QR code is the token that earns points).
SECRET_PARTS = {"password", "passwd", "pwd", "token", "secret", "key", "hash", "hashed", "code", "otp", "salt",
                "credential", "credentials"}
_SECRET_RE = re.compile(r"(password|secret|token)", re.IGNORECASE)


def is_secret_field(name: str) -> bool:
    """True for fields whose value must never be logged.

    Foreign keys (``*_id``) are plain row ids and stay readable, e.g. ``qr_code_id``.
    """
    lowered = (name or "").lower()
    if lowered.endswith("_id") or lowered == "id":
        return False
    if _SECRET_RE.search(lowered):
        return True
    return any(part in SECRET_PARTS for part in re.split(r"[^a-z0-9]+", lowered))


def is_email_field(name: str) -> bool:
    lowered = (name or "").lower()
    return lowered == "email" or lowered.endswith("_email") or lowered.startswith("email_")


def mask_email(value: Any) -> Any:
    """``alice@example.de`` -> ``a***@example.de`` (None and non-addresses stay recognisable but masked)."""
    if value is None:
        return None
    text = str(value)
    local, at, domain = text.partition("@")
    if not at:
        return REDACTED
    return f"{local[:1]}***@{domain}"


def _plain(value: Any) -> Any:
    """``value`` as something JSON can store, cut to a sensible size."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return BINARY
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in list(value)[:50]]
    if isinstance(value, dict):
        return {str(key): _clean_value(str(key), item) for key, item in list(value.items())[:50]}
    text = str(value)
    return text if len(text) <= MAX_VALUE_LENGTH else text[:MAX_VALUE_LENGTH - 1] + "…"


def redact(changes: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``changes`` with secrets masked and every value JSON-safe; None when empty."""
    if not changes:
        return None
    return {str(key): _clean_value(str(key), value) for key, value in changes.items()}


def _clean_value(key: str, value: Any) -> Any:
    """One ``changes`` value: secrets masked, e-mail addresses masked, the rest JSON-safe."""
    is_pair = isinstance(value, list) and len(value) == 2
    if is_secret_field(key):
        if is_pair:
            # Keep the shape of a diff ("was set" / "was cleared") without the values.
            return [None if value[0] is None else REDACTED, None if value[1] is None else REDACTED]
        return REDACTED
    if is_email_field(key):
        if is_pair:
            return [mask_email(value[0]), mask_email(value[1])]
        return mask_email(value)
    return _plain(value)


def user_changes(changes: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``changes`` of a user account reduced to the non-personal ``USER_FIELDS``."""
    if not changes:
        return None
    return {key: value for key, value in changes.items() if key in USER_FIELDS} or None


def user_label(user_id: Optional[int]) -> str:
    return f"User #{user_id}" if user_id is not None else "User"


def values(record: Any, exclude: Iterable[str] = ()) -> Dict[str, Any]:
    """Column values of an ORM object, keyed by attribute name.

    Binary columns are not loaded (they are often deferred images) and show up
    as ``"<binary>"``; secrets are left to ``redact``.
    """
    skip = set(exclude)
    result: Dict[str, Any] = {}
    for attr in sa_inspect(type(record)).column_attrs:
        if attr.key in skip:
            continue
        column = attr.columns[0]
        if isinstance(column.type, sa_types.LargeBinary):
            result[attr.key] = BINARY
            continue
        result[attr.key] = getattr(record, attr.key)
    return result


def diff(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, list]:
    """``{field: [old, new]}`` for every field whose value changed."""
    changed = {}
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old != new:
            changed[key] = [old, new]
    return changed


def created(record: Any) -> Dict[str, list]:
    """Diff of a new row: its non-empty fields as ``[None, value]``."""
    return {key: [None, value] for key, value in values(record).items()
            if value not in (None, "", BINARY) and key != "id"}


def deleted(record: Any) -> Dict[str, list]:
    """Diff of a deleted row: its non-empty fields as ``[value, None]``."""
    return {key: [value, None] for key, value in values(record).items()
            if value not in (None, "", BINARY) and key != "id"}


def label_of(record: Any) -> str:
    """Short human label of a row: its name, title or label, else ``#id``.

    Never personal data: user accounts are ``User #<id>``, invitations
    ``Einladung #<id>`` plus the masked address (never the plain e-mail).
    """
    record_id = getattr(record, "id", None)
    table = getattr(record, "__tablename__", None)
    if table == USERS_MODEL:
        return user_label(record_id)
    if table == INVITATIONS_MODEL:
        email = getattr(record, "email", None)
        return f"Einladung #{record_id}" + (f" ({mask_email(email)})" if email else "")
    for attr in ("name", "title", "label", "venue"):
        value = getattr(record, attr, None) if attr in _columns(record) else None
        if value:
            return str(value)[:LABEL_LENGTH]
    return f"#{record_id}" if record_id is not None else ""


def _columns(record: Any) -> set:
    try:
        return {attr.key for attr in sa_inspect(type(record)).column_attrs}
    except Exception:  # not a mapped class
        return set()


def _actor(db: Session, user: Any):
    """``(user_id, username)`` of the acting user (an object, an id or None)."""
    if user is None:
        return None, None
    if isinstance(user, int):
        row = db.get(User, user)
        return user, (row.username if row is not None else None)
    return getattr(user, "id", None), getattr(user, "username", None)


def audit(db: Session, user: Any, action: str, target: Any = None, changes: Optional[Dict[str, Any]] = None, *,
          model: Optional[str] = None, target_id: Optional[int] = None,
          label: Optional[str] = None) -> AdminAudit:
    """Add an audit entry to ``db`` (no commit).

    ``target`` is the ORM object acted on; a new object without an id yet is
    flushed first. ``model``/``target_id``/``label`` override what is derived
    from it (or describe a target that has no object).
    """
    if target is not None:
        if getattr(target, "id", None) is None and target in db:
            db.flush()
        model = model or getattr(target, "__tablename__", type(target).__name__)
        target_id = target_id if target_id is not None else getattr(target, "id", None)
        label = label if label is not None else label_of(target)
    if model == USERS_MODEL:
        label, changes = user_label(target_id), user_changes(changes)
    user_id, username = _actor(db, user)
    entry = AdminAudit(
        user_id=user_id,
        username=(username or None) and str(username)[:100],
        action=action[:30],
        target_model=(model or "unknown")[:50],
        target_id=target_id,
        target_label=(label or None) and str(label)[:LABEL_LENGTH],
        changes=redact(changes),
    )
    db.add(entry)
    return entry


def forget_user(db: Session, user_id: int, anonymous_name: str, *, old_username: Optional[str] = None,
                unlink: bool = False) -> None:
    """Scrub the personal traces of account ``user_id`` from the log (no commit).

    Entries the user made keep their action but show ``anonymous_name``
    (``unlink`` also drops the link to the account, for a hard delete).
    Entries about the account keep only ``USER_FIELDS``; role labels
    starting with the old username get ``User #<id>`` instead.
    """
    db.flush()
    values_ = {"username": anonymous_name[:100]}
    if unlink:
        values_["user_id"] = None
    db.query(AdminAudit).filter(AdminAudit.user_id == user_id).update(values_, synchronize_session="fetch")
    for entry in db.query(AdminAudit).filter(AdminAudit.target_model == USERS_MODEL,
                                             AdminAudit.target_id == user_id).all():
        entry.target_label = user_label(user_id)
        entry.changes = user_changes(entry.changes)
    if old_username:
        prefix = f"{old_username} @ "
        like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        for entry in db.query(AdminAudit).filter(AdminAudit.target_label.like(like, escape="\\")).all():
            if entry.target_label.startswith(prefix):
                entry.target_label = (user_label(user_id) + " @ " + entry.target_label[len(prefix):])[:LABEL_LENGTH]


def prune(db: Session, days: int = RETENTION_DAYS, now: Optional[dt.datetime] = None) -> int:
    """Delete entries older than ``days``; returns how many. Commits."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    cutoff = now - dt.timedelta(days=days)
    count = db.query(AdminAudit).filter(AdminAudit.created_at < cutoff).delete(synchronize_session=False)
    db.commit()
    return count


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.admin_audit", description="Admin audit log maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    prune_parser = sub.add_parser("prune", help=f"delete entries older than N days (default {RETENTION_DAYS})")
    prune_parser.add_argument("--days", type=int, default=RETENTION_DAYS)
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")

    from .db import SessionLocal

    db = SessionLocal()
    try:
        removed = prune(db, args.days)
    finally:
        db.close()
    print(f"Pruned {removed} admin audit entries older than {args.days} days.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
