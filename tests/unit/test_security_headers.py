"""Content-Security-Policy and the removal of third-party/CDN assets (H8)."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main
from app.models import Base
from app.security_headers import build_csp
from app.views import public

APP_DIR = Path(__file__).resolve().parents[2] / "app"
TEMPLATES = APP_DIR / "templates"
# Mail templates are rendered into e-mails, never served as pages.
PAGE_TEMPLATES = [p for p in TEMPLATES.rglob("*.html") if "email" not in p.parts]


@pytest.fixture()
def client():
    # No context manager: skip the startup hook that would dial MySQL.
    return TestClient(main.app, follow_redirects=False)


def _directives(header: str) -> dict:
    return {part.split()[0]: part.split()[1:] for part in header.split("; ")}


def test_pages_get_strict_csp_with_nonce_matching_the_html(client):
    response = client.get("/auth/login")
    assert response.status_code == 200
    csp = _directives(response.headers["content-security-policy"])
    nonce = re.search(r"'nonce-([^']+)'", " ".join(csp["script-src"])).group(1)
    assert csp["default-src"] == ["'self'"]
    assert csp["script-src"] == ["'self'", f"'nonce-{nonce}'"]
    assert "'unsafe-inline'" not in csp["script-src"] + csp["style-src"]
    assert "'unsafe-eval'" not in csp["script-src"]
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["form-action"] == ["'self'"]
    assert csp["connect-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    # Every inline script on the page carries this request's nonce.
    for tag in re.findall(r"<script\b[^>]*>", response.text):
        assert "src=" in tag or f'nonce="{nonce}"' in tag, tag


def test_nonce_changes_per_request(client):
    first = client.get("/auth/login").headers["content-security-policy"]
    second = client.get("/auth/login").headers["content-security-policy"]
    assert first != second


def test_only_embed_routes_may_be_framed(client):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[public.get_db] = override_get_db
    try:
        response = client.get("/embed/leagues/does-not-exist")
    finally:
        main.app.dependency_overrides.clear()
        engine.dispose()
    assert response.status_code == 404
    assert _directives(response.headers["content-security-policy"])["frame-ancestors"] == ["*"]
    assert "x-frame-options" not in response.headers
    assert "'none'" in client.get("/livez").headers["content-security-policy"]


def test_build_csp_frameable_switch():
    assert "frame-ancestors *" in build_csp("n", frameable=True)
    assert "frame-ancestors 'none'" in build_csp("n", frameable=False)


@pytest.mark.parametrize("path", PAGE_TEMPLATES, ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_templates_load_no_third_party_assets_and_no_inline_handlers(path):
    html = path.read_text()
    assert not re.search(r"<(script|link)\b[^>]*\b(src|href)=\"(https?:)?//", html), "third-party asset"
    assert not re.search(r"\son[a-z]+=\"", html), "inline event handler (blocked by CSP)"
    for tag in re.findall(r"<(?:script|style)\b[^>]*>", html):
        assert "src=" in tag or 'nonce="{{ csp_nonce() }}"' in tag, tag


def test_vendored_assets_exist():
    base = (TEMPLATES / "base.html").read_text()
    for ref in re.findall(r"path='([^']+)'", base):
        assert (APP_DIR / "static" / ref).is_file(), ref
    for ref in ("vendor/html5-qrcode/2.3.8/html5-qrcode.min.js", "vendor/chart.js/4.6.3/chart.umd.min.js"):
        assert (APP_DIR / "static" / ref).is_file(), ref
