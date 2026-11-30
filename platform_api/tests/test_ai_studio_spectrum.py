"""Native spectrum builder tests."""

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
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import SPECTRUM_STAGE, build_plan

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
    "nodeTypes": [
        {"id": "media", "animatablePaths": [], "parameters": []},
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
                "transform.width",
                "transform.height",
                "channel.circleSize",
            ],
            "parameters": [
                {"id": "behaviour.type"},
                {"id": "behaviour.draw"},
                {"id": "behaviour.fillStyle"},
                {"id": "behaviour.mirror"},
                {"id": "channel.circleColor"},
                {"id": "channel.circleSize"},
            ],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars", "Custom", "Image"]},
}


def design(spectrum: SpectrumDesign | None = None) -> CompositionDesign:
    return CompositionDesign(
        canvas=DesignCanvas(width=1920, height=1080, aspect="16:9", fps=30),
        background="#05070d",
        layers=[
            DesignLayer(
                id="spectrum-layer",
                name="Bass ring",
                role="spectrum",
                node_kind="effects",
                order=0,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            )
        ],
        spectrum=spectrum
        or SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            bands=64,
            colors=["#8B5CF6", "#06B6D4"],
            mirror=True,
        ),
        palette=["#F72585"],
        audio_reactive=True,
    )


def plan_for(spectrum: SpectrumDesign | None = None):
    return build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring", spectrum="Circle"),
        design=design(spectrum),
        capabilities=CAPABILITIES,
    )


def test_circle_spectrum_uses_native_type_and_size() -> None:
    plan = plan_for()
    stage = next(stage for stage in plan.stages if stage.id == SPECTRUM_STAGE)
    assert stage.commands[0]["op"] == "layer.create"
    node = stage.commands[1]
    assert node["kind"] == "effects"
    assert node["props"]["behaviour.type"] == "Circle"
    assert node["props"]["behaviour.mirror"] is True
    assert node["props"]["channel.circleColor"] == "#8B5CF6"
    assert node["mapping"]["channel.circleSize"] == 40
    assert node["mapping"]["behaviour.bands"] == 64
    assert node["mapping"]["behaviour.scale"] == 40
    assert node["mapping"]["transform.x"] == 0
    assert node["mapping"]["transform.y"] == 0


def test_bars_spectrum_uses_width_and_height() -> None:
    plan = plan_for(
        SpectrumDesign(
            type="Bars",
            rect=NormalizedRect(x=0.1, y=0.2, width=0.8, height=0.3),
            bands=128,
            colors=[],
            mirror=False,
            draw="Curve",
        )
    )
    node = next(stage for stage in plan.stages if stage.id == SPECTRUM_STAGE).commands[1]
    assert node["props"]["behaviour.type"] == "Bars"
    assert node["props"]["behaviour.draw"] == "Curve"
    assert node["props"]["channel.circleColor"] == "#F72585"
    assert node["mapping"]["transform.width"] == 80
    assert node["mapping"]["transform.height"] == 30
    assert "channel.circleSize" not in node["mapping"]


def test_no_spectrum_leaves_the_stage_empty() -> None:
    without_spectrum = design()
    without_spectrum.spectrum = None
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.MODIFY,
        brief=CreativeBrief(style="Neon"),
        design=without_spectrum,
        capabilities=CAPABILITIES,
    )
    stage = next(stage for stage in plan.stages if stage.id == SPECTRUM_STAGE)
    assert stage.commands == []
