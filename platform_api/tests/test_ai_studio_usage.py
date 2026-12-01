"""Usage tracking, cost estimation and budget tests."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from platform_api.ai.studio.limits import StudioLimits
from platform_api.ai.studio.models import AiStudioUsageTotals
from platform_api.ai.studio.usage import (
    UsageRecord,
    UsageTrackingGateway,
    enforce_user_budget,
    estimate_cost,
    estimate_tokens,
    price_per_1k_tokens,
)
from platform_api.exceptions import QuotaExceededError


class InnerGateway:
    def __init__(
        self,
        response: dict[str, Any] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response or {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def make_limits(**overrides: Any) -> StudioLimits:
    return replace(StudioLimits(), **overrides)


def call(gateway: UsageTrackingGateway) -> Any:
    return gateway.chat_completion(
        provider="deepseek",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "hello"}],
    )


def test_reads_price_from_registry_cost_tier() -> None:
    assert price_per_1k_tokens("deepseek", "deepseek-v4-flash") == pytest.approx(0.0014)
    assert price_per_1k_tokens("deepseek", "deepseek-v4-pro") == pytest.approx(0.0055)
    assert price_per_1k_tokens("nope", "nope") == 0.0


def test_cost_estimate_uses_total_tokens() -> None:
    assert estimate_cost("deepseek", "deepseek-v4-flash", 100, 50) == pytest.approx(
        0.00021
    )
    assert estimate_cost("nope", "nope", 100, 50) == 0.0


def test_token_estimate_from_text() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("x" * 400) == 100


@pytest.mark.asyncio
async def test_records_provider_usage_and_cost() -> None:
    inner = InnerGateway()
    recorded: list[UsageRecord] = []

    async def on_record(record: UsageRecord) -> None:
        recorded.append(record)

    gateway = UsageTrackingGateway(inner, limits=make_limits(), on_record=on_record)
    await call(gateway)

    assert gateway.calls == 1
    totals = gateway.totals()
    assert totals.calls == 1
    assert totals.input_tokens == 100
    assert totals.output_tokens == 50
    assert totals.cost == pytest.approx(0.00021)
    assert recorded[0].metadata["estimatedTokens"] is False
    assert recorded[0].latency_ms is not None


@pytest.mark.asyncio
async def test_estimates_tokens_without_a_usage_block() -> None:
    inner = InnerGateway(
        {
            "choices": [{"message": {"content": "y" * 40}}],
        }
    )
    gateway = UsageTrackingGateway(inner, limits=make_limits())
    await gateway.chat_completion(
        provider="deepseek",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "x" * 400}],
    )
    assert gateway.input_tokens == 100
    assert gateway.output_tokens == 10
    assert gateway.records[0].metadata["estimatedTokens"] is True


@pytest.mark.asyncio
async def test_call_cap_stops_before_the_next_provider_call() -> None:
    inner = InnerGateway()
    gateway = UsageTrackingGateway(inner, limits=make_limits(max_text_calls=1))
    await call(gateway)
    with pytest.raises(QuotaExceededError) as error:
        await call(gateway)
    assert error.value.details["limit"] == 1
    assert len(inner.calls) == 1


@pytest.mark.asyncio
async def test_task_cost_cap_records_then_fails() -> None:
    inner = InnerGateway()
    gateway = UsageTrackingGateway(
        inner,
        limits=make_limits(max_task_cost_usd=0.00001),
    )
    with pytest.raises(QuotaExceededError) as error:
        await call(gateway)
    assert error.value.details["limit"] == 0.00001
    assert error.value.details["cost"] > 0
    assert gateway.calls == 1


@pytest.mark.asyncio
async def test_provider_error_is_not_recorded() -> None:
    inner = InnerGateway(error=RuntimeError("provider down"))
    gateway = UsageTrackingGateway(inner, limits=make_limits())
    with pytest.raises(RuntimeError):
        await call(gateway)
    assert gateway.calls == 0


def test_user_budget_is_enforced() -> None:
    limits = make_limits(max_user_cost_usd=1.0)
    enforce_user_budget(AiStudioUsageTotals(cost=0.5), limits)
    with pytest.raises(QuotaExceededError) as error:
        enforce_user_budget(AiStudioUsageTotals(cost=2.0), limits)
    assert error.value.details["scope"] == "user"
