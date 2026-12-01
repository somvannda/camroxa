"""Deleting catalog tracks/albums must remove their B2 objects.

``DELETE FROM stream_tracks`` and the album FK cascade previously left the MP3,
packages, encrypted original and HLS segments in the bucket forever (an object
delete only writes a delete marker, and non-current versions are billable).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from platform_api.services.streaming_catalog_service import StreamingCatalogService


def _service(*, storage=True) -> StreamingCatalogService:
    service = StreamingCatalogService(AsyncMock())
    service._repo = MagicMock()
    service._storage_resolved = True
    service._storage = (
        SimpleNamespace(
            delete_versions_under=AsyncMock(return_value={"versions": 2, "markers": 0})
        )
        if storage
        else None
    )
    return service


def _track_row(track_id, slug: str) -> dict:
    return {
        "id": track_id,
        "storage_key": f"u/al/{slug}-ok.mp3",
        "packaged_storage_key": f"u/al/{slug}-ok.cxa",
        "packaged_storage_key_b": f"u/al/{slug}-ok.b.cxa",
        "encrypted_original_storage_key": f"u/al/{slug}-ok.cxo",
        "hls_storage_prefix": f"u/al/{slug}-ok.cxa.hls",
    }


async def test_delete_track_purges_objects_and_every_version() -> None:
    service = _service()
    track_id = uuid4()
    row = _track_row(track_id, "song")
    service._repo.get_track_storage_keys = AsyncMock(return_value=row)
    service._repo.storage_keys_referenced_outside = AsyncMock(return_value=False)
    service._repo.delete_track = AsyncMock(return_value=True)

    assert await service.delete_track(track_id) is True

    assert service._storage.delete_versions_under.await_count == 1
    args, kwargs = service._storage.delete_versions_under.await_args
    assert args[0] == "u/al/song-ok"
    match = kwargs["match"]
    assert match("u/al/song-ok.mp3")
    assert match("u/al/song-ok.b.cxa")
    assert match("u/al/song-ok.cxa.hls/seg000.ts")
    assert not match("u/al/song-oktober.mp3")


async def test_delete_track_skips_purge_when_key_still_referenced() -> None:
    service = _service()
    track_id = uuid4()
    service._repo.get_track_storage_keys = AsyncMock(
        return_value=_track_row(track_id, "song")
    )
    service._repo.storage_keys_referenced_outside = AsyncMock(return_value=True)
    service._repo.delete_track = AsyncMock(return_value=True)

    assert await service.delete_track(track_id) is True
    service._storage.delete_versions_under.assert_not_awaited()


async def test_delete_album_purges_every_track() -> None:
    service = _service()
    album_id = uuid4()
    rows = [
        _track_row(uuid4(), "first"),
        _track_row(uuid4(), "second"),
    ]
    service._repo.list_album_track_storage_keys = AsyncMock(return_value=rows)
    service._repo.storage_keys_referenced_outside = AsyncMock(return_value=False)
    service._repo.delete_album = AsyncMock(return_value=True)

    assert await service.delete_album(album_id) is True

    prefixes = [
        call.args[0] for call in service._storage.delete_versions_under.await_args_list
    ]
    assert set(prefixes) == {"u/al/first-ok", "u/al/second-ok"}


async def test_delete_track_without_storage_still_deletes_row() -> None:
    service = _service(storage=False)
    track_id = uuid4()
    service._repo.get_track_storage_keys = AsyncMock(
        return_value=_track_row(track_id, "song")
    )
    service._repo.storage_keys_referenced_outside = AsyncMock(return_value=False)
    service._repo.delete_track = AsyncMock(return_value=True)

    assert await service.delete_track(track_id) is True
    service._repo.delete_track.assert_awaited_once_with(track_id)
