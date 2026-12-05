#!/usr/bin/env python3
"""Probes for Kubernetes (#217).

* ``GET /livez``  - the process answers; no database access (liveness).
* ``GET /healthz`` - the database answers ``SELECT 1`` and startup (migrations)
  has finished (readiness). 503 otherwise, so no traffic reaches a pod that is
  still migrating and the old pod keeps serving during a rollout.

Both are anonymous, uncached and reveal nothing beyond ok/fail.
"""
from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .. import db as db_module

router = APIRouter()

NO_CACHE = {"Cache-Control": "no-store"}
_state = {"ready": False}


def mark_ready(value: bool = True) -> None:
    """Called by the startup hook once the database is migrated."""
    _state["ready"] = value


def _database_ok() -> bool:
    try:
        with db_module.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@router.get("/livez", include_in_schema=False)
async def livez():
    return JSONResponse({"status": "ok"}, headers=NO_CACHE)


@router.get("/healthz", include_in_schema=False)
async def healthz():
    if not _state["ready"]:
        return JSONResponse({"status": "starting"}, status_code=503, headers=NO_CACHE)
    if not await run_in_threadpool(_database_ok):
        return JSONResponse({"status": "database_unavailable"}, status_code=503, headers=NO_CACHE)
    return JSONResponse({"status": "ok"}, headers=NO_CACHE)
