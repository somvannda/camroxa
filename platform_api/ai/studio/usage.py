"""Provider usage tracking and cost estimation.

The gateway decorator records one row per text call without changing any agent
signature. Cost is derived from the model registry cost tier and is an estimate,
not a billing source. When a provider omits a usage block, token counts are
estimated from the message text and marked in metadata.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from platform_api.ai.registry import get_text_model_spec
from platform_api.ai.studio.limits import StudioLimits
from platform_api.ai.studio.models import AiStudioUsageTotals
from platform_api.exceptions import QuotaExceededError

_COST_TIER = re.compile(r"~?\$([0-9]+(?:\.[0-9]+)?)\s*/\s*1K")


@dataclass(slots=True)
class UsageRecord:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    latency_ms: int | None = None
    kind: str = "text"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "provider": self.provider,
            "model": self.model,
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "cost": self.cost,
            "latencyMs": self.latency_ms,
            "metadata": self.metadata,
        }


def price_per_1k_tokens(provider: str, model: str) -> float:
    """USD per 1K tokens parsed from the registry cost tier; 0 when unknown."""
    spec = get_text_model_spec(provider, model)
    if spec is None:
        return 0.0
    match = _COST_TIER.search(spec.cost_tier or "")
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:
        return 0.0


def estimate_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    price = price_per_1k_tokens(provider, model)
    if price <= 0:
        return 0.0
    tokens = max(0, input_tokens) + max(0, output_tokens)
    return round(tokens / 1_000 * price, 6)


def estimate_tokens(text: Any) -> int:
    if not isinstance(text, str) or not text:
        return 0
    return max(1, len(text) // 4)


def _usage_counts(
    response: dict[str, Any],
    messages: Any,
) -> tuple[int, int, bool]:
    usage = response.get("usage")
    if isinstance(usage, dict):
        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        completion = usage.get("completion_tokens", usage.get("output_tokens"))
        if isinstance(prompt, (int, float)) or isinstance(completion, (int, float)):
            return (
                int(prompt or 0),
                int(completion or 0),
                False,
            )

    input_tokens = 0
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict):
                input_tokens += estimate_tokens(message.get("content"))
    output_tokens = 0
    choices = response.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict):
            output_tokens = estimate_tokens(message.get("content"))
    return input_tokens, output_tokens, True


RecordHandler = Callable[[UsageRecord], Awaitable[None]]


class UsageTrackingGateway:
    """Text gateway decorator that records usage and enforces task budgets."""

    def __init__(
        self,
        gateway: Any,
        *,
        limits: StudioLimits,
        on_record: RecordHandler | None = None,
    ) -> None:
        self._gateway = gateway
        self._limits = limits
        self._on_record = on_record
        self.records: list[UsageRecord] = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost = 0.0

    @property
    def calls(self) -> int:
        return len(self.records)

    def totals(self) -> AiStudioUsageTotals:
        return AiStudioUsageTotals(
            calls=self.calls,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cost=round(self.cost, 6),
        )

    def record_external(self, record: UsageRecord) -> None:
        """Account for work done outside this gateway (e.g. image generation)."""
        self.records.append(record)
        self.input_tokens += record.input_tokens
        self.output_tokens += record.output_tokens
        self.cost += record.cost

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        if self.calls >= self._limits.max_text_calls:
            raise QuotaExceededError(
                "This AI Studio task used all of its model calls.",
                details={
                    "limit": self._limits.max_text_calls,
                    "calls": self.calls,
                },
            )

        provider = str(kwargs.get("provider") or "")
        model = str(kwargs.get("model") or "")
        started = time.perf_counter()
        response = await self._gateway.chat_completion(**kwargs)
        latency_ms = int((time.perf_counter() - started) * 1000)
        provider = getattr(self._gateway, "last_provider", None) or provider
        model = getattr(self._gateway, "last_model", None) or model

        input_tokens, output_tokens, estimated = _usage_counts(
            response if isinstance(response, dict) else {},
            kwargs.get("messages"),
        )
        cost = estimate_cost(provider, model, input_tokens, output_tokens)
        record = UsageRecord(
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=cost,
            latency_ms=latency_ms,
            metadata={"estimatedTokens": estimated},
        )
        self.records.append(record)
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost += cost

        if self._on_record is not None:
            await self._on_record(record)

        if round(self.cost, 6) > self._limits.max_task_cost_usd:
            raise QuotaExceededError(
                "This AI Studio task exceeded its provider cost cap.",
                details={
                    "limit": self._limits.max_task_cost_usd,
                    "cost": round(self.cost, 6),
                },
            )
        return response if isinstance(response, dict) else {}


def enforce_session_budget(
    totals: AiStudioUsageTotals,
    limits: StudioLimits,
) -> None:
    if totals.cost > limits.max_session_cost_usd:
        raise QuotaExceededError(
            "This AI Studio session reached its cost cap.",
            details={
                "scope": "session",
                "limit": limits.max_session_cost_usd,
                "cost": round(totals.cost, 6),
            },
        )


def enforce_user_budget(
    totals: AiStudioUsageTotals,
    limits: StudioLimits,
) -> None:
    if totals.cost > limits.max_user_cost_usd:
        raise QuotaExceededError(
            "This account reached its AI Studio cost cap.",
            details={
                "scope": "user",
                "limit": limits.max_user_cost_usd,
                "cost": round(totals.cost, 6),
            },
        )
