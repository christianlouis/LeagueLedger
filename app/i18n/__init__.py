import gettext
import os
from fastapi import Request
from babel.support import Translations
from functools import lru_cache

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

def get_locale_from_request(request: Request) -> str:
    """
    Determine the best language based on:
    1. URL parameter (e.g., '?lang=de')
    2. User session
    3. Accept-Language header
    4. Default language
    """
    # Check URL parameter
    lang_param = request.query_params.get('lang')
    if lang_param:
        return lang_param
        
    # Check session
    session = request.session.get('language')
    if session:
        return session
    
    # Check Accept-Language header
    accept_language = request.headers.get('accept-language', '')
    if accept_language:
        for lang in accept_language.split(','):
            lang_code = lang.split(';')[0].strip().lower()
            lang_code = lang_code.split('-')[0]  # Convert 'en-US' to 'en'
            return lang_code
    
    return DEFAULT_LANGUAGE


SUPPORTED_LANGUAGES = ('de', 'en')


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
