import os

# The app refuses to start in production without a strong SECRET_KEY.
# Unit tests run in "test" mode with a fixed key so session cookies can be forged.
os.environ.setdefault("LEAGUELEDGER_ENV", "test")
os.environ.setdefault("SECRET_KEY", "unit-test-secret-key-0123456789abcdef-xyz")
os.environ.setdefault("LEAGUELEDGER_BASE_URL", "http://testserver")
