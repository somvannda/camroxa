"""Generated image asset handling for AI Studio.

Providers return either base64 bytes or a remote URL. This module normalises
both to bytes, writes them into the managed asset directory and returns the
storage reference the content endpoint serves.

Storage is deliberately local and path-safe. The desktop host copies the bytes
into its own per-user `ai-assets/` directory, so a project never embeds a
provider URL or a session media token.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from platform_api.exceptions import ExternalServiceError

IMAGE_MIME_EXTENSIONS: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
}
EXTENSION_MIME: dict[str, str] = {
    extension: mime for mime, extension in IMAGE_MIME_EXTENSIONS.items()
}

ALLOWED_EXTENSIONS = frozenset(IMAGE_MIME_EXTENSIONS.values())
DOWNLOAD_TIMEOUT_SECONDS = 60.0
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(slots=True)
class GeneratedImage:
    data: bytes
    extension: str
    mime: str


class _RemoteImage(Exception):
    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.url = url


def _safe_segment(value: str, label: str) -> str:
    text = str(value).strip()
    if not text or text in {".", ".."} or not _SAFE_SEGMENT.fullmatch(text):
        raise ExternalServiceError(
            f"Invalid {label} for an AI Studio asset path.",
            is_retryable=False,
        )
    return text


def normalise_extension(extension: str) -> str:
    candidate = extension if extension.startswith(".") else f".{extension}"
    candidate = candidate.lower()
    if candidate not in ALLOWED_EXTENSIONS:
        raise ExternalServiceError(
            f"Unsupported AI Studio asset extension: {extension}",
            is_retryable=False,
        )
    return candidate


def extension_for_mime(mime: str | None) -> str:
    if not mime:
        return ".png"
    base = mime.split(";", 1)[0].strip().lower()
    return IMAGE_MIME_EXTENSIONS.get(base, ".png")


def _decode_data_url(value: str) -> GeneratedImage | None:
    if not value.startswith("data:"):
        return None
    header, separator, payload = value.partition(",")
    if not separator or ";base64" not in header:
        return None
    mime = header[len("data:") :].split(";", 1)[0] or "image/png"
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ExternalServiceError(
            "The image provider returned malformed base64 data.",
            is_retryable=True,
        ) from error
    return GeneratedImage(data=data, extension=extension_for_mime(mime), mime=mime)


def _decode_base64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ExternalServiceError(
            "The image provider returned malformed base64 data.",
            is_retryable=True,
        ) from error


def extract_image_payload(response: dict[str, Any]) -> GeneratedImage:
    """Extract bytes from the provider response shapes used in this codebase."""
    data_list = response.get("data")
    if isinstance(data_list, list) and data_list:
        entry = data_list[0]
        if isinstance(entry, dict):
            encoded = entry.get("b64_json")
            if isinstance(encoded, str) and encoded:
                return GeneratedImage(_decode_base64(encoded), ".png", "image/png")
            url = entry.get("url")
            if isinstance(url, str) and url:
                decoded = _decode_data_url(url)
                if decoded is not None:
                    return decoded
                if url.startswith(("http://", "https://")):
                    raise _RemoteImage(url)

    images = response.get("images")
    if isinstance(images, list) and images:
        entry = images[0]
        if isinstance(entry, dict):
            url = entry.get("url")
            if isinstance(url, str) and url:
                decoded = _decode_data_url(url)
                if decoded is not None:
                    return decoded
                if url.startswith(("http://", "https://")):
                    raise _RemoteImage(url)
            encoded = entry.get("base64") or entry.get("data")
            if isinstance(encoded, str) and encoded:
                return GeneratedImage(_decode_base64(encoded), ".png", "image/png")
        elif isinstance(entry, str) and entry:
            return GeneratedImage(_decode_base64(entry), ".png", "image/png")

    for key in ("image", "output"):
        value = response.get(key)
        if isinstance(value, str) and value:
            decoded = _decode_data_url(value)
            if decoded is not None:
                return decoded
            if value.startswith(("http://", "https://")):
                raise _RemoteImage(value)
            if key == "output" or len(value) > 256:
                return GeneratedImage(_decode_base64(value), ".png", "image/png")

    raise ExternalServiceError(
        "Unable to extract an image from the provider response.",
        is_retryable=False,
        details={"response_keys": sorted(response.keys())},
    )


async def download_image(url: str) -> GeneratedImage:
    if not url.startswith(("http://", "https://")):
        raise ExternalServiceError(
            "The image provider returned an unsupported URL.",
            is_retryable=False,
        )
    async with httpx.AsyncClient(
        timeout=DOWNLOAD_TIMEOUT_SECONDS,
        follow_redirects=True,
    ) as client:
        async with client.stream("GET", url) as response:
            if response.status_code >= 400:
                raise ExternalServiceError(
                    "The generated image could not be downloaded.",
                    is_retryable=response.status_code >= 500,
                    details={"status": response.status_code},
                )
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise ExternalServiceError(
                        "The generated image is too large.",
                        is_retryable=False,
                        details={"limit": MAX_DOWNLOAD_BYTES},
                    )
                chunks.append(chunk)
            mime = response.headers.get("content-type", "").split(";", 1)[0]
    data = b"".join(chunks)
    if not data:
        raise ExternalServiceError(
            "The generated image was empty.",
            is_retryable=True,
        )
    return GeneratedImage(
        data=data,
        extension=extension_for_mime(mime),
        mime=mime or "image/png",
    )


async def generate_image_bytes(
    gateway: Any,
    *,
    prompt: str,
    width: int,
    height: int,
    provider: str,
    model: str | None,
    extra_params: dict[str, Any] | None = None,
) -> GeneratedImage:
    response = await gateway.dispatch_routing(
        provider=provider,
        sub_model=model,
        prompt=prompt,
        width=width,
        height=height,
        extra_params=extra_params,
    )
    if not isinstance(response, dict):
        raise ExternalServiceError(
            "The image provider returned an unexpected response.",
            is_retryable=False,
        )
    try:
        return extract_image_payload(response)
    except _RemoteImage as remote:
        return await download_image(remote.url)


def storage_root(configured: str | None) -> Path:
    return Path(configured or "./ai_studio_assets").expanduser().resolve()


def save_asset_bytes(
    root: str | Path,
    *,
    session_id: UUID | str,
    asset_id: UUID | str,
    extension: str,
    data: bytes,
) -> str:
    """Write one asset atomically and return its storage reference."""
    if not data:
        raise ExternalServiceError(
            "Refusing to store an empty AI Studio asset.",
            is_retryable=False,
        )
    session = _safe_segment(str(session_id), "session id")
    asset = _safe_segment(str(asset_id), "asset id")
    suffix = normalise_extension(extension)
    base = Path(root).resolve()
    directory = base / session
    file_path = directory / f"{asset}{suffix}"
    if base not in file_path.parents:
        raise ExternalServiceError(
            "The AI Studio asset path escaped the storage root.",
            is_retryable=False,
        )
    directory.mkdir(parents=True, exist_ok=True)
    temp = directory / f".{asset}.{suffix}.tmp"
    temp.write_bytes(data)
    temp.replace(file_path)
    return f"{session}/{asset}{suffix}"


def read_asset_bytes(root: str | Path, reference: str) -> bytes:
    base = Path(root).resolve()
    candidate = (base / reference).resolve()
    if base not in candidate.parents:
        raise ExternalServiceError(
            "The AI Studio asset path escaped the storage root.",
            is_retryable=False,
        )
    try:
        return candidate.read_bytes()
    except OSError as error:
        raise ExternalServiceError(
            "The AI Studio asset bytes are missing.",
            is_retryable=True,
        ) from error


def trim_transparent_asset(
    data: bytes,
    extension: str,
) -> tuple[bytes, str, int | None, int | None]:
    """Crop transparent padding so a cut-out subject fills its own asset.

    Image models frame 16:9 canvases with a lot of empty alpha around the
    subject. Scaling that padded asset to 60% makes the visible subject much
    smaller than the plan intends, so trim to the alpha bounds before storing.
    """
    if extension.lower() not in {".png", ".webp"}:
        return data, extension, None, None
    try:
        from PIL import Image
    except Exception:  # pragma: no cover - Pillow is part of the image stack
        return data, extension, None, None
    try:
        with Image.open(BytesIO(data)) as image:
            if image.mode not in {"RGBA", "LA"} and "transparency" not in image.info:
                return data, extension, None, None
            rgba = image.convert("RGBA")
            width, height = rgba.size
            # Ignore faint glow/water alpha at the frame edges; keep the subject
            # and its real tentacles, then trim the empty alpha around them.
            alpha = rgba.getchannel("A")
            mask = alpha.point(lambda value: 255 if value >= 8 else 0)
            bounds = mask.getbbox()
            if not bounds:
                return data, extension, None, None
            if bounds == (0, 0, width, height):
                return data, extension, None, None
            margin = max(2, round(max(width, height) * 0.01))
            left = max(0, bounds[0] - margin)
            top = max(0, bounds[1] - margin)
            right = min(width, bounds[2] + margin)
            bottom = min(height, bounds[3] + margin)
            cropped = rgba.crop((left, top, right, bottom))
            output = BytesIO()
            cropped.save(output, format="PNG")
            return output.getvalue(), ".png", cropped.width, cropped.height
    except Exception:
        return data, extension, None, None


def mime_for_reference(reference: str) -> str:
    suffix = Path(reference).suffix.lower()
    return EXTENSION_MIME.get(suffix, "application/octet-stream")
