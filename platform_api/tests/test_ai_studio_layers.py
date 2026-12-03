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
            "parameters": [
                {"id": "appearance.color"},
                {"id": "appearance.amount"},
                {"id": "appearance.particleImage"},
                {"id": "appearance.fadeIn"},
                {"id": "appearance.fadeOut"},
                {"id": "appearance.constantSize"},
            ],
        },
        {
            "id": "noise",
            "animatablePaths": [
                "behaviour.opacity",
                "transform.x",
                "transform.y",
                "transform.scaleX",
                "transform.scaleY",
            ],
            "parameters": [
                {"id": "blending.opacity"},
                {"id": "behaviour.animate"},
                {"id": "behaviour.animateSpeed"},
            ],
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


def test_media_layers_without_asset_references_are_bound_by_role() -> None:
    """Regression: a design that omits `asset` used to create blank media
    nodes, so the whole preview rendered black even though the images existed."""
    design = design_with_layers()
    design.layers[0].asset = None
    design.layers[1].asset = None

    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design,
        capabilities=CAPABILITIES,
    )
    background = next(stage for stage in plan.stages if stage.id == BACKGROUND_STAGE)
    hero = next(stage for stage in plan.stages if stage.id == HERO_STAGE)
    background_node = next(c for c in background.commands if c["op"] == "node.create")
    hero_node = next(
        c for c in hero.commands if c.get("op") == "node.create" and c.get("kind") == "media"
    )

    assert background_node["assetId"] == plan.assets[0].id
    assert hero_node["assetId"] == plan.assets[1].id
    assert not [
        issue
        for issue in plan.validation.issues
        if issue.code == "MEDIA_LAYER_WITHOUT_ASSET"
    ]


def test_noise_layers_are_kept_faint() -> None:
    design = design_with_layers()
    design.layers.append(
        DesignLayer(
            id="haze",
            name="Atmospheric haze",
            role="overlay",
            node_kind="noise",
            order=4,
            rect=NormalizedRect(x=0.1, y=0.3, width=0.8, height=0.4),
        )
    )

    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design,
        capabilities=CAPABILITIES,
    )
    noise = next(
        command
        for stage in plan.stages
        for command in stage.commands
        if command.get("op") == "node.create" and command.get("kind") == "noise"
    )

    assert noise["mapping"]["behaviour.opacity"] == 12
    assert noise["props"]["blending.opacity"] == 12
    assert noise["props"]["behaviour.animate"] is True


def test_overlay_media_layer_does_not_steal_the_hero_image() -> None:
    design = design_with_layers()
    design.layers[0].asset = None
    design.layers[1].asset = None
    design.layers[1].order = 2
    design.layers[2].order = 3
    design.layers[3].order = 4
    design.layers.insert(
        1,
        DesignLayer(
            id="shadow",
            name="Contact shadow",
            role="overlay",
            node_kind="media",
            order=1,
            rect=NormalizedRect(x=0.1, y=0.6, width=0.8, height=0.3),
        ),
    )

    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design,
        capabilities=CAPABILITIES,
    )
    nodes = {
        command["ref"]: command
        for stage in plan.stages
        for command in stage.commands
        if command.get("op") == "node.create"
    }
    hero = next(
        command
        for command in nodes.values()
        if command.get("kind") == "media" and command.get("name") == "Hero"
    )

    assert nodes["node-shadow"].get("assetId") is None
    assert hero["assetId"] == plan.assets[1].id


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
    assert particles["props"]["appearance.amount"] == 120
    assert particles["props"]["appearance.particleImage"] == (
        "/media/particles/circle_05_alpha.webp"
    )
    assert particles["props"]["appearance.color"] in {"#7C3AED", "#00E5FF"}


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
