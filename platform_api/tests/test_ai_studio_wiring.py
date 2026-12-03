"""AI Studio dependency wiring tests.

The production app resolves AI Studio repositories through
``platform_api.dependencies``. A constructor drift in that wiring only shows up
as a 500 at request time (the router tests override the dependency), so assert
the concrete repository binds the live pool here.
"""

from __future__ import annotations

from platform_api import dependencies
from platform_api.ai.studio.repository import AiStudioRepository


def test_ai_studio_repository_binds_live_pool(monkeypatch):
    pool = object()
    monkeypatch.setattr(dependencies, "get_db_pool", lambda: pool)

    repo = dependencies.get_ai_studio_repo()

    assert isinstance(repo, AiStudioRepository)
    assert repo._db is pool
