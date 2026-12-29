"""LLM client SLAI model normalization."""

import asyncio

import pytest

from platform_api.clients.llm_client import (
    LlmClient,
    _aggregate_streaming_chat_response,
    _chat_completions_url,
    _normalize_slai_text_model,
)
from platform_api.config import get_settings
from platform_api.exceptions import ExternalServiceError


def test_normalize_slai_text_model_maps_legacy_mimo_alias() -> None:
    assert _normalize_slai_text_model("mimo-v2.5-pro") == "xiaomi/mimo-v2.5-pro"
    assert _normalize_slai_text_model("xiaomi/mimo-v2.5-pro") == "xiaomi/mimo-v2.5-pro"


def test_chat_completions_url_slai_uses_non_v1_path() -> None:
    assert (
        _chat_completions_url("https://api.slai.shop")
        == "https://api.slai.shop/chat/completions"
    )


def test_chat_completions_url_openai_uses_v1_path() -> None:
    assert (
        _chat_completions_url("https://api.openai.com")
        == "https://api.openai.com/v1/chat/completions"
    )


@pytest.mark.asyncio
async def test_aggregate_streaming_chat_response_collects_deltas() -> None:
    import httpx

    class _FakeResponse:
        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"Hello"}}]}'
            yield "data: [DONE]"

    result = await _aggregate_streaming_chat_response(_FakeResponse())  # type: ignore[arg-type]
    assert result["choices"][0]["message"]["content"] == "Hello"


class _Lines:
    def __init__(self, *lines: str) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line


@pytest.mark.asyncio
async def test_aggregate_streaming_ignores_events_that_are_not_chunks() -> None:
    """`data: null` crashed every draft during the 2026-12-29 SLAI outage."""
    result = await _aggregate_streaming_chat_response(
        _Lines(  # type: ignore[arg-type]
            "data: null",
            'data: {"choices":null}',
            'data: {"choices":[{"delta":{"content":"Hi"}}]}',
            "data: []",
            "data: [DONE]",
        )
    )
    assert result["choices"][0]["message"]["content"] == "Hi"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "reason"),
    [("data: null", "empty_stream"), ('data: {"error":"overloaded"}', "overloaded")],
)
async def test_stream_without_text_is_a_provider_failure(line: str, reason: str) -> None:
    with pytest.raises(ExternalServiceError) as caught:
        await _aggregate_streaming_chat_response(_Lines(line))  # type: ignore[arg-type]
    assert caught.value.is_retryable
    assert caught.value.details["reason"] == reason


@pytest.mark.asyncio
async def test_stalled_stream_with_keep_alives_hits_the_total_limit() -> None:
    """Keep-alives reset httpx's read timeout, so only a total limit ends this."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
            while True:
                writer.write(b": keep-alive\n\n")
                await writer.drain()
                await asyncio.sleep(0.05)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = LlmClient(get_settings())
    try:
        with pytest.raises(ExternalServiceError) as caught:
            await asyncio.wait_for(
                client.chat_completion(
                    messages=[{"role": "user", "content": "hi"}],
                    model="gpt-5.6-sol",
                    api_key="sk-test",
                    base_url=f"http://127.0.0.1:{port}",
                    extra_payload={"stream": True},
                    timeout_seconds=0.5,
                ),
                timeout=5,
            )
    finally:
        server.close()
    assert caught.value.details["reason"] == "timeout"
