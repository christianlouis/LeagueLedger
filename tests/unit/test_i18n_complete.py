#!/usr/bin/env python3
"""German is the default and complete; English is one click away (#216, #120, #123)."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.i18n import _po_catalog, translate
from app.utils import mail

TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"
MSGID = re.compile(r'''\b_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')''')
FORMAL = re.compile(r"\b(Sie|Ihr|Ihre|Ihnen|Ihren|Ihrem|Ihrer|Ihres)\b")


def template_msgids():
    found = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        for match in MSGID.finditer(path.read_text(encoding="utf-8")):
            raw = match.group(1) if match.group(1) is not None else match.group(2)
            msgid = raw.replace('\\"', '"').replace("\\'", "'")
            found.setdefault(msgid, path.relative_to(TEMPLATES).as_posix())
    return found


def test_every_template_msgid_has_a_german_translation():
    catalog = _po_catalog("de")
    msgids = template_msgids()
    assert len(msgids) > 500  # sanity: the grep really finds the template strings
    missing = sorted(f"{where}: {msgid!r}" for msgid, where in msgids.items() if not catalog.get(msgid))
    assert not missing, "Missing German translations:\n" + "\n".join(missing)


def test_german_template_texts_use_du_not_sie():
    catalog = _po_catalog("de")
    # "Sie" as "it/she" (die Liga) is fine; addressing the reader formally is not.
    allowed = {"Archive this league? It will be hidden from league selection; all data is kept."}
    formal = sorted(
        msgid for msgid in template_msgids()
        if msgid not in allowed and FORMAL.search(catalog.get(msgid, ""))
    )
    assert not formal, formal


def test_placeholders_survive_translation():
    catalog = _po_catalog("de")
    for msgid, text in catalog.items():
        assert sorted(re.findall(r"%\(\w+\)s", msgid)) == sorted(re.findall(r"%\(\w+\)s", text)), msgid


@pytest.fixture()
def client():
    return TestClient(main.app)


def test_html_lang_defaults_to_german(client):
    page = client.get("/about")
    assert page.status_code == 200
    assert '<html lang="de">' in page.text
    assert "Über LeagueLedger" in page.text


def test_html_lang_follows_lang_parameter(client):
    page = client.get("/about?lang=en")
    assert '<html lang="en">' in page.text
    assert "About LeagueLedger" in page.text


def test_language_choice_persists_in_session(client):
    client.get("/about?lang=en")
    page = client.get("/auth/login")
    assert '<html lang="en">' in page.text
    assert "Forgot Password?" in page.text
    # ... and switching back sticks as well
    client.get("/about?lang=de")
    page = client.get("/auth/login")
    assert '<html lang="de">' in page.text
    assert "Passwort vergessen?" in page.text


def test_unsupported_language_is_not_stored(client):
    client.get("/about?lang=fr")
    assert '<html lang="de">' in client.get("/about").text


def test_footer_offers_language_switch(client):
    page = client.get("/about").text
    assert "lang=en" in page and "English" in page


def test_login_page_is_german_by_default(client):
    page = client.get("/auth/login").text
    assert "Passwort vergessen?" in page
    assert "Forgot Password?" not in page


def test_error_messages_are_translated(client):
    page = client.get("/auth/login?error=Username+already+taken").text
    assert "Der Benutzername ist schon vergeben" in page


@pytest.mark.parametrize("template, context", [
    ("email/welcome.html", {"username": "Ada", "base_url": "https://x"}),
    ("email/email_verification.html", {"username": "Ada", "verification_link": "https://x/v"}),
    ("email/password_reset.html", {"username": "Ada", "reset_url": "https://x/r", "token": "t"}),
    ("email/join_request_response.html", {"username": "Ada", "team_name": "Quizzly Bears",
                                          "is_approved": True, "base_url": "https://x"}),
    ("email/team_join_request.html", {"captain_name": "Cap", "requester_name": "Ada", "team_name": "T",
                                      "message": "Hi", "approve_url": "a", "deny_url": "d"}),
])
def test_mails_render_in_german_by_default_and_english_on_request(template, context):
    german = mail.render_mail(template, **context)
    english = mail.render_mail(template, "en", **context)
    assert german != english
    assert "LeagueLedger" in german
    assert not FORMAL.search(mail.html_to_plain_text(german))


def test_mail_subjects_are_translated():
    assert translate("Welcome to LeagueLedger!", "de") == "Willkommen bei LeagueLedger!"
    assert translate("Welcome to LeagueLedger!", "en") == "Welcome to LeagueLedger!"


@pytest.mark.parametrize("lang", ["de", "en"])
def test_catalogs_have_no_merge_conflict_markers(lang):
    # babel skips such lines with only a warning, so a bad merge would ship silently.
    po = Path(__file__).resolve().parents[2] / "app" / "i18n" / "locales" / lang / "LC_MESSAGES" / "messages.po"
    markers = [
        n for n, line in enumerate(po.read_text(encoding="utf-8").splitlines(), 1)
        if line.startswith(("<<<<<<< ", ">>>>>>> ")) or line == "======="
    ]
    assert not markers, f"merge conflict markers in {lang}/messages.po on lines {markers}"


@pytest.mark.parametrize("path", ["/contact", "/privacy", "/terms"])
def test_legal_pages_speak_du(client, path):
    page = client.get(path)
    assert page.status_code == 200
    assert not FORMAL.search(page.text.split("<main", 1)[-1]), path


def test_contact_page_is_translated(client):
    assert "Wir freuen uns, von Dir zu hören" in client.get("/contact").text
    assert "We look forward to hearing from you" in client.get("/contact?lang=en").text
