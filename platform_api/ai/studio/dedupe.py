"""Asset dedupe key and provider-retry helpers.

Reuse is scoped per user: the same prompt, geometry, transparency intent and
model resolve to the same key, so a second build reuses the stored bytes instead
of paying the provider again.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any

from platform_api.ai.studio.assets import GeneratedImage, generate_image_bytes
from platform_api.exceptions import ExternalServiceError

_WHITESPACE = re.compile(r"\s+")


def _normalise(value: str) -> str:
    return _WHITESPACE.sub(" ", str(value or "").strip()).casefold()


def build_dedupe_key(
    *,
    prompt: str,
    negative_prompt: str = "",
    width: int,
    height: int,
    provider: str,
    model: str | None,
    transparent: bool,
) -> str:
    """Stable SHA-256 of every input that changes generated pixels."""
    payload = "\x1f".join(
        [
            _normalise(prompt),
            _normalise(negative_prompt),
            str(int(width)),
            str(int(height)),
            _normalise(provider),
            _normalise(model or ""),
            "1" if transparent else "0",
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def generate_with_retry(
    gateway: Any,
    *,
    prompt: str,
    width: int,
    height: int,
    provider: str,
    model: str | None,
    retries: int,
    retry_delay_seconds: float = 0.5,
    extra_params: dict[str, Any] | None = None,
) -> GeneratedImage:
    """Call the provider, retrying only retryable failures."""
    attempts = max(1, retries + 1)
    last_error: ExternalServiceError | None = None
    for attempt in range(attempts):
        try:
            return await generate_image_bytes(
                gateway,
                prompt=prompt,
                width=width,
                height=height,
                provider=provider,
                model=model,
                extra_params=extra_params,
            )
        except ExternalServiceError as error:
            last_error = error
            if not error.is_retryable or attempt >= attempts - 1:
                raise
            if retry_delay_seconds > 0:
                await asyncio.sleep(retry_delay_seconds)
    if last_error is not None:
        raise last_error
    raise ExternalServiceError(
        "Image generation failed without an error.",
        is_retryable=False,
    )
