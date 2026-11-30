"""Public desktop release endpoints (no authentication)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from platform_api.dependencies import get_db_pool, get_desktop_release_upload_service
from platform_api.http_paths import API_V1_PREFIX
from platform_api.services.desktop_notification_admin_service import get_published_desktop_release
from platform_api.services.desktop_release_download_stats import (
    get_download_count_for_version,
    get_total_downloads,
    increment_download_for_filename,
)

_INSTALLER_MEDIA_TYPES = {
    ".zip": "application/zip",
    ".exe": "application/vnd.microsoft.portable-executable",
    ".msi": "application/octet-stream",
}

router = APIRouter(prefix="/public", tags=["public-desktop"])

# sha512 is what electron-updater verifies from `latest.yml`; hashing a 390 MB
# installer on every check would be wasteful, so it is cached per file version.
_SHA512_CACHE: dict[str, tuple[int, int, str]] = {}


def _installer_filename(download_url: str) -> str:
    path = urlparse(str(download_url or "")).path
    return unquote(path.rsplit("/", 1)[-1]) if path else ""


def _sha512_base64(path: Path) -> str:
    stat = path.stat()
    key = str(path)
    cached = _SHA512_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    value = base64.b64encode(digest.digest()).decode("ascii")
    _SHA512_CACHE[key] = (stat.st_mtime_ns, stat.st_size, value)
    return value


class PublicDesktopReleaseResponse(BaseModel):
    version: str
    download_url: str
    release_notes: str
    mandatory: bool = False
    published_at: str
    download_count: int = 0
    total_downloads: int = 0


@router.get(
    "/desktop-release",
    response_model=PublicDesktopReleaseResponse,
    summary="Get the latest published desktop release",
)
async def get_public_desktop_release(request: Request) -> PublicDesktopReleaseResponse:
    pool = get_db_pool()
    config = await get_published_desktop_release(pool)
    if config is None:
        raise HTTPException(status_code=404, detail="No published desktop release is available.")

    version = config.version.strip()
    download_count = await get_download_count_for_version(pool, version)
    total_downloads = await get_total_downloads(pool)

    # Mandatory updates apply to the Electron 2.x line only, which talks to
    # /api/v1. The 1.7.1 PySide client uses /api/v3 and must be able to skip the
    # 2.x upgrade (it is a different product line), so it always sees an
    # optional offer even when the release is marked mandatory.
    mandatory = bool(config.mandatory) and request.url.path.startswith(f"{API_V1_PREFIX}/")

    return PublicDesktopReleaseResponse(
        version=version,
        download_url=config.download_url.strip(),
        release_notes=config.release_notes.strip(),
        mandatory=mandatory,
        published_at=config.published_at or "",
        download_count=download_count,
        total_downloads=total_downloads,
    )


@router.get(
    "/desktop-release/latest.yml",
    summary="electron-updater feed for the published desktop release",
)
async def get_desktop_release_latest_yml() -> Response:
    """Generate the generic-provider feed electron-updater polls.

    The installer is hosted by this API, so the sha512/size are derived from the
    stored file instead of asking the release operator to upload a second asset.
    """
    pool = get_db_pool()
    config = await get_published_desktop_release(pool)
    if config is None:
        raise HTTPException(status_code=404, detail="No published desktop release is available.")

    filename = _installer_filename(config.download_url)
    service = get_desktop_release_upload_service()
    path = service.resolve_existing_file(filename) if filename else None
    if path is None:
        raise HTTPException(status_code=404, detail="Installer file not found.")

    size = path.stat().st_size
    sha512 = await asyncio.to_thread(_sha512_base64, path)
    version = config.version.strip()
    url = f"files/{filename}"
    lines = [
        f"version: {version}",
        "files:",
        f"  - url: {url}",
        f"    sha512: {sha512}",
        f"    size: {size}",
        f"path: {url}",
        f"sha512: {sha512}",
    ]
    if config.published_at:
        lines.append(f"releaseDate: '{config.published_at}'")
    return Response("\n".join(lines) + "\n", media_type="text/yaml")


@router.get(
    "/desktop-release/files/{filename}",
    summary="Download a hosted desktop installer package",
)
async def download_desktop_release_file(filename: str) -> FileResponse:
    service = get_desktop_release_upload_service()
    path = service.resolve_existing_file(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="Installer file not found.")

    try:
        await increment_download_for_filename(get_db_pool(), filename)
    except Exception:
        # Never block the download if stats persistence fails.
        pass

    extension = Path(filename).suffix.lower()
    media_type = _INSTALLER_MEDIA_TYPES.get(extension, "application/octet-stream")
    return FileResponse(
        path,
        media_type=media_type,
        filename=Path(filename).name,
    )
