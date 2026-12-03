"""Vision adapter tests."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from platform_api.ai.providers.vision.gateway import (
    MAX_REFERENCE_BYTES,
    VisionProviderGateway,
    build_vision_messages,
    describe_reference_image,
    validate_reference_image,
)
from platform_api.ai.registry import (
    resolve_vision_model,
    supports_vision,
)
from platform_api.exceptions import ExternalServiceError, ValidationError

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


class FakeGateway:
    def __init__(self, content: str = "A dark stage with a circle spectrum.") -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"choices": [{"message": {"content": self.content}}]}


def test_registry_marks_vision_models() -> None:
    assert supports_vision("openai", "gpt-4o") is True
    assert supports_vision("openai", "gpt-4o-mini") is True
    assert supports_vision("slai", "gpt-5.6-sol") is True
    assert supports_vision("deepseek", "deepseek-v4-flash") is False
    assert supports_vision("mystery", "nope") is False


def test_vision_resolution_falls_back_to_openai() -> None:
    assert resolve_vision_model("openai", "gpt-4o") == ("openai", "gpt-4o")
    assert resolve_vision_model("slai", "gpt-5.6-sol") == ("slai", "gpt-5.6-sol")
    assert resolve_vision_model("openai", "unknown-model") == (
        "openai",
        "gpt-4o-mini",
    )
    assert resolve_vision_model("deepseek", "deepseek-v4-flash") == (
        "openai",
        "gpt-4o-mini",
    )
    assert resolve_vision_model(None, None) == ("openai", "gpt-4o-mini")


def test_reference_image_validation() -> None:
    mime, data = validate_reference_image(PNG_DATA_URL)
    assert mime == "image/png"
    assert data == PNG_BYTES

    with pytest.raises(ValidationError):
        validate_reference_image("https://example.com/image.png")
    with pytest.raises(ValidationError):
        validate_reference_image("data:text/plain;base64,aGVsbG8=")
    with pytest.raises(ValidationError):
        validate_reference_image("data:image/png,not-base64")


def test_reference_image_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "platform_api.ai.providers.vision.gateway.MAX_REFERENCE_BYTES",
        4,
    )
    with pytest.raises(ValidationError):
        validate_reference_image(PNG_DATA_URL)


def test_vision_messages_are_multimodal() -> None:
    messages = build_vision_messages(
        image_data_url=PNG_DATA_URL,
        prompt="Describe the layout.",
        system_prompt="Be precise.",
    )
    assert messages[0] == {"role": "system", "content": "Be precise."}
    user = messages[1]["content"]
    assert user[0] == {"type": "text", "text": "Describe the layout."}
    assert user[1]["type"] == "image_url"
    assert user[1]["image_url"]["url"] == PNG_DATA_URL
    assert user[1]["image_url"]["detail"] == "high"


@pytest.mark.asyncio
async def test_describe_uses_the_shared_gateway() -> None:
    gateway = FakeGateway()
    result = await describe_reference_image(
        gateway=gateway,
        image_data_url=PNG_DATA_URL,
        prompt="Describe the reference.",
    )
    assert result.content.startswith("A dark stage")
    assert result.provider == "openai"
    assert result.model == "gpt-4o-mini"

    call = gateway.calls[0]
    assert call["provider"] == "openai"
    assert call["model"] == "gpt-4o-mini"
    assert isinstance(call["messages"][1]["content"], list)


@pytest.mark.asyncio
async def test_describe_keeps_an_explicit_vision_model() -> None:
    gateway = FakeGateway()
    await describe_reference_image(
        gateway=gateway,
        image_data_url=PNG_DATA_URL,
        prompt="Describe.",
        provider="openai",
        model="gpt-4o",
    )
    assert gateway.calls[0]["model"] == "gpt-4o"


@pytest.mark.asyncio
async def test_empty_description_is_retryable() -> None:
    gateway = FakeGateway(content="")
    with pytest.raises(ExternalServiceError) as error:
        await describe_reference_image(
            gateway=gateway,
            image_data_url=PNG_DATA_URL,
            prompt="Describe.",
        )
    assert error.value.is_retryable is True


@pytest.mark.asyncio
async def test_wrapper_delegates() -> None:
    gateway = FakeGateway()
    adapter = VisionProviderGateway(gateway)
    result = await adapter.describe(
        image_data_url=PNG_DATA_URL,
        prompt="Describe.",
    )
    assert result.provider == "openai"
    assert gateway.calls


def test_limit_constant_is_sane() -> None:
    assert MAX_REFERENCE_BYTES >= 1024 * 1024
