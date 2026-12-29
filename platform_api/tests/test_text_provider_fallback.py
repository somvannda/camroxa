"""Text provider fallback advances on permanent model errors."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from platform_api.ai.providers.text.gateway import TextProviderGateway, get_executed_text
from platform_api.ai.parsing.response_parser import extract_chat_content
from platform_api.exceptions import ExternalServiceError, NoAvailableKeysError
from platform_api.services.ai_routing_service import (
    RoutingResult,
    expand_text_chain_with_sibling_models,
)


def test_expand_text_chain_tries_sibling_models_before_next_provider() -> None:
    chain = expand_text_chain_with_sibling_models(
        [
            RoutingResult("deepseek", "deepseek-chat", "text_generation"),
            RoutingResult("slai", "xiaomi/mimo-v2.5-pro", "text_generation"),
            RoutingResult("openai", "gpt-4o-mini", "text_generation"),
        ]
    )
    providers = [item.provider for item in chain]
    assert list(dict.fromkeys(providers)) == ["deepseek", "slai", "openai"]
    deepseek = [item.sub_model for item in chain if item.provider == "deepseek"]
    assert deepseek == ["deepseek-v4-flash", "deepseek-v4-pro"]
    assert chain[2].provider == "slai"


def test_extract_chat_content_falls_back_to_reasoning_content() -> None:
    text = extract_chat_content(
        {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "reasoning_content": "Final answer: OK",
                    }
                }
            ]
        }
    )
    assert text == "Final answer: OK"


def test_extract_chat_content_joins_multipart_content() -> None:
    text = extract_chat_content(
        {
            "choices": [
                {
                    "message": {
                        "content": [
                            {"type": "text", "text": '{"title": "Coastal Pulse"}'},
                        ]
                    }
                }
            ]
        }
    )
    assert "Coastal Pulse" in text


@pytest.mark.asyncio
async def test_chat_completion_with_fallback_advances_on_non_retryable_400() -> None:
    class _FailThenOkClient:
        def __init__(self) -> None:
            self.models: list[str] = []

        async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
            model = str(kwargs.get("model") or "")
            self.models.append(model)
            if model == "deepseek-v4-flash":
                raise ExternalServiceError(
                    "invalid model",
                    is_retryable=False,
                    details={"status_code": 400},
                )
            return {
                "choices": [{"message": {"content": f"ok:{model}"}}],
            }

    class _Pool:
        async def execute(self, fn: Any) -> Any:
            return await fn("sk-test")

    client = _FailThenOkClient()
    gateway = TextProviderGateway(
        llm_client=client,
        openai_pool=_Pool(),
        deepseek_pool=_Pool(),
        slai_pool=_Pool(),
        slai_base_url="https://example.invalid",
    )
    response = await gateway.chat_completion_with_fallback(
        provider_chain=[
            ("deepseek", "deepseek-v4-flash"),
            ("deepseek", "deepseek-v4-pro"),
            ("slai", "xiaomi/mimo-v2.5-pro"),
        ],
        messages=[{"role": "user", "content": "hi"}],
    )
    assert response["choices"][0]["message"]["content"] == "ok:deepseek-v4-pro"
    assert client.models == ["deepseek-v4-flash", "deepseek-v4-pro"]
    assert get_executed_text() == ("deepseek", "deepseek-v4-pro")


SLAI_THEN_OTHERS = [
    ("slai", "gpt-5.6-sol"),
    ("slai", "gpt-5.6-luna"),
    ("deepseek", "deepseek-v4-flash"),
    ("openai", "gpt-4o-mini"),
]


class _KeyPool:
    async def execute(self, fn: Any) -> Any:
        return await fn("sk-test")


class _FailingClient:
    """Fails the models it is told to; everything else answers."""

    def __init__(self, errors: dict[str, Exception]) -> None:
        self.errors = errors
        self.models: list[str] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        model = str(kwargs["model"])
        self.models.append(model)
        if model in self.errors:
            raise self.errors[model]
        return {"choices": [{"message": {"content": f"ok:{model}"}}]}


def _timeout_error() -> ExternalServiceError:
    return ExternalServiceError(
        "LLM timeout", is_retryable=True, details={"reason": "timeout"}
    )


def _gateway_for(client: Any, *, slai_pool: Any = None) -> TextProviderGateway:
    return TextProviderGateway(
        llm_client=client,
        openai_pool=_KeyPool(),
        deepseek_pool=_KeyPool(),
        slai_pool=slai_pool or _KeyPool(),
        slai_base_url="https://example.invalid",
    )


async def _write(gateway: TextProviderGateway) -> str:
    return await gateway.generate_text(
        provider="slai",
        model="gpt-5.6-sol",
        system_prompt="s",
        user_prompt="u",
        provider_chain=SLAI_THEN_OTHERS,
    )


@pytest.mark.asyncio
async def test_timeout_moves_to_another_provider_and_skips_the_slow_one_next_time() -> None:
    client = _FailingClient(
        {"gpt-5.6-sol": _timeout_error(), "gpt-5.6-luna": _timeout_error()}
    )
    gateway = _gateway_for(client)

    # The sibling SLAI model is not tried before DeepSeek.
    assert await _write(gateway) == "ok:deepseek-v4-flash"
    assert client.models == ["gpt-5.6-sol", "deepseek-v4-flash"]

    # The next song in the batch does not wait for SLAI again.
    client.models.clear()
    assert await _write(gateway) == "ok:deepseek-v4-flash"
    assert client.models == ["deepseek-v4-flash"]

    client.models.clear()
    response = await gateway.chat_completion_with_fallback(
        provider_chain=SLAI_THEN_OTHERS, messages=[{"role": "user", "content": "hi"}]
    )
    assert extract_chat_content(response) == "ok:deepseek-v4-flash"
    assert client.models == ["deepseek-v4-flash"]


@pytest.mark.asyncio
async def test_slow_provider_is_used_again_after_the_cooldown(monkeypatch: Any) -> None:
    from platform_api.ai.providers.text import gateway as gateway_module

    client = _FailingClient({"gpt-5.6-sol": _timeout_error()})
    gateway = _gateway_for(client)
    now = 1_000.0
    monkeypatch.setattr(gateway_module.time, "monotonic", lambda: now)
    await _write(gateway)

    client.errors.clear()
    now += gateway_module._TIMEOUT_COOLDOWN_SECONDS + 1
    assert await _write(gateway) == "ok:gpt-5.6-sol"


@pytest.mark.asyncio
async def test_slow_provider_is_still_the_last_resort() -> None:
    client = _FailingClient(
        {
            "gpt-5.6-sol": _timeout_error(),
            "deepseek-v4-flash": ExternalServiceError("down"),
            "gpt-4o-mini": ExternalServiceError("down"),
        }
    )
    assert await _write(_gateway_for(client)) == "ok:gpt-5.6-luna"


@pytest.mark.asyncio
async def test_non_timeout_failure_still_tries_the_sibling_model_first() -> None:
    client = _FailingClient({"gpt-5.6-sol": ExternalServiceError("bad model")})
    assert await _write(_gateway_for(client)) == "ok:gpt-5.6-luna"


@pytest.mark.asyncio
async def test_provider_without_usable_keys_does_not_block_the_backup() -> None:
    class _NoKeys:
        async def execute(self, fn: Any) -> Any:
            raise NoAvailableKeysError("slai", {})

    client = _FailingClient({})
    assert await _write(_gateway_for(client, slai_pool=_NoKeys())) == "ok:deepseek-v4-flash"
