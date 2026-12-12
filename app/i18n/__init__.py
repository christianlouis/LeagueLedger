import gettext
import os
from fastapi import Request
from babel.support import Translations
from functools import lru_cache
from typing import Optional

DEFAULT_LANGUAGE = 'de'  # Default is German

# Path to translations
LOCALE_DIR = os.path.join(os.path.dirname(__file__), 'locales')

@lru_cache(maxsize=None)
def get_translation(lang_code: str) -> gettext.NullTranslations:
    """
    Load and cache translations for the given language
    """
    translations = gettext.translation(
        'messages', 
        localedir=LOCALE_DIR, 
        languages=[lang_code], 
        fallback=True
    )
    return translations

SUPPORTED_LANGUAGES = ('de', 'en')
# Browser asks for neither German nor English: English suits international players best.
FALLBACK_LANGUAGE = 'en'
# Session key of the explicit choice (``?lang=``, profile, login).
SESSION_LANGUAGE_KEY = 'language'
# Longest Accept-Language header we bother to parse.
_ACCEPT_LANGUAGE_MAX = 500


def supported_language(lang_code) -> Optional[str]:
    """``'en-US'`` -> ``'en'``; ``None`` for anything we do not offer."""
    if not isinstance(lang_code, str):
        return None
    code = lang_code.split('-')[0].split('_')[0].strip().lower()
    return code if code in SUPPORTED_LANGUAGES else None


def parse_accept_language(header: Optional[str]) -> Optional[str]:
    """Best supported language for an Accept-Language header (RFC 9110 q-values).

    ``None`` without a usable header (caller decides the default). Languages
    with ``q=0`` are excluded; ``*`` stands for any language not excluded.
    If the browser prefers neither German nor English, English is returned.
    """
    if not header or not header.strip():
        return None
    weighted = []
    for position, part in enumerate(header[:_ACCEPT_LANGUAGE_MAX].split(',')):
        tag, *params = [piece.strip() for piece in part.split(';')]
        if not tag:
            continue
        quality = 1.0
        for param in params:
            name, _, value = param.partition('=')
            if name.strip().lower() == 'q':
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
                if not 0.0 <= quality <= 1.0:
                    quality = 0.0
        weighted.append((quality, position, tag.lower()))
    if not weighted:
        return None
    excluded = {supported_language(tag) for quality, _, tag in weighted if quality <= 0} - {None}
    for quality, _, tag in sorted(weighted, key=lambda item: (-item[0], item[1])):
        if quality <= 0:
            break
        if tag == '*':
            for code in (DEFAULT_LANGUAGE, FALLBACK_LANGUAGE):
                if code not in excluded:
                    return code
            continue
        code = supported_language(tag)
        if code and code not in excluded:
            return code
    return FALLBACK_LANGUAGE


def user_language(user) -> Optional[str]:
    """The stored preference of a (logged-in) user, if any."""
    return supported_language(getattr(user, 'language', None))


def get_locale_from_request(request: Request) -> str:
    """
    Determine the UI language:
    1. URL parameter (``?lang=en``) - the explicit switch
    2. Session (the explicit choice, also set from the profile on login)
    3. The logged-in user's stored preference
    4. On a pub's own pages: the pub's lead language (``request.state.lead_language``)
    5. Accept-Language header (q-values; English if it names neither language)
    6. Default language (no header at all)
    """
    lang = supported_language(request.query_params.get('lang'))
    if lang:
        return lang
    try:
        lang = supported_language(request.session.get(SESSION_LANGUAGE_KEY))
    except (AssertionError, AttributeError):  # no SessionMiddleware
        lang = None
    if lang:
        return lang
    lang = user_language(getattr(request, 'scope', {}).get('user'))
    if lang:
        return lang
    # A pub's own pages: the pub's lead language before the browser's (quizarium#184).
    lang = supported_language(getattr(getattr(request, 'state', None), 'lead_language', None))
    if lang:
        return lang
    return parse_accept_language(request.headers.get('accept-language')) or DEFAULT_LANGUAGE


def normalize_language(lang_code: str) -> str:
    """Map any requested language (e.g. 'en-US', 'fr') onto a supported one."""
    code = (lang_code or '').split('-')[0].split('_')[0].strip().lower()
    return code if code in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


@lru_cache(maxsize=None)
def _po_catalog(lang_code: str) -> dict:
    """Read the .po catalog directly so no compiled .mo files are needed."""
    from babel.messages.pofile import read_po

    path = os.path.join(LOCALE_DIR, lang_code, 'LC_MESSAGES', 'messages.po')
    if not os.path.exists(path):
        return {}
    with open(path, 'rb') as handle:
        catalog = read_po(handle, locale=lang_code)
    return {
        message.id: message.string
        for message in catalog
        if message.id and isinstance(message.id, str) and message.string
    }


def translate(message: str, lang_code: str) -> str:
    """Translate ``message`` into ``lang_code``; falls back to the msgid."""
    return _po_catalog(normalize_language(lang_code)).get(message, message)


def request_language(request) -> str:
    try:
        return normalize_language(get_locale_from_request(request))
    except Exception:
        return DEFAULT_LANGUAGE


def mail_language(recipient=None, request=None) -> str:
    """Language for a mail: the recipient's stored preference, else the
    language of the request that triggers it, else German."""
    return user_language(recipient) or (request_language(request) if request is not None else DEFAULT_LANGUAGE)
