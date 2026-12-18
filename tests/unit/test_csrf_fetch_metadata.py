"""OriginCheckMiddleware: Origin: null after a no-referrer page (invite links on Android Chrome)."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.csrf import OriginCheckMiddleware


def _client() -> TestClient:
    app = FastAPI()

    @app.post("/invite/abc")
    async def accept():
        return {"ok": True}

    app.add_middleware(OriginCheckMiddleware, trusted_origins=())
    client = TestClient(app, base_url="https://app.example.com")
    client.cookies.set("session", "x")
    return client


def test_origin_null_same_origin_fetch_metadata_is_allowed():
    response = _client().post("/invite/abc", headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200


def test_origin_null_without_fetch_metadata_is_blocked():
    assert _client().post("/invite/abc", headers={"Origin": "null"}).status_code == 403


def test_cross_site_fetch_metadata_is_blocked():
    for site in ("cross-site", "same-site", "none"):
        response = _client().post("/invite/abc", headers={"Origin": "null", "Sec-Fetch-Site": site})
        assert response.status_code == 403, site


def test_foreign_origin_is_blocked_even_with_same_origin_metadata():
    # A real browser never sends this pair; a mismatching explicit Origin still wins.
    response = _client().post("/invite/abc", headers={"Origin": "https://evil.example",
                                                      "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 403


def test_same_origin_post_is_allowed():
    assert _client().post("/invite/abc", headers={"Origin": "https://app.example.com"}).status_code == 200
