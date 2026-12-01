"""AI Studio admin-routing tests."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.studio.billing import TEXT_OPERATION, StudioBilling
from platform_api.ai.studio.routing import (
    IMAGE_ROUTE,
    TEXT_ROUTE,
    VISION_ROUTE,
    RoutedTextGateway,
    RoutedVisionGateway,
    StudioRouting,
)


class Route:
    def __init__(self, provider: str, sub_model: str | None) -> None:
        self.provider = provider
        self.sub_model = sub_model


class FakeRouter:
    def __init__(self) -> None:
        self.text_chain_calls: list[str] = []
        self.image_chain_calls: list[str] = []

    async def resolve_text_chain(self, operation: str):
        self.text_chain_calls.append(operation)
        if operation == TEXT_ROUTE:
            return [Route("openai", "gpt-4o-mini"), Route("deepseek", "deepseek-chat")]
        if operation == VISION_ROUTE:
            return [
                Route("deepseek", "deepseek-chat"),
                Route("openai", "gpt-4o"),
            ]
        return []

    async def resolve_image_chain(self, operation: str):
        self.image_chain_calls.append(operation)
        return [Route("slai", "cx/gpt-image-2.5"), Route("fal", "flux-pro")]


class FakeTextGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def chat_completion_with_fallback(self, **kwargs: Any):
        self.calls.append(kwargs)
        return {"choices": [{"message": {"content": "{}"}}]}


class FakeVisionGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def describe(self, **kwargs: Any):
        self.calls.append(kwargs)
        from platform_api.ai.providers.vision.gateway import VisionDescription

        return VisionDescription(content="ok", provider="openai", model="gpt-4o")


class FakeCredit:
    def __init__(self) -> None:
        self.deductions: list[int] = []

    async def deduct(self, user_id, amount, reason, ref_id, metadata=None):
        _ = user_id, reason, ref_id, metadata
        self.deductions.append(amount)
        return True

    async def refund(self, *args, **kwargs) -> None:
        return None


class FakePricing:
    async def get_price(self, ai_service, operation_type, sub_model=None):
        _ = ai_service, sub_model
        return 100 if operation_type == TEXT_OPERATION else 200


def billing() -> StudioBilling:
    return StudioBilling(
        credit_service=FakeCredit(),
        pricing_service=FakePricing(),
        user_id=uuid4(),
        task_id=uuid4(),
    )


@pytest.mark.asyncio
async def test_text_routing_uses_admin_chain() -> None:
    router = FakeRouter()
    routing = StudioRouting(router)
    gateway = FakeTextGateway()
    routed = RoutedTextGateway(
        gateway=gateway,
        routing=routing,
        billing=billing(),
    )
    result = await routed.chat_completion(
        provider="deepseek",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "hi"}],
        prefer_json=True,
    )
    assert result["choices"]
    call = gateway.calls[0]
    assert call["provider_chain"] == [
        ("openai", "gpt-4o-mini"),
        ("deepseek", "deepseek-chat"),
    ]
    assert call["prefer_json"] is True
    assert router.text_chain_calls == [TEXT_ROUTE]


@pytest.mark.asyncio
async def test_vision_routing_skips_non_vision_models() -> None:
    routing = StudioRouting(FakeRouter())
    gateway = FakeVisionGateway()
    routed = RoutedVisionGateway(
        gateway=gateway,
        routing=routing,
        billing=billing(),
    )
    await routed.describe(image_data_url="data:image/png;base64,AA", prompt="describe")
    assert gateway.calls[0]["provider"] == "openai"
    assert gateway.calls[0]["model"] == "gpt-4o"


@pytest.mark.asyncio
async def test_image_routing_uses_primary_assignment() -> None:
    router = FakeRouter()
    routing = StudioRouting(router)
    route = await routing.image()
    assert route.provider == "slai"
    assert route.model == "cx/gpt-image-2.5"
    assert router.image_chain_calls == [IMAGE_ROUTE]
