"""The public catalog is cached and reuses one storage client per request."""

from __future__ import annotations

import pytest

from platform_api.services.streaming_catalog_service import (
    StreamingCatalogService,
    reset_streaming_catalog_cache,
)


class _StubRepo:
    def __init__(self) -> None:
        self.tracks = 0
        self.albums = 0
        self.genres = 0

    async def list_recent_published_tracks(self, limit: int = 12):
        self.tracks += 1
        return []

    async def list_published_albums(self, limit: int = 12, offset: int = 0):
        self.albums += 1
        return []

    async def count_published_albums(self) -> int:
        return 0

    async def list_genres(self):
        self.genres += 1
        return []


@pytest.fixture(autouse=True)
def _clear_cache():
    reset_streaming_catalog_cache()
    yield
    reset_streaming_catalog_cache()


async def test_home_is_built_once_within_the_ttl() -> None:
    service = StreamingCatalogService(pool=None)
    repo = _StubRepo()
    service._repo = repo

    first = await service.get_home()
    second = await service.get_home()

    assert first == {"recent_tracks": [], "albums": []}
    assert second == first
    assert repo.tracks == 1
    assert repo.albums == 1


async def test_reset_forces_a_rebuild() -> None:
    service = StreamingCatalogService(pool=None)
    repo = _StubRepo()
    service._repo = repo

    await service.get_home()
    reset_streaming_catalog_cache()
    await service.get_home()
    assert repo.tracks == 2


async def test_album_pages_are_cached_per_window() -> None:
    service = StreamingCatalogService(pool=None)
    repo = _StubRepo()
    service._repo = repo

    await service.list_albums(limit=10, offset=0)
    await service.list_albums(limit=10, offset=0)
    await service.list_albums(limit=20, offset=0)

    assert repo.albums == 2


async def test_genres_are_cached() -> None:
    service = StreamingCatalogService(pool=None)
    repo = _StubRepo()
    service._repo = repo

    assert await service.list_genres() == []
    await service.list_genres()
    assert repo.genres == 1


async def test_storage_config_is_resolved_once_per_request(monkeypatch: pytest.MonkeyPatch) -> None:
    import platform_api.services.streaming_catalog_service as module

    calls = []

    class _Config:
        configured = False

    async def fake_resolve(_pool):
        calls.append(1)
        return _Config()

    monkeypatch.setattr(module, "resolve_streaming_storage_config", fake_resolve)

    service = StreamingCatalogService(pool=None)
    assert await service._cover_url("a.png") is None
    assert await service._cover_url("b.png") is None
    assert await service._cover_url(None) is None
    assert len(calls) == 1


async def test_startup_warm_is_non_fatal() -> None:
    from platform_api.main import _warm_public_catalog

    class _BrokenPool:
        async def fetch(self, *args, **kwargs):
            raise RuntimeError("database is down")

    # A warm-up must never take the API down with it.
    await _warm_public_catalog(_BrokenPool(), delay=0)
