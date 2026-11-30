"""Asset dedupe-key and provider-retry tests."""

from __future__ import annotations

import base64

import pytest

from platform_api.ai.studio.dedupe import build_dedupe_key, generate_with_retry
from platform_api.exceptions import ExternalServiceError

PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)


def key(**overrides):
    payload = {
        "prompt": "A neon city",
        "negative_prompt": "text",
        "width": 1024,
        "height": 576,
        "provider": "fal",
        "model": "flux-pro",
        "transparent": False,
    }
    payload.update(overrides)
    return build_dedupe_key(**payload)


def test_key_is_stable_across_whitespace_and_case() -> None:
    assert key() == key(prompt="  A   NEON city ", negative_prompt=" TEXT ")


def test_key_changes_with_every_generation_input() -> None:
    base = key()
    assert key(prompt="A neon city at night") != base
    assert key(width=512) != base
    assert key(height=1024) != base
    assert key(provider="slai") != base
    assert key(model="flux-2") != base
    assert key(transparent=True) != base


class FlakyGateway:
    def __init__(self, failures: int, *, retryable: bool = True) -> None:
        self.failures = failures
        self.retryable = retryable
        self.calls = 0

    async def dispatch_routing(self, **kwargs):
        _ = kwargs
        self.calls += 1
        if self.calls <= self.failures:
            raise ExternalServiceError("try again", is_retryable=self.retryable)
        return {"images": [{"url": PNG_DATA_URL}]}


@pytest.mark.asyncio
async def test_retries_a_retryable_failure() -> None:
    gateway = FlakyGateway(failures=1)
    image = await generate_with_retry(
        gateway,
        prompt="A neon city",
        width=1024,
        height=576,
        provider="fal",
        model="flux-pro",
        retries=1,
        retry_delay_seconds=0,
    )
    assert gateway.calls == 2
    assert base64.b64decode(
        PNG_DATA_URL.partition(",")[2]
    ) == image.data


@pytest.mark.asyncio
async def test_does_not_retry_a_permanent_failure() -> None:
    gateway = FlakyGateway(failures=1, retryable=False)
    with pytest.raises(ExternalServiceError):
        await generate_with_retry(
            gateway,
            prompt="A neon city",
            width=1024,
            height=576,
            provider="fal",
            model="flux-pro",
            retries=3,
            retry_delay_seconds=0,
        )
    assert gateway.calls == 1


@pytest.mark.asyncio
async def test_retry_budget_is_bounded() -> None:
    gateway = FlakyGateway(failures=10)
    with pytest.raises(ExternalServiceError):
        await generate_with_retry(
            gateway,
            prompt="A neon city",
            width=1024,
            height=576,
            provider="fal",
            model="flux-pro",
            retries=2,
            retry_delay_seconds=0,
        )
    assert gateway.calls == 3
