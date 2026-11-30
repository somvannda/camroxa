"""Tests for the public desktop release endpoint."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from platform_api.main import create_app
from platform_api.services.desktop_notification_admin_service import SoftwareUpdateConfig


class _FakeUploadService:
    def __init__(self, path: Path | None) -> None:
        self._path = path

    def resolve_existing_file(self, filename: str) -> Path | None:
        if self._path is None or self._path.name != filename:
            return None
        return self._path


@pytest.fixture
def app():
    application = create_app()
    yield application


class TestPublicDesktopRelease:
    async def test_returns_published_release(self, app) -> None:
        published = SoftwareUpdateConfig(
            version="2.5.0",
            download_url="https://cdn.example.com/CamxoraSetup-2.5.0.exe",
            mandatory=True,
            release_notes="Bug fixes and performance improvements.",
            published_at="2026-07-19T03:00:00+00:00",
        )
        with patch("platform_api.routers.public_desktop.get_db_pool", return_value=object()), patch(
            "platform_api.routers.public_desktop.get_published_desktop_release",
            new=AsyncMock(return_value=published),
        ), patch(
            "platform_api.routers.public_desktop.get_download_count_for_version",
            new=AsyncMock(return_value=7),
        ), patch(
            "platform_api.routers.public_desktop.get_total_downloads",
            new=AsyncMock(return_value=42),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/v1/public/desktop-release")

        assert resp.status_code == 200
        payload = resp.json()
        assert payload == {
            "version": "2.5.0",
            "download_url": "https://cdn.example.com/CamxoraSetup-2.5.0.exe",
            "release_notes": "Bug fixes and performance improvements.",
            "mandatory": True,
            "published_at": "2026-07-19T03:00:00+00:00",
            "download_count": 7,
            "total_downloads": 42,
        }

    async def test_v3_offer_is_never_mandatory(self, app) -> None:
        # 1.7.1 (the PySide desktop) uses /api/v3 and must be able to skip 2.x.
        published = SoftwareUpdateConfig(
            version="2.5.0",
            download_url="https://cdn.example.com/CamxoraSetup-2.5.0.exe",
            mandatory=True,
            release_notes="Security fix.",
            published_at="2026-07-19T03:00:00+00:00",
        )
        with patch("platform_api.routers.public_desktop.get_db_pool", return_value=object()), patch(
            "platform_api.routers.public_desktop.get_published_desktop_release",
            new=AsyncMock(return_value=published),
        ), patch(
            "platform_api.routers.public_desktop.get_download_count_for_version",
            new=AsyncMock(return_value=0),
        ), patch(
            "platform_api.routers.public_desktop.get_total_downloads",
            new=AsyncMock(return_value=0),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/v3/public/desktop-release")

        assert resp.status_code == 200
        assert resp.json()["mandatory"] is False

    async def test_returns_404_when_not_published(self, app) -> None:
        with patch("platform_api.routers.public_desktop.get_db_pool", return_value=object()), patch(
            "platform_api.routers.public_desktop.get_published_desktop_release",
            new=AsyncMock(return_value=None),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/v1/public/desktop-release")

        assert resp.status_code == 404
        assert resp.json()["detail"] == "No published desktop release is available."


class TestDesktopReleaseFeed:
    async def test_latest_yml_describes_the_hosted_installer(self, app, tmp_path) -> None:
        installer = tmp_path / "Camxora-2.5.0-setup.exe"
        payload = b"fake-installer-bytes"
        installer.write_bytes(payload)
        published = SoftwareUpdateConfig(
            version="2.5.0",
            download_url="https://api.example.com/api/v1/public/desktop-release/files/Camxora-2.5.0-setup.exe",
            mandatory=True,
            release_notes="Bug fixes.",
            published_at="2026-07-19T03:00:00+00:00",
        )
        expected_sha = base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
        with patch("platform_api.routers.public_desktop.get_db_pool", return_value=object()), patch(
            "platform_api.routers.public_desktop.get_published_desktop_release",
            new=AsyncMock(return_value=published),
        ), patch(
            "platform_api.routers.public_desktop.get_desktop_release_upload_service",
            return_value=_FakeUploadService(installer),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/v1/public/desktop-release/latest.yml")

        assert resp.status_code == 200
        text = resp.text
        assert "version: 2.5.0" in text
        assert "url: files/Camxora-2.5.0-setup.exe" in text
        assert f"size: {len(payload)}" in text
        assert expected_sha in text

    async def test_latest_yml_404_when_the_file_is_not_hosted(self, app) -> None:
        published = SoftwareUpdateConfig(
            version="2.5.0",
            download_url="https://cdn.example.com/Camxora-2.5.0-setup.exe",
            mandatory=False,
            release_notes="Bug fixes.",
            published_at="2026-07-19T03:00:00+00:00",
        )
        with patch("platform_api.routers.public_desktop.get_db_pool", return_value=object()), patch(
            "platform_api.routers.public_desktop.get_published_desktop_release",
            new=AsyncMock(return_value=published),
        ), patch(
            "platform_api.routers.public_desktop.get_desktop_release_upload_service",
            return_value=_FakeUploadService(None),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/v1/public/desktop-release/latest.yml")

        assert resp.status_code == 404
