#!/usr/bin/env python3
"""Unknown URLs must render the 404 page, not crash into a 500."""
from fastapi.testclient import TestClient

from app import main


def test_unknown_path_returns_404_page():
    response = TestClient(main.app).get("/this-page-does-not-exist?lang=en")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_404_page_is_german_by_default():
    response = TestClient(main.app).get("/this-page-does-not-exist")
    assert response.status_code == 404
    assert "Seite nicht gefunden" in response.text
