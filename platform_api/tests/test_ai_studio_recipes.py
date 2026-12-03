"""Curated recipe system tests + structural golden checks."""

from __future__ import annotations

from uuid import uuid4

import pytest

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.prompt import CreativeAssetRequest, CreativeBrief
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import build_plan
from platform_api.ai.studio.recipes import (
    DEFAULT_RECIPE_ID,
    MAX_BANDS,
    MIN_BANDS,
    RECIPES,
    apply_recipe,
    recipe_payload,
    resolve_recipe,
)
from platform_api.ai.studio.builders.effects import SKIP_EFFECT_TYPES

CAPABILITIES = {
    "registryVersion": "editor:1:recipes",
    "nodeTypes": [
        {
            "id": "media",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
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
                "behaviour.scale",
                "behaviour.bands",
                "channel.circleSize",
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
        },
        {"id": "particles", "animatablePaths": ["behaviour.opacity"], "parameters": []},
    ],
    "spectrums": {"types": ["Circle", "Bars", "Custom", "Image"]},
    "effects": [
        {"type": "color-correction", "name": "Color correction"},
        {"type": "vignette", "name": "Vignette"},
        {"type": "glow-bloom", "name": "Glow"},
        {"type": "gradient-map", "name": "Gradient map"},
        {"type": "streak-glow", "name": "Streak Glow"},
    ],
}


def brief() -> CreativeBrief:
    return CreativeBrief(
        style="Cyberpunk",
        subject="Black supercar",
        asset_requests=[
            CreativeAssetRequest(name="Neon city", category="background", prompt="city"),
            CreativeAssetRequest(name="Black supercar", category="object", prompt="car"),
        ],
    )


def design(recipe: str | None = "hero_center_ring") -> CompositionDesign:
    return CompositionDesign(
        recipe=recipe,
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
                rect=NormalizedRect(x=0.1, y=0.1, width=0.2, height=0.2),
                asset="Black supercar",
            ),
            DesignLayer(
                id="spectrum",
                name="Spectrum",
                role="spectrum",
                node_kind="effects",
                order=2,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            ),
        ],
        palette=["#05070d", "#7C3AED", "#00E5FF"],
        spectrum=SpectrumDesign(
            type="Bars",
            rect=NormalizedRect(x=0.1, y=0.1, width=0.8, height=0.2),
            bands=512,
            colors=["#FFFFFF"],
            mirror=False,
            draw="Line",
        ),
        effects=["Gradient map", "Glow", "Streak Glow", "Vignette", "Color correction"],
    )


def test_recipe_catalogue_is_unique_and_payload_is_compact() -> None:
    assert len(RECIPES) >= 6
    assert len(set(RECIPES)) == len(RECIPES)
    payload = recipe_payload()
    assert {entry["id"] for entry in payload} == set(RECIPES)
    assert all("description" in entry for entry in payload)


def test_apply_recipe_snaps_layout_spectrum_and_effects() -> None:
    plan_design = apply_recipe(design("split_stage"))
    hero = next(layer for layer in plan_design.layers if layer.role == "hero")
    spectrum = plan_design.spectrum

    assert hero.rect.width == 0.76
    assert spectrum is not None
    assert spectrum.type == "Bars"
    assert spectrum.bands == 64
    assert MIN_BANDS <= spectrum.bands <= MAX_BANDS
    assert plan_design.effects == ["Color correction", "Vignette", "Glow"]
    assert "gradient-map" not in plan_design.effects
    assert not (set(plan_design.effects) & SKIP_EFFECT_TYPES)


def test_legacy_design_without_recipe_is_not_modified() -> None:
    legacy = design(None)
    before = (legacy.spectrum.bands, list(legacy.effects), legacy.layers[1].rect.width)
    apply_recipe(legacy)
    assert (legacy.spectrum.bands, legacy.effects, legacy.layers[1].rect.width) == before


def test_unknown_recipe_falls_back_to_the_default_layout() -> None:
    recipe = resolve_recipe("not-a-recipe")
    assert recipe is not None
    assert recipe.id == DEFAULT_RECIPE_ID


def test_build_plan_emits_recipe_spectrum_and_effect_limits() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design("split_stage"),
        capabilities=CAPABILITIES,
    )
    spectrum_stage = next(stage for stage in plan.stages if stage.id == "spectrum")
    spectrum_node = next(command for command in spectrum_stage.commands if command["op"] == "node.create")
    effects = next(stage for stage in plan.stages if stage.id == "effects")

    assert spectrum_node["props"]["behaviour.type"] == "Bars"
    assert spectrum_node["mapping"]["behaviour.bands"] == 64
    assert len(effects.commands) <= 3
    assert all(command["type"] not in SKIP_EFFECT_TYPES for command in effects.commands)


@pytest.mark.parametrize("recipe_id", list(RECIPES))
def test_every_recipe_passes_structural_quality_gates(recipe_id: str) -> None:
    """Golden gate: every recipe must stay readable and bounded."""
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=brief(),
        design=design(recipe_id),
        capabilities=CAPABILITIES,
    )
    recipe = RECIPES[recipe_id]
    spectrum_stage = next(stage for stage in plan.stages if stage.id == "spectrum")
    spectrum_node = next(
        command for command in spectrum_stage.commands if command["op"] == "node.create"
    )
    effects = next(stage for stage in plan.stages if stage.id == "effects")

    rect = recipe.spectrum.rect
    assert 0 < rect[2] <= 0.95, f"{recipe_id}: spectrum too wide"
    assert 0 < rect[3] <= 0.95, f"{recipe_id}: spectrum too tall"
    if recipe.spectrum.type == "Circle":
        assert 40 <= spectrum_node["mapping"]["behaviour.scale"] <= 95
    assert MIN_BANDS <= spectrum_node["mapping"]["behaviour.bands"] <= MAX_BANDS
    assert len(effects.commands) <= 3
    assert all(command["type"] not in SKIP_EFFECT_TYPES for command in effects.commands)
    assert any(stage.id == "hero" for stage in plan.stages)
