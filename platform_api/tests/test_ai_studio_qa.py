"""Design QA retry-loop tests."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.qa import design_with_qa
from platform_api.ai.studio import qa
from platform_api.ai.studio.models import AiStudioMode, AiStudioValidation
from platform_api.exceptions import ValidationError

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
    "nodeTypes": [
        {
            "id": "media",
            "animatablePaths": ["transform.x", "transform.y", "transform.z"],
            "parameters": [{"id": "channel.fitToScreen"}],
        },
        {
            "id": "effects",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.bands",
                "behaviour.scale",
                "behaviour.feather",
                "transform.x",
                "transform.y",
                "transform.z",
                "channel.circleSize",
            ],
            "parameters": [
                {"id": "behaviour.type"},
                {"id": "behaviour.draw"},
                {"id": "behaviour.fillStyle"},
                {"id": "behaviour.mirror"},
                {"id": "channel.circleColor"},
            ],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [],
}


def design_payload(spectrum_type: str = "Circle") -> str:
    return json.dumps(
        {
            "canvas": {"width": 1920, "height": 1080, "aspect": "16:9", "fps": 30},
            "background": "#05070d",
            "layers": [
                {
                    "id": "spectrum",
                    "name": "Bass ring",
                    "role": "spectrum",
                    "nodeKind": "effects",
                    "order": 0,
                    "rect": {"x": 0.3, "y": 0.3, "width": 0.4, "height": 0.4},
                }
            ],
            "palette": ["#8B5CF6"],
            "spectrum": {
                "type": spectrum_type,
                "rect": {"x": 0.3, "y": 0.3, "width": 0.4, "height": 0.4},
                "bands": 64,
                "colors": ["#8B5CF6"],
            },
            "effects": [],
            "audioReactive": True,
        }
    )


class SequenceGateway:
    def __init__(self, contents: list[str]) -> None:
        self.contents = contents
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        return {"choices": [{"message": {"content": self.contents[index]}}]}


def brief() -> CreativeBrief:
    return CreativeBrief(style="Neon", subject="Ring", spectrum="Circle")


@pytest.mark.asyncio
async def test_valid_design_returns_on_the_first_attempt() -> None:
    gateway = SequenceGateway([design_payload()])
    design, plan = await design_with_qa(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        capabilities=CAPABILITIES,
        gateway=gateway,
    )
    assert design.spectrum is not None
    assert plan.validation.ok is True
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_invalid_spectrum_is_repaired_on_retry() -> None:
    gateway = SequenceGateway([design_payload("Radial"), design_payload("Circle")])
    design, plan = await design_with_qa(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        capabilities=CAPABILITIES,
        gateway=gateway,
    )
    assert design.spectrum is not None
    assert design.spectrum.type == "Circle"
    assert plan.validation.ok is True
    assert len(gateway.calls) == 2

    second_user = gateway.calls[1]["messages"][1]["content"]
    payload = json.loads(second_user)
    assert payload["compositionContext"]["repair"]["attempt"] == 1
    assert payload["compositionContext"]["repair"]["issues"]
    assert "Circle" in second_user


@pytest.mark.asyncio
async def test_plan_errors_trigger_a_repair_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_build = qa.build_plan
    calls = {"count": 0}

    def flaky_build(**kwargs: Any):
        calls["count"] += 1
        plan = real_build(**kwargs)
        if calls["count"] == 1:
            plan.validation = AiStudioValidation(
                ok=False,
                issues=[
                    {
                        "code": "PLAN_NODE_KIND",
                        "severity": "error",
                        "message": "Unsupported native node kind: magic",
                    }
                ],
            )
        return plan

    monkeypatch.setattr(qa, "build_plan", flaky_build)
    gateway = SequenceGateway([design_payload(), design_payload()])
    design, plan = await design_with_qa(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        capabilities=CAPABILITIES,
        gateway=gateway,
    )
    assert plan.validation.ok is True
    assert calls["count"] == 2
    payload = json.loads(gateway.calls[1]["messages"][1]["content"])
    assert (
        payload["compositionContext"]["repair"]["issues"][0]["code"]
        == "PLAN_NODE_KIND"
    )


@pytest.mark.asyncio
async def test_exhausted_attempts_raise_with_details() -> None:
    gateway = SequenceGateway([design_payload("Radial")])
    with pytest.raises(ValidationError) as error:
        await design_with_qa(
            session_id=uuid4(),
            intent=AiStudioMode.GENERATE,
            brief=brief(),
            capabilities=CAPABILITIES,
            gateway=gateway,
            max_attempts=2,
        )
    assert error.value.details["attempts"] == 2
    assert error.value.details["issues"]
    assert len(gateway.calls) == 2


@pytest.mark.asyncio
async def test_rejects_non_positive_attempts() -> None:
    with pytest.raises(ValueError):
        await design_with_qa(
            session_id=uuid4(),
            intent=AiStudioMode.GENERATE,
            brief=brief(),
            capabilities=CAPABILITIES,
            gateway=SequenceGateway([design_payload()]),
            max_attempts=0,
        )
