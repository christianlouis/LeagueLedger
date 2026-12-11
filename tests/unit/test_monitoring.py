"""Tests for the optional Sentry setup in app/monitoring.py."""

import sentry_sdk

from app import monitoring


def _forbid_init(*args, **kwargs):
    raise AssertionError("sentry_sdk.init must not be called without SENTRY_DSN")


def test_init_is_noop_without_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.setattr(sentry_sdk, "init", _forbid_init)
    assert monitoring.init_sentry() is False


def test_init_is_noop_with_blank_dsn(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "   ")
    monkeypatch.setattr(sentry_sdk, "init", _forbid_init)
    assert monitoring.init_sentry() is False


def _capture_init(monkeypatch):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: calls.append(kwargs))
    return calls


def test_init_with_dsn_uses_privacy_defaults(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    monkeypatch.delenv("SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)
    monkeypatch.setenv("LEAGUELEDGER_ENV", "Staging")
    calls = _capture_init(monkeypatch)

    assert monitoring.init_sentry() is True
    assert len(calls) == 1
    kwargs = calls[0]
    assert kwargs["dsn"] == "https://public@example.invalid/1"
    assert kwargs["environment"] == "staging"
    assert kwargs["traces_sample_rate"] == 0.0
    assert kwargs["send_default_pii"] is False
    assert kwargs["max_request_body_size"] == "never"
    assert kwargs["include_local_variables"] is False
    assert kwargs["before_send"] is monitoring.scrub_event
    assert kwargs["before_send_transaction"] is monitoring.scrub_event


def test_environment_defaults_to_production(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    monkeypatch.delenv("SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("LEAGUELEDGER_ENV", raising=False)
    calls = _capture_init(monkeypatch)
    monitoring.init_sentry()
    assert calls[0]["environment"] == "production"


def test_explicit_environment_and_sample_rate(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "prod-eu")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "0.25")
    calls = _capture_init(monkeypatch)
    monitoring.init_sentry()
    assert calls[0]["environment"] == "prod-eu"
    assert calls[0]["traces_sample_rate"] == 0.25


def test_invalid_or_out_of_range_sample_rate(monkeypatch):
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "lots")
    assert monitoring._traces_sample_rate() == 0.0
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "5")
    assert monitoring._traces_sample_rate() == 1.0
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "-1")
    assert monitoring._traces_sample_rate() == 0.0


def test_scrub_event_removes_cookies_bodies_and_credentials():
    event = {
        "request": {
            "url": "https://app.leagueledger.net/auth/login",
            "method": "POST",
            "cookies": {"session": "secret-session"},
            "data": {"password": "hunter2"},
            "query_string": "token=abc",
            "headers": {
                "Authorization": "Bearer abc",
                "Cookie": "session=secret-session",
                "X-Api-Key": "k",
                "User-Agent": "pytest",
            },
        },
        "user": {"id": "42", "email": "a@example.com", "ip_address": "1.2.3.4"},
    }
    scrubbed = monitoring.scrub_event(event, {})
    request = scrubbed["request"]
    assert "cookies" not in request
    assert "data" not in request
    assert "query_string" not in request
    assert request["headers"]["Authorization"] == monitoring.REDACTED
    assert request["headers"]["Cookie"] == monitoring.REDACTED
    assert request["headers"]["X-Api-Key"] == monitoring.REDACTED
    assert request["headers"]["User-Agent"] == "pytest"
    assert request["url"] == "https://app.leagueledger.net/auth/login"
    assert scrubbed["user"] == {"id": "42"}
    assert "secret-session" not in repr(scrubbed)
    assert "hunter2" not in repr(scrubbed)


def test_scrub_event_drops_frame_variables():
    event = {
        "exception": {
            "values": [
                {
                    "type": "RuntimeError",
                    "stacktrace": {
                        "frames": [
                            {"function": "handler", "vars": {"scope": "{'headers': [(b'cookie', b'x')]}"}},
                            {"function": "inner"},
                        ]
                    },
                }
            ]
        },
        "threads": {"values": [{"stacktrace": {"frames": [{"vars": {"password": "hunter2"}}]}}]},
    }
    scrubbed = monitoring.scrub_event(event, {})
    frames = scrubbed["exception"]["values"][0]["stacktrace"]["frames"]
    assert all("vars" not in frame for frame in frames)
    assert frames[0]["function"] == "handler"
    assert "hunter2" not in repr(scrubbed)


def test_scrub_event_without_request():
    event = {"message": "boom"}
    assert monitoring.scrub_event(event, None) == {"message": "boom"}


def test_scrub_redacts_token_urls_sql_params_and_log_breadcrumbs():
    from app.monitoring import scrub_event

    event = {
        "request": {"url": "https://app.leagueledger.net/redeem/SECRETCODE?x=1", "headers": {"Referer": "https://x/reset-password?token=abc"}},
        "transaction": "/teams/approve-request/TOKEN123",
        "exception": {"values": [{"value": "(pymysql.err.IntegrityError) dup [SQL: INSERT INTO users (email) VALUES (%s)] [parameters: ('a@b.de',)]\n(Background on this error at: https://sqlalche.me/e/20/gkpj)"}]},
        "breadcrumbs": {"values": [{"category": "logging", "message": "Login rate limit hit for 'a@b.de'"}, {"category": "http", "message": "GET /"}]},
    }
    out = scrub_event(event)
    assert "SECRETCODE" not in out["request"]["url"] and "x=1" not in out["request"]["url"]
    assert out["request"]["headers"]["Referer"] == "[Filtered]"
    assert "TOKEN123" not in out["transaction"]
    assert "a@b.de" not in out["exception"]["values"][0]["value"]
    assert "INSERT INTO users" in out["exception"]["values"][0]["value"]
    assert [b["category"] for b in out["breadcrumbs"]["values"]] == ["http"]
