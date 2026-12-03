"""Effect, analyser and automation builder tests."""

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
from platform_api.ai.studio.planner import (
    ANALYSER_STAGE,
    AUTOMATION_STAGE,
    EFFECTS_STAGE,
    build_plan,
)

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
    "nodeTypes": [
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
        }
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [
        {"type": "glow-bloom", "name": "Glow", "category": "Lighting"},
        {"type": "bloom", "name": "Bloom", "category": "Lighting"},
    ],
}


def make_design(*, audio: bool = True, effects: list[str] | None = None) -> CompositionDesign:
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
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
        ),
        effects=effects or [],
        audio_reactive=audio,
    )


def plan_for(design: CompositionDesign):
    return build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring", spectrum="Circle"),
        design=design,
        capabilities=CAPABILITIES,
    )


def test_effects_analysers_and_automations_are_native_commands() -> None:
    plan = plan_for(make_design(effects=["Glow", "Glow", "Bloom"]))
    effects = next(stage for stage in plan.stages if stage.id == EFFECTS_STAGE)
    analysers = next(stage for stage in plan.stages if stage.id == ANALYSER_STAGE)
    automations = next(stage for stage in plan.stages if stage.id == AUTOMATION_STAGE)

    assert [command["type"] for command in effects.commands] == ["glow-bloom", "bloom"]
    assert all(command["targets"] == ["global"] for command in effects.commands)

    assert [command["name"] for command in analysers.commands] == [
        "AI Bass",
        "AI Mid",
        "AI Treble",
        "AI Overall",
    ]
    assert analysers.commands[0]["settings"]["frequencyRange"] == [20, 250]
    assert analysers.commands[0]["bind"] == ["spectrum-node"]
    assert analysers.commands[0]["settings"]["sampleProvider"] == "filter bank"
    assert analysers.commands[0]["settings"]["frequencyScale"] == "log"
    assert analysers.commands[1]["settings"]["frequencyRange"] == [250, 2000]
    assert analysers.commands[2]["settings"]["frequencyRange"] == [2000, 8000]
    assert analysers.commands[3]["settings"]["frequencyRange"] == [20, 16000]
    assert analysers.commands[3]["settings"]["sampleOutCount"] == 32
    assert "bind" not in analysers.commands[1]
    assert "bind" not in analysers.commands[2]
    assert "bind" not in analysers.commands[3]

    automation = automations.commands[0]
    assert automation["type"] == "audioImpact"
    assert automation["target"] == {
        "kind": "node",
        "nodeId": "spectrum-node",
        "propertyId": "behaviour.scale",
    }
    assert automation["audioAnalyzer"] == "analyzer-bass"
    assert automation["impact"]["min"] == 100
    assert automation["impact"]["max"] == 112

    shimmer = automations.commands[1]
    assert shimmer["target"] == {
        "kind": "node",
        "nodeId": "spectrum-node",
        "propertyId": "behaviour.feather",
    }
    assert shimmer["audioAnalyzer"] == "analyzer-treble"
    assert shimmer["impact"]["min"] == 8
    assert shimmer["impact"]["max"] == 24
    assert shimmer["impact"]["smoothing"] == 0.84
    assert shimmer["impact"]["floor"] == 0.04
    assert shimmer["impact"]["deltaSmoothing"] is True


def test_intensity_scales_impact_ranges() -> None:
    design = make_design()
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring", spectrum="Circle"),
        design=design,
        capabilities=CAPABILITIES,
        options={"audioIntensity": 2.0},
    )
    automations = next(stage for stage in plan.stages if stage.id == AUTOMATION_STAGE)
    assert automations.commands[0]["impact"]["max"] == 124
    assert automations.commands[1]["impact"]["max"] == 40

    clamped = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring", spectrum="Circle"),
        design=make_design(),
        capabilities=CAPABILITIES,
        options={"audioIntensity": 99},
    )
    high = next(stage for stage in clamped.stages if stage.id == AUTOMATION_STAGE)
    assert high.commands[0]["impact"]["max"] == 136


def test_unknown_effect_is_a_warning_not_a_fake_command() -> None:
    plan = plan_for(make_design(effects=["Smoke"]))
    effects = next(stage for stage in plan.stages if stage.id == EFFECTS_STAGE)
    assert effects.commands == []
    assert any(issue.code == "EFFECT_NOT_FOUND" for issue in plan.validation.issues)


def test_non_audio_composition_has_no_audio_automation() -> None:
    plan = plan_for(make_design(audio=False))
    analysers = next(stage for stage in plan.stages if stage.id == ANALYSER_STAGE)
    automations = next(stage for stage in plan.stages if stage.id == AUTOMATION_STAGE)
    # The synthetic spectrum still needs a bound analyser so the ring is
    # visible before a track is loaded; audio-impact automations stay off.
    assert analysers.commands
    assert any(command.get("bind") for command in analysers.commands)
    assert not any(
        command.get("type") == "audioImpact" for command in automations.commands
    )
