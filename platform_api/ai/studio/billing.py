"""Per-call credit billing for AI Studio.

A single build can call several models (brief, design, QA repair, vision, one or
more images). Each provider call is priced and deducted before it runs; a failed
call is refunded, and the orchestrator refunds every remaining charge if the
task fails or is cancelled.

Prices come from the admin ``credit_pricing`` table:
- ``ai_studio_text``   per text call
- ``ai_studio_vision`` per reference-image call
- ``visualizer_asset`` per generated image
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from platform_api.exceptions import InsufficientCreditsError

TEXT_OPERATION = "ai_studio_text"
VISION_OPERATION = "ai_studio_vision"
IMAGE_OPERATION = "visualizer_asset"


class CreditServiceProtocol(Protocol):
    async def deduct(
        self,
        user_id: str,
        amount: int,
        reason: str,
        ref_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> bool: ...

    async def refund(
        self,
        user_id: str,
        amount: int,
        reason: str,
        ref_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...


class PricingServiceProtocol(Protocol):
    async def get_price(
        self,
        ai_service: str,
        operation_type: str,
        sub_model: str | None = None,
    ) -> int: ...


@dataclass(slots=True)
class CreditCharge:
    operation: str
    provider: str
    model: str
    credits: int
    ref_id: str
    refunded: bool = False


@dataclass(slots=True)
class StudioBilling:
    credit_service: CreditServiceProtocol
    pricing_service: PricingServiceProtocol
    user_id: UUID
    task_id: UUID
    charges: list[CreditCharge] = field(default_factory=list)
    _sequence: int = 0

    async def charge(
        self,
        *,
        operation: str,
        provider: str,
        model: str | None,
        reason: str,
    ) -> CreditCharge | None:
        price = await self.pricing_service.get_price(
            provider,
            operation,
            model,
        )
        if price <= 0:
            return None
        self._sequence += 1
        ref_id = f"{self.task_id}:credit:{self._sequence}"
        metadata = {
            "operation": operation,
            "provider": provider,
            "model": model or "",
        }
        success = await self.credit_service.deduct(
            str(self.user_id),
            price,
            reason,
            ref_id,
            metadata=metadata,
        )
        if not success:
            raise InsufficientCreditsError(
                "Not enough credits for this AI Studio build.",
                details={
                    "required": price,
                    "operation": operation,
                    "provider": provider,
                    "model": model,
                },
            )
        charge = CreditCharge(
            operation=operation,
            provider=provider,
            model=model or "",
            credits=price,
            ref_id=ref_id,
        )
        self.charges.append(charge)
        return charge

    async def refund(self, charge: CreditCharge, *, reason: str) -> None:
        if charge.refunded:
            return
        charge.refunded = True
        await self.credit_service.refund(
            str(self.user_id),
            charge.credits,
            reason,
            charge.ref_id,
            metadata={
                "operation": charge.operation,
                "provider": charge.provider,
                "model": charge.model,
            },
        )

    async def refund_all(self, *, reason: str) -> None:
        for charge in reversed(self.charges):
            await self.refund(charge, reason=reason)

    @property
    def total_credits(self) -> int:
        return sum(
            charge.credits for charge in self.charges if not charge.refunded
        )

    @property
    def call_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for charge in self.charges:
            if charge.refunded:
                continue
            counts[charge.operation] = counts.get(charge.operation, 0) + 1
        return counts


class BillingTextGateway:
    """Text gateway decorator that charges each call and refunds failures."""

    def __init__(self, gateway: Any, billing: StudioBilling) -> None:
        self._gateway = gateway
        self._billing = billing

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        provider = str(kwargs.get("provider") or "")
        model = str(kwargs.get("model") or "")
        charge = await self._billing.charge(
            operation=TEXT_OPERATION,
            provider=provider,
            model=model,
            reason="AI Studio text",
        )
        try:
            return await self._gateway.chat_completion(**kwargs)
        except Exception:
            if charge is not None:
                await self._billing.refund(charge, reason="ai_studio_text_failed")
            raise
