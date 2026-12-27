"""Async HTTP client for the Pro AI (pro-ai.cc) OpenAI-compatible image API.

Supports both text-to-image (``POST /v1/images/generations``) and reference
image editing (``POST /v1/images/edits``, multipart) for the GPT Image models.

Requests always ask for ``quality="high"`` and ``response_format="b64_json"``:
the relay then returns the PNG inline as base64, avoiding its short-lived
third-party asset URLs. The response is the standard OpenAI shape
(``{"data": [{"b64_json": ...}]}``) so the shared image byte extractor handles it.
"""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Any

import httpx

from platform_api.ai.registry import resolve_image_model_id
from platform_api.config import Settings
from platform_api.exceptions import ExternalServiceError

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gpt-image-2.6"
_DEFAULT_QUALITY = "high"
_USER_AGENT = "CAMXORA/1.0"

# Generation can take 20-40s at high quality; allow a wide read timeout.
_REQUEST_TIMEOUT = httpx.Timeout(300.0, connect=15.0)


def proai_image_size(width: int, height: int) -> str:
    """Map requested dimensions to an OpenAI images API size string."""
    if width <= 0 or height <= 0 or width == height:
        return "1024x1024"
    if width > height:
        return "1536x1024"
    return "1024x1536"


def _classify_http_error(exc: Exception, *, context: str) -> ExternalServiceError:
    """Convert an httpx exception into an ``ExternalServiceError``.

    Mirrors the kie.ai / SLAI / FAL clients: the HTTP status is carried in
    ``details['status_code']`` so the key pool can rotate keys on 429/401/402/403.
    429 and 5xx are retryable; other 4xx are permanent.
    """
    if isinstance(exc, httpx.TimeoutException):
        return ExternalServiceError(
            f"Pro AI timeout: {context}",
            is_retryable=True,
            details={"provider": "proai", "reason": "timeout"},
        )
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        is_retryable = status == 429 or status >= 500
        return ExternalServiceError(
            f"Pro AI image generation error {status}: {context}",
            is_retryable=is_retryable,
            details={
                "provider": "proai",
                "status_code": status,
                "reason": exc.response.text[:500] if exc.response.text else "",
            },
        )
    return ExternalServiceError(
        f"Pro AI connection error: {context} - {exc}",
        is_retryable=True,
        details={"provider": "proai", "reason": "connection_error"},
    )


def _decode_reference_image(reference_image_base64: str) -> bytes:
    """Decode a raw base64 PNG or ``data:image/...;base64,...`` reference image."""
    raw = str(reference_image_base64 or "").strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        image_bytes = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ExternalServiceError(
            "Pro AI reference image is not valid base64.",
            is_retryable=False,
            details={"provider": "proai"},
        ) from exc
    if not image_bytes:
        raise ExternalServiceError(
            "Pro AI reference image is empty.",
            is_retryable=False,
            details={"provider": "proai"},
        )
    return image_bytes


class ProaiClient:
    """Async client for the Pro AI relay (OpenAI-compatible images API)."""

    def __init__(self, settings: Settings) -> None:
        self._base_url = (settings.proai_api_base_url or "https://pro-ai.cc").rstrip("/")

    async def close(self) -> None:
        """No persistent client to close (uses per-request clients)."""
        pass

    async def generate_image(
        self,
        *,
        prompt: str,
        model_id: str | None = None,
        width: int = 1920,
        height: int = 1080,
        style_strength: float = 0.6,
        reference_image_base64: str | None = None,
        extra_params: dict[str, Any] | None = None,
        api_key: str | None = None,
        quality: str | None = None,
    ) -> dict[str, Any]:
        """Generate (or edit, when a reference image is supplied) one image.

        Returns the OpenAI-shaped JSON response with inline ``b64_json`` data.
        """
        _ = style_strength
        if not api_key:
            raise ExternalServiceError(
                "Pro AI API key is not configured. Add a key to the Key Pool.",
                is_retryable=False,
                details={"provider": "proai"},
            )
        model = resolve_image_model_id("proai", model_id, default=_DEFAULT_MODEL)
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "n": 1,
            "size": proai_image_size(width, height),
            "quality": str(quality or _DEFAULT_QUALITY),
            "response_format": "b64_json",
        }
        if extra_params:
            payload.update(extra_params)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        reference_bytes = (
            _decode_reference_image(reference_image_base64)
            if reference_image_base64
            else None
        )
        context = "edits" if reference_bytes is not None else "generations"
        try:
            async with httpx.AsyncClient(
                timeout=_REQUEST_TIMEOUT,
                headers=headers,
            ) as client:
                if reference_bytes is not None:
                    form_data = {key: str(value) for key, value in payload.items()}
                    response = await client.post(
                        f"{self._base_url}/v1/images/edits",
                        data=form_data,
                        files={"image": ("reference.png", reference_bytes, "image/png")},
                    )
                else:
                    response = await client.post(
                        f"{self._base_url}/v1/images/generations",
                        json=payload,
                    )
                response.raise_for_status()
                data = response.json()
        except (
            httpx.TimeoutException,
            httpx.HTTPStatusError,
            httpx.RequestError,
        ) as exc:
            raise _classify_http_error(exc, context=context) from exc

        if not isinstance(data, dict):
            raise ExternalServiceError(
                "Pro AI returned a non-object image response.",
                is_retryable=False,
                details={"provider": "proai"},
            )
        error = data.get("error")
        if error:
            raise ExternalServiceError(
                f"Pro AI image generation failed: {error}",
                is_retryable=False,
                details={"provider": "proai", "reason": str(error)[:500]},
            )
        logger.info("Pro AI image generated (model=%s mode=%s)", model, context)
        return data
