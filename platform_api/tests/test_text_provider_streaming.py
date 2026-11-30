"""SLAI requests must stream; other providers must not."""

from __future__ import annotations

from typing import Any

from platform_api.ai.providers.text.gateway import TextProviderGateway


class _Client:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"choices": [{"message": {"content": "ok"}}]}


class _Pool:
    async def execute(self, fn: Any) -> Any:
        return await fn("sk-test")


def _gateway() -> tuple[TextProviderGateway, _Client]:
    client = _Client()
    gateway = TextProviderGateway(
        llm_client=client,
        openai_pool=None,
        deepseek_pool=_Pool(),
        slai_pool=_Pool(),
        slai_base_url="https://api.slai.shop",
    )
    return gateway, client


async def test_slai_requests_are_streamed() -> None:
    gateway, client = _gateway()
    result = await gateway.chat_completion(
        provider="slai",
        model="gpt-5.6-luna",
        messages=[{"role": "user", "content": "write lyrics"}],
        max_tokens=1200,
    )
    assert result["choices"][0]["message"]["content"] == "ok"
    assert client.calls[0]["base_url"] == "https://api.slai.shop"
    assert client.calls[0]["extra_payload"]["stream"] is True


async def test_deepseek_is_not_streamed() -> None:
    gateway, client = _gateway()
    await gateway.chat_completion(
        provider="deepseek",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=32,
    )
    payload = client.calls[0].get("extra_payload") or {}
    assert "stream" not in payload
