"""Generated image extraction and storage tests."""

from __future__ import annotations

import base64
from uuid import uuid4

import pytest

from platform_api.ai.studio.assets import (
    GeneratedImage,
    download_image,
    extract_image_payload,
    generate_image_bytes,
    mime_for_reference,
    normalise_extension,
    read_asset_bytes,
    save_asset_bytes,
    trim_transparent_asset,
)
from platform_api.exceptions import ExternalServiceError

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


class FakeGateway:
    def __init__(self, response: dict) -> None:
        self.response = response
        self.calls: list[dict] = []

    async def dispatch_routing(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def test_extracts_data_url_images() -> None:
    image = extract_image_payload({"images": [{"url": PNG_DATA_URL}]})
    assert image.data == PNG_BYTES
    assert image.extension == ".png"
    assert image.mime == "image/png"


def test_extracts_b64_json_images() -> None:
    image = extract_image_payload(
        {"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode()}]}
    )
    assert image.data == PNG_BYTES
    assert image.extension == ".png"


def test_rejects_unknown_shapes() -> None:
    with pytest.raises(ExternalServiceError):
        extract_image_payload({"nope": True})


@pytest.mark.asyncio
async def test_generate_downloads_remote_images(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_download(url: str) -> GeneratedImage:
        assert url == "https://cdn.example/image.png"
        return GeneratedImage(data=PNG_BYTES, extension=".png", mime="image/png")

    monkeypatch.setattr(
        "platform_api.ai.studio.assets.download_image",
        fake_download,
    )
    gateway = FakeGateway({"data": [{"url": "https://cdn.example/image.png"}]})
    image = await generate_image_bytes(
        gateway,
        prompt="A neon city",
        width=1024,
        height=576,
        provider="fal",
        model="flux-pro",
    )
    assert image.data == PNG_BYTES
    assert gateway.calls[0]["width"] == 1024


def test_save_and_read_round_trip(tmp_path) -> None:
    session_id = uuid4()
    asset_id = uuid4()
    reference = save_asset_bytes(
        tmp_path,
        session_id=session_id,
        asset_id=asset_id,
        extension="PNG",
        data=PNG_BYTES,
    )
    assert reference == f"{session_id}/{asset_id}.png"
    assert read_asset_bytes(tmp_path, reference) == PNG_BYTES
    assert mime_for_reference(reference) == "image/png"


def test_storage_rejects_traversal(tmp_path) -> None:
    with pytest.raises(ExternalServiceError):
        save_asset_bytes(
            tmp_path,
            session_id="../escape",
            asset_id=uuid4(),
            extension=".png",
            data=PNG_BYTES,
        )
    with pytest.raises(ExternalServiceError):
        read_asset_bytes(tmp_path, "../outside.png")


def test_extension_validation() -> None:
    assert normalise_extension("PNG") == ".png"
    with pytest.raises(ExternalServiceError):
        normalise_extension(".exe")


@pytest.mark.asyncio
async def test_download_rejects_non_http_urls() -> None:
    with pytest.raises(ExternalServiceError):
        await download_image("file:///etc/passwd")


def test_transparent_asset_is_trimmed_to_the_subject() -> None:
    from io import BytesIO

    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 20, 149, 79), fill=(255, 0, 255, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    trimmed, extension, width, height = trim_transparent_asset(
        buffer.getvalue(),
        ".png",
    )

    assert extension == ".png"
    assert (width, height) == (104, 64)
    with Image.open(BytesIO(trimmed)) as result:
        assert result.mode == "RGBA"
        assert result.size == (104, 64)


def test_opaque_asset_is_not_trimmed() -> None:
    from io import BytesIO

    from PIL import Image

    image = Image.new("RGB", (64, 32), (10, 20, 30))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    original = buffer.getvalue()

    trimmed, extension, width, height = trim_transparent_asset(original, ".png")

    assert trimmed == original
    assert extension == ".png"
    assert width is None and height is None
