"""AI Studio per-call credit billing tests."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.studio.billing import (
    IMAGE_OPERATION,
    TEXT_OPERATION,
    BillingTextGateway,
    StudioBilling,
)
from platform_api.exceptions import InsufficientCreditsError


class FakeCreditService:
    def __init__(self, *, balance: int = 1_000) -> None:
        self.balance = balance
        self.deductions: list[tuple[int, str]] = []
        self.refunds: list[tuple[int, str]] = []

    async def deduct(
        self,
        user_id: str,
        amount: int,
        reason: str,
        ref_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        _ = user_id, metadata
        if amount > self.balance:
            return False
        self.balance -= amount
        self.deductions.append((amount, ref_id))
        return True

    async def refund(
        self,
        user_id: str,
        amount: int,
        reason: str,
        ref_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        _ = user_id, metadata
        self.balance += amount
        self.refunds.append((amount, ref_id))


class FakePricingService:
    def __init__(self, prices: dict[str, int]) -> None:
        self.prices = prices

    async def get_price(
        self,
        ai_service: str,
        operation_type: str,
        sub_model: str | None = None,
    ) -> int:
        _ = ai_service, sub_model
        return self.prices[operation_type]


def make_billing(
    *,
    balance: int = 1_000,
    prices: dict[str, int] | None = None,
) -> tuple[StudioBilling, FakeCreditService]:
    credit = FakeCreditService(balance=balance)
    billing = StudioBilling(
        credit_service=credit,
        pricing_service=FakePricingService(
            prices or {TEXT_OPERATION: 10, IMAGE_OPERATION: 400}
        ),
        user_id=uuid4(),
        task_id=uuid4(),
    )
    return billing, credit


@pytest.mark.asyncio
async def test_charges_each_call_and_tracks_totals() -> None:
    billing, credit = make_billing()
    await billing.charge(
        operation=TEXT_OPERATION,
        provider="deepseek",
        model="deepseek-v4-flash",
        reason="text",
    )
    await billing.charge(
        operation=TEXT_OPERATION,
        provider="deepseek",
        model="deepseek-v4-flash",
        reason="text",
    )
    await billing.charge(
        operation=IMAGE_OPERATION,
        provider="fal",
        model="flux-pro",
        reason="image",
    )
    assert billing.total_credits == 420
    assert billing.call_counts == {TEXT_OPERATION: 2, IMAGE_OPERATION: 1}
    assert credit.balance == 580
    assert len(credit.deductions) == 3


@pytest.mark.asyncio
async def test_insufficient_credits_blocks_before_provider_call() -> None:
    billing, credit = make_billing(balance=5)
    with pytest.raises(InsufficientCreditsError) as error:
        await billing.charge(
            operation=TEXT_OPERATION,
            provider="deepseek",
            model="deepseek-v4-flash",
            reason="text",
        )
    assert error.value.details["required"] == 10
    assert billing.total_credits == 0
    assert credit.balance == 5


@pytest.mark.asyncio
async def test_refund_all_returns_every_charge() -> None:
    billing, credit = make_billing()
    await billing.charge(
        operation=TEXT_OPERATION,
        provider="deepseek",
        model="deepseek-v4-flash",
        reason="text",
    )
    await billing.charge(
        operation=IMAGE_OPERATION,
        provider="fal",
        model="flux-pro",
        reason="image",
    )
    await billing.refund_all(reason="task_failed")
    assert billing.total_credits == 0
    assert credit.balance == 1_000
    assert len(credit.refunds) == 2


class FlakyTextGateway:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider down")
        return {"choices": [{"message": {"content": "{}"}}]}


@pytest.mark.asyncio
async def test_text_wrapper_refunds_a_failed_call() -> None:
    billing, credit = make_billing()
    gateway = BillingTextGateway(FlakyTextGateway(fail=True), billing)
    with pytest.raises(RuntimeError):
        await gateway.chat_completion(
            provider="deepseek",
            model="deepseek-v4-flash",
            messages=[],
        )
    assert billing.total_credits == 0
    assert credit.balance == 1_000


@pytest.mark.asyncio
async def test_text_wrapper_keeps_a_successful_charge() -> None:
    billing, credit = make_billing()
    gateway = BillingTextGateway(FlakyTextGateway(), billing)
    await gateway.chat_completion(
        provider="deepseek",
        model="deepseek-v4-flash",
        messages=[],
    )
    assert billing.total_credits == 10
    assert credit.balance == 990


@pytest.mark.asyncio
async def test_zero_priced_calls_are_free() -> None:
    billing, credit = make_billing(prices={TEXT_OPERATION: 0})
    charge = await billing.charge(
        operation=TEXT_OPERATION,
        provider="deepseek",
        model="deepseek-v4-flash",
        reason="text",
    )
    assert charge is None
    assert billing.total_credits == 0
    assert credit.deductions == []
