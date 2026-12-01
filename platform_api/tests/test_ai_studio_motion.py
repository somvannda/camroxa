"""Keyframe and math motion automation tests."""

from __future__ import annotations

from uuid import uuid4

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.builders.motion import parse_motion
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import AUTOMATION_STAGE, build_plan

CAPABILITIES = {
    "registryVersion": "editor:1:motion",
    "nodeTypes": [
        {
            "id": "effects",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
                "behaviour.feather",
                "transform.rotation",
                "transform.x",
                "transform.y",
            ],
            "parameters": [
                {"id": "behaviour.type"},
                {"id": "behaviour.draw"},
                {"id": "behaviour.fillStyle"},
                {"id": "behaviour.mirror"},
                {"id": "channel.circleColor"},
            ],
        }
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [],
}


def design(*, with_spectrum: bool = True) -> CompositionDesign:
    return CompositionDesign(
        canvas=DesignCanvas(width=1920, height=1080, aspect="16:9", fps=30),
        background="#05070d",
        layers=[
            DesignLayer(
                id="spectrum",
                name="Bass ring",
                role="spectrum",
                node_kind="effects",
                order=0,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            )
        ],
        spectrum=(
            SpectrumDesign(
                type="Circle",
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            )
            if with_spectrum
            else None
        ),
        audio_reactive=True,
    )


def automations(options=None, *, with_spectrum: bool = True):
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring"),
        design=design(with_spectrum=with_spectrum),
        capabilities=CAPABILITIES,
        options=options,
    )
    return next(stage for stage in plan.stages if stage.id == AUTOMATION_STAGE).commands


def by_id(commands, command_id: str):
    return next(command for command in commands if command.get("id") == command_id)


def test_default_motion_adds_a_keyframe_fade() -> None:
    commands = automations()
    fade = by_id(commands, "automation-intro-fade:create")
    assert fade["type"] == "property"
    assert fade["target"] == {
        "kind": "node",
        "nodeId": "spectrum-node",
        "propertyId": "behaviour.opacity",
    }
    assert fade["keyframes"] == [
        {"t": 0.0, "value": 0.0, "easing": "easeOutCubic"},
        {"t": 0.7, "value": 100.0, "easing": "linear"},
    ]
    assert not any(
        command.get("id") == "automation-drift-rotation:create" for command in commands
    )


def test_drift_is_a_math_formula() -> None:
    commands = automations({"motion": "drift"})
    drift = by_id(commands, "automation-drift-rotation:create")
    assert drift["type"] == "math"
    assert drift["formula"] == "t*8"
    assert drift["target"]["propertyId"] == "transform.rotation"
    assert not any(
        command.get("id") == "automation-intro-fade:create" for command in commands
    )


def test_motion_can_combine_or_disable() -> None:
    combined = automations({"motion": "fade+drift"})
    ids = {command.get("id") for command in combined}
    assert "automation-intro-fade:create" in ids
    assert "automation-drift-rotation:create" in ids

    none = automations({"motion": "none"})
    ids = {command.get("id") for command in none}
    assert "automation-intro-fade:create" not in ids
    assert "automation-drift-rotation:create" not in ids


def test_no_spectrum_means_no_motion() -> None:
    commands = automations(with_spectrum=False)
    assert not any(
        command.get("id") in {
            "automation-intro-fade:create",
            "automation-drift-rotation:create",
        }
        for command in commands
    )


def test_parse_motion_accepts_lists() -> None:
    assert parse_motion(None) == {"fade"}
    assert parse_motion({"motion": "Fade, Drift"}) == {"fade", "drift"}
    assert parse_motion({"motion": "static"}) == set()
