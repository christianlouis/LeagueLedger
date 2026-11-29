from starlette.requests import Request

from app.views.auth import oauth_redirect_uri


def _request(scheme="http", host="app.leagueledger.net"):
    return Request({
        "type": "http", "scheme": scheme, "server": (host, 80), "path": "/auth/oauth-login/authentik",
        "headers": [(b"host", host.encode())], "query_string": b"", "root_path": "",
    })


def test_configured_public_base_url_wins_behind_tls_proxy(monkeypatch):
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "https://app.leagueledger.net/")
    assert oauth_redirect_uri(_request(), "authentik") == "https://app.leagueledger.net/auth/oauth-callback/authentik"


def test_request_url_is_used_without_configuration(monkeypatch):
    monkeypatch.delenv("LEAGUELEDGER_BASE_URL", raising=False)
    assert oauth_redirect_uri(_request(host="localhost:8000"), "authentik") == "http://localhost:8000/auth/oauth-callback/authentik"
