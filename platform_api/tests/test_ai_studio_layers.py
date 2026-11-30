"""Layer/background/hero builder tests."""

from __future__ import annotations

from uuid import uuid4

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.prompt import CreativeAssetRequest, CreativeBrief
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import (
    BACKGROUND_STAGE,
    HERO_STAGE,
    build_plan,
)

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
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
            "parameters": [
                {"id": "channel.fitToScreen"},
                {"id": "behaviour.scale"},
            ],
        },
        {
            "id": "effects",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
                "behaviour.feather",
                "transform.x",
                "transform.y",
            ],
            "parameters": [],
        },
        {
            "id": "particles",
            "animatablePaths": ["behaviour.opacity"],
            "parameters": [],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
}


def design_with_layers() -> CompositionDesign:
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
                asset="Neon city",
            ),
            DesignLayer(
                id="hero",
                name="Hero",
                role="hero",
                node_kind="media",
                order=1,
                rect=NormalizedRect(x=0.2, y=0.1, width=0.6, height=0.7),
                asset="Black car",
            ),
            DesignLayer(
                id="sparks",
                name="Sparks",
                role="particles",
                node_kind="particles",
                order=2,
                rect=NormalizedRect(x=0, y=0, width=1, height=1),
            ),
            DesignLayer(
                id="spectrum",
                name="Spectrum",
                role="spectrum",
                node_kind="effects",
                order=3,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            ),
        ],
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
        ),
        audio_reactive=True,
    )


def brief() -> CreativeBrief:
    return CreativeBrief(
        style="Cyberpunk",
        subject="Car",
        asset_requests=[
            CreativeAssetRequest(name="Neon city", category="background", prompt="city"),
            CreativeAssetRequest(name="Black car", category="object", prompt="car"),
        ],
    )


def test_background_and_hero_commands_use_native_shapes() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design_with_layers(),
        capabilities=CAPABILITIES,
    )
    background = next(stage for stage in plan.stages if stage.id == BACKGROUND_STAGE)
    hero = next(stage for stage in plan.stages if stage.id == HERO_STAGE)

    assert len(background.commands) == 2
    assert background.commands[0]["op"] == "layer.create"
    background_node = background.commands[1]
    assert background_node["op"] == "node.create"
    assert background_node["kind"] == "media"
    assert background_node["assetId"] == plan.assets[0].id
    assert background_node["props"]["channel.fitToScreen"] is True
    assert "behaviour.scale" not in background_node["mapping"]

    hero_node = next(
        command
        for command in hero.commands
        if command.get("op") == "node.create" and command.get("kind") == "media"
    )
    assert hero_node["props"]["channel.fitToScreen"] is False
    assert hero_node["mapping"]["behaviour.scale"] == 70
    assert hero_node["mapping"]["transform.x"] == 0


def test_particles_do_not_receive_unsupported_transform_paths() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design_with_layers(),
        capabilities=CAPABILITIES,
    )
    particles = next(
        command
        for stage in plan.stages
        for command in stage.commands
        if command.get("op") == "node.create" and command.get("kind") == "particles"
    )
    assert particles["mapping"] == {"behaviour.opacity": 100}


def test_design_asset_reference_becomes_a_planned_asset() -> None:
    design = design_with_layers()
    design.layers[1].asset = "Missing asset"
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design,
        capabilities=CAPABILITIES,
    )
    planned = next(asset for asset in plan.assets if asset.name == "Missing asset")
    hero_node = next(
        command
        for stage in plan.stages
        for command in stage.commands
        if command.get("op") == "node.create" and command.get("name") == "Hero"
    )
    assert hero_node["assetId"] == planned.id
