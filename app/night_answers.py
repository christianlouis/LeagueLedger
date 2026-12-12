"""Questions and answers of a quiz night for the players who were there (#228).

The questions belong to Quizarium: Rover question sets are sold in kits, so
LeagueLedger never stores them. When a checked-in player opens the answers of
a night, LeagueLedger asks Quizarium for them server-side (signed request,
short in-memory cache only) and shows them for 14 days after the night.

Contract of the Quizarium endpoint: docs/integrations/night-answers.md.
Off by default; switched on with ``NIGHT_ANSWERS_ENABLED=1`` plus
``NIGHT_ANSWERS_URL`` and a secret.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy.orm import Session

from .models import Event, EventPlayer, User
from .quiz_results import SECRET_ENV as RESULTS_SECRET_ENV
from .quiz_results import SIGNATURE_HEADER, STATUS_PUBLISHED, TIMESTAMP_HEADER, compute_signature

logger = logging.getLogger(__name__)

ENABLED_ENV = "NIGHT_ANSWERS_ENABLED"
URL_ENV = "NIGHT_ANSWERS_URL"
SECRET_ENV = "NIGHT_ANSWERS_SECRET"
# Nights delivered by this webhook source have their questions in Quizarium.
QUIZARIUM_SOURCE = "quizarium"
ACCESS_DAYS = 14
# Prefix of the signed message; keeps these signatures apart from result webhooks.
SIGNATURE_PURPOSE = "night-answers:"
CONTRACT_VERSION = 1

TIMEOUT_SECONDS = 5.0
CACHE_SECONDS = 600
ERROR_CACHE_SECONDS = 30
CACHE_MAX_ENTRIES = 64
MAX_RESPONSE_BYTES = 512 * 1024
MAX_ROUNDS = 30
MAX_QUESTIONS = 60
MAX_TEXT = 2000
MAX_ACCEPTED = 10

# Access states (night page box and answers page).
OK = "ok"
DISABLED = "disabled"          # feature off or not configured
NOT_AVAILABLE = "not_available"  # not a Quizarium night
NOT_YET = "not_yet"            # results not published yet: the quiz may still run
LOGIN = "login"
NOT_CHECKED_IN = "not_checked_in"
EXPIRED = "expired"


class NightAnswersUnavailable(Exception):
    """Quizarium could not deliver the answers (network, signature, 404 ...)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Question:
    number: int
    question: str
    answer: str
    accepted: List[str] = field(default_factory=list)
    bonus: Optional[float] = None


@dataclass
class Round:
    number: int
    title: str
    kind: str
    questions: List[Question]


