import pytest

from app import security_config
from app.security_config import (
    InsecureConfigurationError,
    get_allowed_origins,
    load_secret_key,
    safe_next_url,
    sign_value,
    verify_signature,
)


@pytest.mark.parametrize(
    "key",
    ["", "a-very-secure-secret-key-for-development", "CHANGE_THIS_TO_A_STRONG_SECRET_KEY_IN_PRODUCTION", "short"],
)
def test_production_refuses_missing_or_weak_secret_key(monkeypatch, key):
    monkeypatch.setenv("LEAGUELEDGER_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", key)
    with pytest.raises(InsecureConfigurationError):
        load_secret_key()


def test_unset_environment_counts_as_production(monkeypatch):
    monkeypatch.delenv("LEAGUELEDGER_ENV", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    assert security_config.is_production()
    with pytest.raises(InsecureConfigurationError):
        load_secret_key()


def test_production_accepts_strong_key(monkeypatch):
    monkeypatch.setenv("LEAGUELEDGER_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "x" * 48)
    assert load_secret_key() == "x" * 48


def test_development_generates_random_key_instead_of_hardcoded(monkeypatch):
    monkeypatch.setenv("LEAGUELEDGER_ENV", "development")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    first, second = load_secret_key(), load_secret_key()
    assert first != second
    assert first not in security_config.KNOWN_PLACEHOLDER_KEYS
    assert len(first) >= 32


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "/dashboard"),
        ("", "/dashboard"),
        ("/teams/3", "/teams/3"),
        ("/setup?x=1", "/setup?x=1"),
        ("https://evil.example/login", "/dashboard"),
        ("//evil.example", "/dashboard"),
        ("/\\evil.example", "/dashboard"),
        ("\\\\evil.example", "/dashboard"),
        ("javascript:alert(1)", "/dashboard"),
        ("/foo\r\nLocation: https://evil", "/dashboard"),
        ("dashboard", "/dashboard"),
    ],
)
def test_safe_next_url(value, expected):
    assert safe_next_url(value) == expected


def test_allowed_origins_never_contains_wildcard(monkeypatch):
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "https://rover.example/")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "*, https://kaufdeinquiz.example ,not-a-url")
    assert get_allowed_origins() == ["https://rover.example", "https://kaufdeinquiz.example"]


def test_signatures_are_bound_to_purpose_and_value():
    sig = sign_value("k" * 40, "purpose", "7")
    assert verify_signature("k" * 40, "purpose", "7", sig)
    assert not verify_signature("k" * 40, "purpose", "8", sig)
    assert not verify_signature("k" * 40, "other", "7", sig)
    assert not verify_signature("j" * 40, "purpose", "7", sig)
    assert not verify_signature("k" * 40, "purpose", "7", "")
