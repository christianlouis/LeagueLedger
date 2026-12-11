#!/usr/bin/env python3
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Get database connection details from environment variables with fallbacks
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "3306")
DB_NAME = os.environ.get("DB_NAME", "pubquiz_db")
DB_USER = os.environ.get("DB_USER", "pubquiz_user")
DB_PASS = os.environ.get("DB_PASS", "pubquiz_pass")

# Create database URL
SQLALCHEMY_DATABASE_URL = f"mysql+pymysql://{DB_USER}:{DB_PASS}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

# Create engine with appropriate parameters
engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    # Keep bound values (e-mails, hashes, tokens) out of error messages/Sentry.
    hide_parameters=True,
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Import Base from models to ensure we use the same instance (re-exported)
from .models import Base  # noqa: E402, F401  (must follow engine setup)

# Schema changes are made by Alembic only (migrations/, run via
# `python -m app.migrate`, issue #218). The ad-hoc ALTERs that used to live
# here were never called anymore and have been removed.

# Add the missing get_db function
def get_db():
    """Database dependency for FastAPI endpoints"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
