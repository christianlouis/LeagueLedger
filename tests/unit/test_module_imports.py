"""Import smoke test.

Several modules depend on a fragile import order (for example
app/views/teams/actions.py imports ``get_db`` from routes.py while routes.py is
still being imported). Import sorting by Ruff can break this without any other
test noticing, so every module listed here must import cleanly.

Modules that contact the OIDC provider at import time (app.main,
app.views.auth, app.views.setup) are left out on purpose.
"""

import importlib

import pytest

MODULES = [
    "app.auth.middleware",
    "app.auth.permissions",
    "app.auth.utils",
    "app.db",
    "app.league_context",
    "app.models",
    "app.monitoring",
    "app.schemas",
    "app.templates_config",
    "app.utils.auth",
    "app.utils.mail",
    "app.views.admin",
    "app.views.convenience",
    "app.views.dashboard",
    "app.views.leaderboard",
    "app.views.pages",
    "app.views.qr",
    "app.views.redeem",
    "app.views.static",
    "app.views.teams",
    "app.views.teams.actions",
    "app.views.teams.routes",
    "app.views.teams.utils",
    "app.views.teams.views",
]


@pytest.mark.parametrize("module_name", MODULES)
def test_module_imports(module_name):
    assert importlib.import_module(module_name) is not None


def test_teams_router_has_join_routes():
    from app.views.teams import router

    paths = {route.path for route in router.routes}
    assert "/{team_id}/join" in paths
