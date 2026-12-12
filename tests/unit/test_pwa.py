#!/usr/bin/env python3
"""Installable web app (#181): manifest, service worker, offline pages, scanner."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.views import pwa

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def client():
    return TestClient(main.app)


def test_manifest_is_installable_and_localised(client):
    response = client.get("/manifest.webmanifest", headers={"Accept-Language": "de"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    data = response.json()
    assert data["name"] == "LeagueLedger" and data["display"] == "standalone"
    assert data["start_url"].startswith("/") and data["scope"] == "/"
    sizes = {(icon["sizes"], icon["purpose"]) for icon in data["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert data["lang"] == "de" and data["description"].startswith("Deine")
    english = client.get("/manifest.webmanifest?lang=en").json()
    assert english["lang"] == "en" and english["shortcuts"][0]["name"] == "Scan QR Code"
    assert "Accept-Language" in response.headers["vary"]


def test_service_worker_is_served_from_root_with_versioned_precache(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["service-worker-allowed"] == "/"
    assert response.headers["cache-control"] == "no-cache"
    body = response.text
    assert "__SW_VERSION__" not in body and "__PRECACHE_STATIC__" not in body
    assert '"/offline"' in body and '"/offline/scan"' in body
    assert "/static/js/pwa.js?v=" in body and "/static/js/qr-scan.js?v=" in body
    # Every precached asset exists, so the install does not quietly miss files.
    for path in pwa.PRECACHE_STATIC:
        assert (pwa.STATIC_DIR / path).is_file(), path


def test_service_worker_never_caches_personal_pages():
    source = (ROOT / "app" / "static" / "js" / "sw.js").read_text(encoding="utf-8")
    assert "credentials: 'omit'" in source  # offline pages fetched without the session
    assert "/static/uploads/" in source  # profile pictures stay out of the cache
    assert "request.method !== 'GET'" in source


def test_offline_pages_render_without_user(client):
    page = client.get("/offline")
    assert page.status_code == 200 and "Keine Verbindung" in page.text
    scan = client.get("/offline/scan")
    assert scan.status_code == 200 and 'id="qr-reader"' in scan.text
    assert "js/qr-scan.js" in scan.text


def test_base_layout_links_manifest_and_pwa_script(client):
    page = client.get("/about")
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page.text
    assert 'name="theme-color"' in page.text
    assert "js/pwa.js" in page.text and 'id="pwa-offline-banner"' in page.text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_scanner_only_follows_own_links():
    script = (ROOT / "app" / "static" / "js" / "qr-scan.js").read_text(encoding="utf-8")
    harness = """
const window = { location: { origin: 'https://app.leagueledger.net' } };
const document = { addEventListener() {} };
""" + script + """
const t = window.LLTargetPath;
const cases = {
  'https://app.leagueledger.net/redeem/abc_DEF-123': '/redeem/abc_DEF-123',
  'https://rover.leagueledger.net/redeem/abc_DEF-123/': '/redeem/abc_DEF-123',
  'abc_DEF-1234': '/redeem/abc_DEF-1234',
  'https://app.leagueledger.net/checkin/rover?venue=Irish%20Rover&sig=xyz': '/checkin/rover?venue=Irish%20Rover&sig=xyz',
  'https://evil.example/redeem/abc': null,
  'http://app.leagueledger.net.evil.example/redeem/abc': null,
  'javascript:alert(1)': null,
  'https://app.leagueledger.net/admin': null,
  'https://app.leagueledger.net/redeem/scan': null,
};
const out = {};
for (const [input, expected] of Object.entries(cases)) out[input] = [t(input), expected];
console.log(JSON.stringify(out));
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    for value, (got, expected) in json.loads(result.stdout).items():
        assert got == expected, value
