"""Image prompt agent tests."""

from __future__ import annotations

from uuid import uuid4

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.image import (
    build_asset_spec,
    enrich_asset_tasks,
    resolve_dimensions,
)
from platform_api.ai.studio.agents.prompt import (
    CreativeAssetRequest,
    CreativeBrief,
)
from platform_api.ai.studio.models import AiStudioAssetTask, AiStudioMode
from platform_api.ai.studio.planner import build_plan

BRIEF = CreativeBrief(
    style="Cyberpunk EDM",
    subject="A black supercar",
    background="A rain-soaked neon city at night",
    mood="high energy",
    spectrum="Circle",
    audio_reactive=True,
)

CAPABILITIES = {
    "registryVersion": "editor:1:image",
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
                "behaviour.scale",
                "behaviour.feather",
                "transform.x",
                "transform.y",
            ],
            "parameters": [{"id": "behaviour.type"}],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [],
}


def design(width: int = 1920, height: int = 1080, aspect: str = "16:9") -> CompositionDesign:
    return CompositionDesign(
        canvas=DesignCanvas(width=width, height=height, aspect=aspect, fps=30),
        background="#05070d",
        layers=[
            DesignLayer(
                id="background",
                name="Background",
                role="background",
                node_kind="media",
                order=0,
                rect=NormalizedRect(x=0, y=0, width=1, height=1),
            )
        ],
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
        ),
        audio_reactive=True,
    )


def spec(**overrides):
    payload = {
        "name": "Neon city",
        "category": "background",
        "intent": "A rain-soaked street with neon signs",
        "transparent": False,
        "brief": BRIEF,
        "design": design(),
        "options": {},
    }
    payload.update(overrides)
    return build_asset_spec(**payload)


def test_background_prompt_is_a_clean_plate() -> None:
    asset = spec(transparent=True)
    assert asset.transparent is False
    assert "Cyberpunk EDM" in asset.prompt
    assert "background plate" in asset.prompt
    assert "transparent" not in asset.prompt.casefold()
    assert "watermark" in asset.negative_prompt


def test_transparent_subject_prompt() -> None:
    asset = spec(
        name="Hero car",
        category="object",
        intent="The supercar from the reference",
        transparent=True,
    )
    assert asset.transparent is True
    assert "transparent background" in asset.prompt
    assert "A black supercar" in asset.prompt
    assert "background scenery" in asset.negative_prompt


def test_portrait_resolution_keeps_the_aspect() -> None:
    width, height, aspect = resolve_dimensions(
        aspect="16:9",
        options={"aspect": "9:16", "resolution": "720"},
        design=design(),
    )
    assert (width, height, aspect) == (405, 720, "9:16")


def test_square_resolution_is_square() -> None:
    width, height, aspect = resolve_dimensions(
        aspect="16:9",
        options={"aspect": "1:1", "resolution": "1080"},
        design=design(),
    )
    assert (width, height, aspect) == (1080, 1080, "1:1")


def test_invalid_options_fall_back_to_the_canvas() -> None:
    width, height, aspect = resolve_dimensions(
        aspect="16:9",
        options={"aspect": "banana", "resolution": "giant"},
        design=design(),
    )
    assert aspect == "16:9"
    assert (width, height) == (1920, 1080)


def test_resolution_is_capped() -> None:
    width, height, aspect = resolve_dimensions(
        aspect="16:9",
        options={"aspect": "16:9", "resolution": "4k"},
        design=design(),
    )
    assert aspect == "16:9"
    assert width == 2048
    assert height == 1152


def test_square_canvas_defaults_to_square_assets() -> None:
    width, height, aspect = resolve_dimensions(
        aspect="1:1",
        options={},
        design=design(width=1080, height=1080, aspect="1:1"),
    )
    assert (width, height, aspect) == (1080, 1080, "1:1")


def test_plan_assets_use_the_agent() -> None:
    brief = CreativeBrief(
        style="Cyberpunk EDM",
        subject="A black supercar",
        background="Neon city",
        asset_requests=[
            CreativeAssetRequest(
                name="Hero car",
                category="object",
                prompt="The supercar, three-quarter view",
                transparent=True,
            )
        ],
    )
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief,
        design=design(),
        capabilities=CAPABILITIES,
        options={"aspect": "1:1", "resolution": "720"},
    )
    asset = plan.assets[0]
    assert asset.aspect == "1:1"
    assert (asset.width, asset.height) == (720, 720)
    assert asset.transparent is True
    assert "Cyberpunk EDM" in asset.prompt
    assert asset.negative_prompt


def test_enrich_keeps_backgrounds_opaque() -> None:
    tasks = [
        AiStudioAssetTask(
            id="asset-backdrop",
            name="Backdrop",
            category="background",
            prompt="city",
            transparent=True,
        )
    ]
    enrich_asset_tasks(tasks, brief=BRIEF, design=design(), options={})
    assert tasks[0].transparent is False
    assert tasks[0].width == 1920
