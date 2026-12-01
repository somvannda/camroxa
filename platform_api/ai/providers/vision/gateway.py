"""Vision / multimodal adapter for reference-image analysis.

The text gateway already owns provider routing, key pools and timeouts; this
adapter only builds OpenAI-compatible multimodal messages and validates the
reference image before sending it.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Protocol

from platform_api.ai.parsing.response_parser import extract_chat_content
from platform_api.ai.registry import resolve_vision_model
from platform_api.exceptions import ExternalServiceError, ValidationError

MAX_REFERENCE_BYTES = 12 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/gif",
}

DEFAULT_SYSTEM_PROMPT = """You analyse a reference screenshot for a music
visualizer editor. Describe only what is visible: layout, layers, typography,
colours, spectrum shape, effects, depth and spacing. Do not invent controls or
assets that are not visible. Return concise structured notes."""


class TextGatewayProtocol(Protocol):
    async def chat_completion(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.7,
        max_tokens: int = 2048,
        prefer_json: bool = False,
    ) -> dict[str, Any]: ...


@dataclass(slots=True)
class VisionDescription:
    content: str
    provider: str
    model: str


def validate_reference_image(image_data_url: str) -> tuple[str, bytes]:
    """Return (mime, bytes) for a base64 image data URL."""
    if not isinstance(image_data_url, str) or not image_data_url.startswith("data:"):
        raise ValidationError("The reference image must be a data URL.")
    header, separator, payload = image_data_url.partition(",")
    if not separator or ";base64" not in header:
        raise ValidationError("The reference image must be base64 encoded.")
    mime = header[len("data:") :].split(";", 1)[0].strip().lower()
    if mime not in ALLOWED_IMAGE_TYPES:
        raise ValidationError(
            "The reference image type is not supported.",
            details={"mime": mime},
        )
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValidationError("The reference image is not valid base64.") from error
    if not data:
        raise ValidationError("The reference image is empty.")
    if len(data) > MAX_REFERENCE_BYTES:
        raise ValidationError(
            "The reference image is too large.",
            details={"bytes": len(data), "limit": MAX_REFERENCE_BYTES},
        )
    return mime, data


def build_vision_messages(
    *,
    image_data_url: str,
    prompt: str,
    system_prompt: str | None = None,
    detail: str = "high",
) -> list[dict[str, Any]]:
    return [
        {
            "role": "system",
            "content": system_prompt or DEFAULT_SYSTEM_PROMPT,
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {
                        "url": image_data_url,
                        "detail": detail,
                    },
                },
            ],
        },
    ]


async def describe_reference_image(
    *,
    gateway: TextGatewayProtocol,
    image_data_url: str,
    prompt: str,
    system_prompt: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 1_600,
    detail: str = "high",
) -> VisionDescription:
    validate_reference_image(image_data_url)
    try:
        chosen_provider, chosen_model = resolve_vision_model(provider, model)
    except LookupError as error:
        raise ExternalServiceError(
            "No vision-capable model is configured.",
            is_retryable=False,
        ) from error

    response = await gateway.chat_completion(
        provider=chosen_provider,
        model=chosen_model,
        messages=build_vision_messages(
            image_data_url=image_data_url,
            prompt=prompt,
            system_prompt=system_prompt,
            detail=detail,
        ),
        temperature=temperature,
        max_tokens=max_tokens,
    )
    content = extract_chat_content(response)
    if not content:
        raise ExternalServiceError(
            "The vision model returned an empty description.",
            is_retryable=True,
            details={"provider": chosen_provider, "model": chosen_model},
        )
    return VisionDescription(
        content=content,
        provider=chosen_provider,
        model=chosen_model,
    )


class VisionProviderGateway:
    """Small adapter bound to the shared text gateway."""

    def __init__(self, text_gateway: TextGatewayProtocol) -> None:
        self._text_gateway = text_gateway

    async def describe(
        self,
        *,
        image_data_url: str,
        prompt: str,
        system_prompt: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1_600,
        detail: str = "high",
    ) -> VisionDescription:
        return await describe_reference_image(
            gateway=self._text_gateway,
            image_data_url=image_data_url,
            prompt=prompt,
            system_prompt=system_prompt,
            provider=provider,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            detail=detail,
        )