@dataclass
class NightAnswers:
    title: str
    rounds: List[Round]


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def configured_url() -> Optional[str]:
    raw = (os.getenv(URL_ENV) or "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment:
        logger.warning("%s is not a plain http(s) URL; night answers stay off", URL_ENV)
        return None
    return raw.rstrip("/")


def signing_secret() -> Optional[str]:
    """Own secret, else the first entry of the results webhook secret list."""
    for name in (SECRET_ENV, RESULTS_SECRET_ENV):
        for entry in (os.getenv(name) or "").split(","):
            if entry.strip():
                return entry.strip()
    return None


def feature_enabled() -> bool:
    return _truthy(os.getenv(ENABLED_ENV)) and configured_url() is not None and signing_secret() is not None


# --------------------------------------------------------------------------- #
# Who may see the answers
# --------------------------------------------------------------------------- #

def is_quizarium_night(event: Event) -> bool:
    return event.source == QUIZARIUM_SOURCE and bool((event.external_id or "").strip())


def access_until(event: Event) -> datetime:
    """Last moment the answers are shown: 14 days after the night's day."""
    night_day = datetime.combine(event.event_date.date(), datetime.min.time())
    return night_day + timedelta(days=ACCESS_DAYS + 1)


def checked_in(db: Session, user: Optional[User], event: Event) -> bool:
    """Did ``user`` play this night under their own account (check-in or QR claim)?"""
    if user is None:
        return False
    return db.query(EventPlayer.id).filter(
        EventPlayer.event_id == event.id, EventPlayer.user_id == user.id
    ).first() is not None


def access_state(db: Session, user: Optional[User], event: Event, now: Optional[datetime] = None) -> str:
    """One of the access states above; only ``OK`` may fetch from Quizarium."""
    if not feature_enabled():
        return DISABLED
    if not is_quizarium_night(event):
        return NOT_AVAILABLE
    if event.status not in (None, STATUS_PUBLISHED) or not event.results:
        return NOT_YET
    current = now or datetime.now()
    if current >= access_until(event):
        return EXPIRED
    if user is None:
        return LOGIN
    if not checked_in(db, user, event):
        return NOT_CHECKED_IN
    return OK


def days_left(event: Event, now: Optional[datetime] = None) -> int:
    """Days after today the answers stay available (0 = today is the last day)."""
    last_day = access_until(event).date() - timedelta(days=1)
    return max(0, (last_day - (now or datetime.now()).date()).days)


# --------------------------------------------------------------------------- #
# Fetching from Quizarium
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class _Failure:
    reason: str


_cache: Dict[str, Tuple[float, object]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _cached(key: str):
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        if entry[0] < time.monotonic():
            _cache.pop(key, None)
            return None
        return entry[1]


def _store(key: str, value, seconds: int) -> None:
    with _cache_lock:
        _cache[key] = (time.monotonic() + seconds, value)
        while len(_cache) > CACHE_MAX_ENTRIES:
            _cache.pop(next(iter(_cache)))


def request_headers(external_id: str, secret: str, now: Optional[float] = None) -> Dict[str, str]:
    timestamp = str(int(time.time() if now is None else now))
    message = (SIGNATURE_PURPOSE + external_id).encode("utf-8")
    return {
        "Accept": "application/json",
        "User-Agent": "LeagueLedger-NightAnswers/1",
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: compute_signature(secret, timestamp, message),
    }


def answers_url(base: str, external_id: str) -> str:
    return f"{base}/{quote(external_id, safe='')}"


def _text(value, lang: str) -> str:
    """A string, or a ``{"de": ..., "en": ...}`` pair picked by language."""
    if isinstance(value, dict):
        other = "en" if lang == "de" else "de"
        value = value.get(lang) or value.get(other) or ""
    if value is None or isinstance(value, (list, dict, bool)):
        return ""
    return str(value).strip()[:MAX_TEXT]


def _bonus(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return int(value) if float(value).is_integer() else float(value)


def parse_answers(data, lang: str = "de") -> NightAnswers:
    """Validate Quizarium's JSON and keep only what the page shows."""
    if not isinstance(data, dict) or not isinstance(data.get("rounds"), list):
        raise NightAnswersUnavailable("invalid_response")
    rounds: List[Round] = []
    for index, raw_round in enumerate(data["rounds"][:MAX_ROUNDS], start=1):
        if not isinstance(raw_round, dict):
            continue
        questions: List[Question] = []
        raw_questions = raw_round.get("questions") if isinstance(raw_round.get("questions"), list) else []
        for q_index, raw in enumerate(raw_questions[:MAX_QUESTIONS], start=1):
            if not isinstance(raw, dict):
                continue
            answer = _text(raw.get("answer"), lang)
            question = _text(raw.get("question"), lang)
            if not answer and not question:
                continue
            accepted = raw.get("accepted") if isinstance(raw.get("accepted"), list) else []
            questions.append(Question(
                number=raw.get("n") if isinstance(raw.get("n"), int) and not isinstance(raw.get("n"), bool)
                else q_index,
                question=question,
                answer=answer,
                accepted=[text for text in (_text(item, lang) for item in accepted[:MAX_ACCEPTED])
                          if text and text != answer],
                bonus=_bonus(raw.get("bonus")),
            ))
        if not questions:
            continue
        kind = raw_round.get("kind") if isinstance(raw_round.get("kind"), str) else "general"
        rounds.append(Round(number=index, title=_text(raw_round.get("title"), lang), kind=kind[:30],
                            questions=questions))
    return NightAnswers(title=_text(data.get("title"), lang), rounds=rounds)


def _fetch_raw(external_id: str):
    base, secret = configured_url(), signing_secret()
    if base is None or secret is None:
        raise NightAnswersUnavailable("not_configured")
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = client.get(answers_url(base, external_id), headers=request_headers(external_id, secret))
    except httpx.HTTPError as exc:
        logger.warning("Night answers: request failed (%s)", type(exc).__name__)
        raise NightAnswersUnavailable("network") from exc
    if response.status_code != 200:
        logger.info("Night answers: Quizarium answered %s", response.status_code)
        raise NightAnswersUnavailable(f"status_{response.status_code}")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise NightAnswersUnavailable("too_large")
    try:
        return response.json()
    except ValueError as exc:
        raise NightAnswersUnavailable("invalid_json") from exc


def fetch_night_answers(external_id: str, lang: str = "de") -> NightAnswers:
    """Questions and answers of a Quizarium night, cached in memory for 10 minutes.

    Failures are cached for 30 seconds so a broken Quizarium is not hammered.
    Raises ``NightAnswersUnavailable``.
    """
    cached = _cached(external_id)
    if cached is None:
        try:
            cached = _fetch_raw(external_id)
            _store(external_id, cached, CACHE_SECONDS)
        except NightAnswersUnavailable as exc:
            _store(external_id, _Failure(exc.reason), ERROR_CACHE_SECONDS)
            raise
    if isinstance(cached, _Failure):
        raise NightAnswersUnavailable(cached.reason)
    return parse_answers(cached, lang)
