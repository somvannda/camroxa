from __future__ import annotations

import io
import os
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from platform_api.main import create_app
from platform_api.middleware.auth import AuthContext, get_current_user
from platform_api.dependencies import set_db_pool
from platform_api.utils.upload_paths import project_root


USER_ID = uuid4()
OTHER_USER_ID = uuid4()
PROFILE_ID = uuid4()


class FakePool:
    def __init__(self, row: dict) -> None:
        self._row = row

    async def fetchrow(self, _query: str, *_args):
        return self._row


def _write_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")


@pytest.fixture
def app():
    application = create_app()
    yield application


@pytest.fixture
async def client(app) -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


class TestMedia:
    async def test_user_can_fetch_own_logo(self, app, client: AsyncClient):
        logo_rel = os.path.join("uploads", "logos", str(USER_ID), "logo.png")
        logo_abs = (project_root() / logo_rel).resolve()
        _write_file(logo_abs)

        try:
            set_db_pool(FakePool({"id": PROFILE_ID, "user_id": USER_ID, "logo_path": logo_rel, "image_config": {}}))
            app.dependency_overrides[get_current_user] = lambda: AuthContext(user_id=str(USER_ID), email="u@x.com", role="user")

            resp = await client.get(f"/api/v1/media/channel-profiles/{PROFILE_ID}/logo")
            assert resp.status_code == 200
        finally:
            try:
                logo_abs.unlink()
            except Exception:
                pass

    async def test_user_cannot_fetch_other_logo(self, app, client: AsyncClient):
        logo_rel = os.path.join("uploads", "logos", str(OTHER_USER_ID), "logo.png")
        logo_abs = (project_root() / logo_rel).resolve()
        _write_file(logo_abs)

        try:
            set_db_pool(FakePool({"id": PROFILE_ID, "user_id": OTHER_USER_ID, "logo_path": logo_rel, "image_config": {}}))
            app.dependency_overrides[get_current_user] = lambda: AuthContext(user_id=str(USER_ID), email="u@x.com", role="user")

            resp = await client.get(f"/api/v1/media/channel-profiles/{PROFILE_ID}/logo")
            assert resp.status_code == 404
        finally:
            try:
                logo_abs.unlink()
            except Exception:
                pass

    async def test_admin_can_fetch_other_logo(self, app, client: AsyncClient):
        logo_rel = os.path.join("uploads", "logos", str(OTHER_USER_ID), "logo.png")
        logo_abs = (project_root() / logo_rel).resolve()
        _write_file(logo_abs)

        try:
            set_db_pool(FakePool({"id": PROFILE_ID, "user_id": OTHER_USER_ID, "logo_path": logo_rel, "image_config": {}}))
            app.dependency_overrides[get_current_user] = lambda: AuthContext(user_id=str(USER_ID), email="admin@x.com", role="admin")

            resp = await client.get(f"/api/v1/media/channel-profiles/{PROFILE_ID}/logo")
            assert resp.status_code == 200
        finally:
            try:
                logo_abs.unlink()
            except Exception:
                pass

    async def test_admin_logo_thumbnail_is_cached_webp(self, app, client: AsyncClient):
        from PIL import Image

        profile_id = uuid4()
        logo_rel = os.path.join("uploads", "logos", str(profile_id), "logo.png")
        logo_abs = (project_root() / logo_rel).resolve()
        logo_abs.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (200, 120), (220, 60, 180, 255)).save(logo_abs)
        cache_dir = (project_root() / "uploads" / ".cache" / "profile-logos").resolve()

        try:
            set_db_pool(FakePool({"id": profile_id, "user_id": OTHER_USER_ID, "logo_path": logo_rel, "image_config": {}}))
            app.dependency_overrides[get_current_user] = lambda: AuthContext(user_id=str(USER_ID), email="admin@x.com", role="admin")

            resp = await client.get(
                f"/api/v1/media/channel-profiles/{profile_id}/logo-thumb?size=48"
            )
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("image/webp")
            with Image.open(io.BytesIO(resp.content)) as thumb:
                assert max(thumb.size) <= 48
            assert list(cache_dir.glob(f"{profile_id}-*.webp"))
        finally:
            try:
                logo_abs.unlink()
            except Exception:
                pass
            for cached in cache_dir.glob(f"{profile_id}-*"):
                cached.unlink(missing_ok=True)

    async def test_cover_index_bounds(self, app, client: AsyncClient):
        cover_rel = os.path.join("uploads", "covers", str(USER_ID), "cover-0.png")
        cover_abs = (project_root() / cover_rel).resolve()
        _write_file(cover_abs)

        try:
            set_db_pool(
                FakePool(
                    {
                        "id": PROFILE_ID,
                        "user_id": USER_ID,
                        "logo_path": None,
                        "image_config": {"cover_paths": [cover_rel]},
                    }
                )
            )
            app.dependency_overrides[get_current_user] = lambda: AuthContext(user_id=str(USER_ID), email="u@x.com", role="user")

            resp = await client.get(f"/api/v1/media/channel-profiles/{PROFILE_ID}/covers/2")
            assert resp.status_code == 404
        finally:
            try:
                cover_abs.unlink()
            except Exception:
                pass
