"""Studio model routing.

AI Studio no longer hardcodes which provider serves text, vision or images.
It asks the existing admin AI Routing assignments for the studio operations and
uses the configured fallback chains for text. Admin can change models without a
code deploy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from platform_api.ai.registry import resolve_vision_model, supports_vision
from platform_api.ai.studio.billing import (
    TEXT_OPERATION,
    VISION_OPERATION,
    CreditCharge,
    StudioBilling,
)
from platform_api.ai.providers.text.gateway import get_executed_text

TEXT_ROUTE = "ai_studio_text"
VISION_ROUTE = "ai_studio_vision"
IMAGE_ROUTE = "visualizer_asset"


@dataclass(frozen=True, slots=True)
class StudioRoute:
    provider: str
    model: str | None


class StudioRouting:
    def __init__(self, router: Any) -> None:
        self._router = router
        self._text_chain_cache: list[StudioRoute] | None = None
        self._vision_cache: StudioRoute | None = None
        self._image_cache: StudioRoute | None = None

    async def text_chain(self) -> list[StudioRoute]:
        if self._text_chain_cache is None:
            chain = await self._router.resolve_text_chain(TEXT_ROUTE)
            self._text_chain_cache = [
                StudioRoute(provider=item.provider, model=item.sub_model)
                for item in chain
            ]
        return self._text_chain_cache

    async def vision(self) -> StudioRoute:
        if self._vision_cache is not None:
            return self._vision_cache
        try:
            chain = await self._router.resolve_text_chain(VISION_ROUTE)
        except Exception:
            chain = []
        for item in chain:
            if supports_vision(item.provider, item.sub_model):
                self._vision_cache = StudioRoute(
                    provider=item.provider, model=item.sub_model
                )
                return self._vision_cache
        provider, model = resolve_vision_model(None, None)
        self._vision_cache = StudioRoute(provider=provider, model=model)
        return self._vision_cache

    async def image(self) -> StudioRoute:
        if self._image_cache is not None:
            return self._image_cache
        chain = await self._router.resolve_image_chain(IMAGE_ROUTE)
        if not chain:
            raise LookupError("No image provider is configured for AI Studio.")
        first = chain[0]
        self._image_cache = StudioRoute(
            provider=first.provider, model=first.sub_model
        )
        return self._image_cache


class RoutedTextGateway:
    """Text gateway that follows the admin AI Routing text chain."""

    def __init__(
        self,
        *,
        gateway: Any,
        routing: StudioRouting,
        billing: StudioBilling | None = None,
    ) -> None:
        self._gateway = gateway
        self._routing = routing
        self._billing = billing
        self.last_provider: str | None = None
        self.last_model: str | None = None

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        chain = await self._routing.text_chain()
        if not chain:
            raise LookupError("No text provider is configured for AI Studio.")
        primary = chain[0]
        charge: CreditCharge | None = None
        if self._billing is not None:
            charge = await self._billing.charge(
                operation=TEXT_OPERATION,
                provider=primary.provider,
                model=primary.model,
                reason="AI Studio text",
            )
        try:
            response = await self._gateway.chat_completion_with_fallback(
                provider_chain=[
                    (route.provider, route.model) for route in chain
                ],
                messages=kwargs.get("messages") or [],
                temperature=float(kwargs.get("temperature", 0.7)),
                max_tokens=int(kwargs.get("max_tokens", 2048)),
                prefer_json=bool(kwargs.get("prefer_json", False)),
                draft=bool(kwargs.get("draft", False)),
            )
        except Exception:
            if self._billing is not None and charge is not None:
                await self._billing.refund(
                    charge,
                    reason="ai_studio_text_failed",
                )
            raise
        executed = get_executed_text()
        self.last_provider = executed[0] if executed else primary.provider
        self.last_model = (executed[1] if executed else primary.model) or ""
        return response


class RoutedVisionGateway:
    """Vision adapter that uses the admin ``ai_studio_vision`` assignment."""

    def __init__(
        self,
        *,
        gateway: Any,
        routing: StudioRouting,
        billing: StudioBilling | None = None,
    ) -> None:
        self._gateway = gateway
        self._routing = routing
        self._billing = billing

    async def describe(self, **kwargs: Any):
        route = await self._routing.vision()
        charge: CreditCharge | None = None
        if self._billing is not None:
            charge = await self._billing.charge(
                operation=VISION_OPERATION,
                provider=route.provider,
                model=route.model,
                reason="AI Studio vision",
            )
        try:
            return await self._gateway.describe(
                provider=route.provider,
                model=route.model,
                **kwargs,
            )
        except Exception:
            if self._billing is not None and charge is not None:
                await self._billing.refund(
                    charge,
                    reason="ai_studio_vision_failed",
                )
            raise
