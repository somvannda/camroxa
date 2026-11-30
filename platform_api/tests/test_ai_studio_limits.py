"""Plan and payload limit tests."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.prompt import (
    CreativeAssetRequest,
    CreativeBrief,
)
from platform_api.ai.studio.limits import (
    StudioLimits,
    enforce_payload_limits,
    enforce_plan_limits,
    get_studio_limits,
)
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import build_plan
from platform_api.exceptions import ValidationError

CAPABILITIES = {
    "registryVersion": "editor:1:limits",
    "nodeTypes": [
        {
            "id": "media",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
                "behaviour.feather",
                "transform.x",
                "transform.y",
                "transform.z",
            ],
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


def make_design() -> CompositionDesign:
    return CompositionDesign(
        canvas=DesignCanvas(width=1920, height=1080, aspect="16:9", fps=30),
        background="#05070d",
        layers=[
            DesignLayer(
                id="background",
                name="Background",
                role="background",
                node_kind="media",
                order=0,
                rect=NormalizedRect(x=0, y=0, width=1, height=1),
            ),
            DesignLayer(
                id="spectrum",
                name="Bass ring",
                role="spectrum",
                node_kind="effects",
                order=1,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            ),
        ],
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
        ),
        audio_reactive=True,
    )


def make_brief(assets: int = 0) -> CreativeBrief:
    return CreativeBrief(
        style="Neon",
        subject="Ring",
        asset_requests=[
            CreativeAssetRequest(
                name=f"Asset {index}",
                category="background",
                prompt="neon",
            )
            for index in range(assets)
        ],
    )


def plan_with(limits: StudioLimits, *, assets: int = 0):
    design = make_design()
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(assets),
        design=design,
        capabilities=CAPABILITIES,
        limits=limits,
    )
    enforce_plan_limits(plan, design, limits)
    return plan


def violations(error: pytest.ExceptionInfo[ValidationError]) -> set[str]:
    return {
        entry["code"] for entry in error.value.details["violations"]
    }


def test_default_limits_accept_a_normal_plan() -> None:
    plan = plan_with(get_studio_limits())
    assert plan.stages


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"max_plan_stages": 3}, "TOO_MANY_STAGES"),
        ({"max_plan_commands": 2}, "TOO_MANY_COMMANDS"),
        ({"max_stage_commands": 1}, "TOO_MANY_STAGE_COMMANDS"),
        ({"max_layers": 1}, "TOO_MANY_LAYERS"),
        ({"max_plan_bytes": 64}, "PLAN_TOO_LARGE"),
    ],
)
def test_plan_limits_fail_closed(overrides: dict, code: str) -> None:
    limits = replace(StudioLimits(), **overrides)
    with pytest.raises(ValidationError) as error:
        plan_with(limits)
    assert code in violations(error)
    assert error.value.details["violations"][0]["limit"] == overrides[next(iter(overrides))]


def test_asset_limit_counts_planned_assets() -> None:
    limits = replace(StudioLimits(), max_plan_assets=1)
    with pytest.raises(ValidationError) as error:
        plan_with(limits, assets=2)
    assert "TOO_MANY_ASSETS" in violations(error)


def test_payload_limits_reject_oversized_inputs() -> None:
    limits = replace(
        StudioLimits(),
        max_capabilities_bytes=64,
        max_composition_bytes=64,
    )
    enforce_payload_limits(
        capabilities={"a": 1},
        composition={"b": 2},
        limits=limits,
    )
    with pytest.raises(ValidationError) as error:
        enforce_payload_limits(
            capabilities={"nodeTypes": ["x" * 200]},
            composition=None,
            limits=limits,
        )
    assert error.value.details["field"] == "capabilities"


def test_environment_overrides_are_clamped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_STUDIO_MAX_PLAN_STAGES", "7")
    monkeypatch.setenv("AI_STUDIO_MAX_TASK_COST_USD", "-2")
    monkeypatch.setenv("AI_STUDIO_MAX_TEXT_CALLS", "not-a-number")
    limits = get_studio_limits()
    assert limits.max_plan_stages == 7
    assert limits.max_task_cost_usd == 0.0
    assert limits.max_text_calls == 6
