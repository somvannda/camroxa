"""Unit tests for the Pro AI (pro-ai.cc) OpenAI-compatible image client."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from platform_api.clients.proai_client import ProaiClient, proai_image_size
from platform_api.config import Settings
from platform_api.exceptions import ExternalServiceError


def _settings() -> Settings:
    return Settings(proai_api_base_url="https://pro-ai.cc")


class _FakeResponse:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self._text = payload if isinstance(payload, str) else json.dumps(payload)

    @property
    def text(self) -> str:
        return self._text

    def json(self) -> object:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://pro-ai.cc/v1/images/generations")
            response = httpx.Response(
                self.status_code, text=self._text, request=request
            )
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )


class _FakeAsyncClient:
    """Fake httpx.AsyncClient capturing request kwargs and init headers."""

    def __init__(self, response: _FakeResponse | None = None, exc: Exception | None = None):
        self._response = response
        self._exc = exc
        self.init_kwargs: dict = {}
        self.calls: list[dict] = []

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    async def post(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self._exc is not None:
            raise self._exc
        assert self._response is not None
        return self._response


def _patch_client(monkeypatch: pytest.MonkeyPatch, fake: _FakeAsyncClient) -> None:
    def factory(*_args, **kwargs):
        fake.init_kwargs = kwargs
        return fake

    monkeypatch.setattr("platform_api.clients.proai_client.httpx.AsyncClient", factory)


def test_proai_image_size_mapping() -> None:
    assert proai_image_size(1920, 1080) == "1536x1024"
    assert proai_image_size(1080, 1920) == "1024x1536"
    assert proai_image_size(512, 512) == "1024x1024"
    assert proai_image_size(0, 0) == "1024x1024"


@pytest.mark.asyncio
async def test_generate_image_posts_high_quality_b64_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response_payload = {"created": 1, "data": [{"b64_json": "aGVsbG8="}]}
    fake = _FakeAsyncClient(_FakeResponse(response_payload))
    _patch_client(monkeypatch, fake)

    result = await ProaiClient(_settings()).generate_image(
        prompt="A red cube",
        model_id="gpt-image-2.6",
        width=1920,
        height=1080,
        api_key="sk-test",
    )

    assert result == response_payload
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["url"] == "https://pro-ai.cc/v1/images/generations"
    assert call["json"] == {
        "model": "gpt-image-2.6",
        "prompt": "A red cube",
        "n": 1,
        "size": "1536x1024",
        "quality": "high",
        "response_format": "b64_json",
    }
    assert "files" not in call
    assert fake.init_kwargs["headers"]["Authorization"] == "Bearer sk-test"


@pytest.mark.asyncio
async def test_generate_image_with_reference_uses_edits_multipart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_png = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    reference_b64 = base64.b64encode(raw_png).decode()
    response_payload = {"data": [{"b64_json": "aGVsbG8="}]}
    fake = _FakeAsyncClient(_FakeResponse(response_payload))
    _patch_client(monkeypatch, fake)

    result = await ProaiClient(_settings()).generate_image(
        prompt="Add BASS DRIVE 2026 text",
        model_id="gpt-image-2.6-flare",
        width=1920,
        height=1080,
        reference_image_base64=reference_b64,
        api_key="sk-test",
    )

    assert result == response_payload
    call = fake.calls[0]
    assert call["url"] == "https://pro-ai.cc/v1/images/edits"
    assert "json" not in call
    assert call["data"] == {
        "model": "gpt-image-2.6-flare",
        "prompt": "Add BASS DRIVE 2026 text",
        "n": "1",
        "size": "1536x1024",
        "quality": "high",
        "response_format": "b64_json",
    }
    filename, file_bytes, mime = call["files"]["image"]
    assert filename == "reference.png"
    assert file_bytes == raw_png
    assert mime == "image/png"


@pytest.mark.asyncio
async def test_generate_image_rejects_invalid_reference_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeAsyncClient(_FakeResponse({"data": []}))
    _patch_client(monkeypatch, fake)

    with pytest.raises(ExternalServiceError) as exc_info:
        await ProaiClient(_settings()).generate_image(
            prompt="Edit",
            model_id="gpt-image-2.6-flare",
            reference_image_base64="%%%not-base64%%%",
            api_key="sk-test",
        )
    assert exc_info.value.is_retryable is False
    assert exc_info.value.details["provider"] == "proai"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_generate_image_requires_api_key() -> None:
    with pytest.raises(ExternalServiceError) as exc_info:
        await ProaiClient(_settings()).generate_image(
            prompt="A red cube", model_id="gpt-image-2.6", api_key=None
        )
    assert exc_info.value.is_retryable is False
    assert exc_info.value.details["provider"] == "proai"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "retryable"),
    [(400, False), (402, False), (429, True), (500, True), (503, True)],
)
async def test_generate_image_classifies_http_errors(
    monkeypatch: pytest.MonkeyPatch, status_code: int, retryable: bool
) -> None:
    fake = _FakeAsyncClient(_FakeResponse({"error": "nope"}, status_code=status_code))
    _patch_client(monkeypatch, fake)

    with pytest.raises(ExternalServiceError) as exc_info:
        await ProaiClient(_settings()).generate_image(
            prompt="A red cube", model_id="gpt-image-2.6", api_key="sk-test"
        )
    err = exc_info.value
    assert err.is_retryable is retryable
    assert err.details["provider"] == "proai"
    assert err.details["status_code"] == status_code


@pytest.mark.asyncio
async def test_generate_image_timeout_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeAsyncClient(exc=httpx.ReadTimeout("timed out"))
    _patch_client(monkeypatch, fake)

    with pytest.raises(ExternalServiceError) as exc_info:
        await ProaiClient(_settings()).generate_image(
            prompt="A red cube", model_id="gpt-image-2.6", api_key="sk-test"
        )
    assert exc_info.value.is_retryable is True
    assert exc_info.value.details["provider"] == "proai"


@pytest.mark.asyncio
async def test_generate_image_raises_on_error_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeAsyncClient(
        _FakeResponse({"error": {"message": "model not available"}})
    )
    _patch_client(monkeypatch, fake)

    with pytest.raises(ExternalServiceError) as exc_info:
        await ProaiClient(_settings()).generate_image(
            prompt="A red cube", model_id="gpt-image-2.6", api_key="sk-test"
        )
    assert exc_info.value.is_retryable is False
    assert exc_info.value.details["provider"] == "proai"
