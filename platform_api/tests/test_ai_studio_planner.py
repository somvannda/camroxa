"""Composition planner tests."""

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
from platform_api.ai.studio.agents.prompt import (
    CreativeAssetRequest,
    CreativeBrief,
)
from platform_api.ai.studio.models import AiStudioMode, AiStudioPlanStage
from platform_api.ai.studio.planner import (
    ASSETS_STAGE,
    AUTOMATION_STAGE,
    BACKGROUND_STAGE,
    PROJECT_STAGE,
    SPECTRUM_STAGE,
    build_plan,
    plan_assets,
    topological_order,
    validate_plan,
)
from platform_api.exceptions import ValidationError

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
    "nodeTypes": [
        {"id": "media"},
        {"id": "effects"},
        {"id": "particles"},
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
}


def make_design(*, with_spectrum: bool = True) -> CompositionDesign:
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
                id="spectrum",
                name="Spectrum",
                role="spectrum",
                node_kind="effects",
                order=1,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            ),
        ],
        spectrum=(
            SpectrumDesign(
                type="Circle",
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
                bands=64,
            )
            if with_spectrum
            else None
        ),
        audio_reactive=True,
    )


def make_brief() -> CreativeBrief:
    return CreativeBrief(
        style="Cyberpunk EDM",
        subject="Black car",
        background="Neon city",
        spectrum="Circle",
        audio_reactive=True,
        asset_requests=[
            CreativeAssetRequest(
                name="Neon city",
                category="background",
                prompt="Neon city at night",
            )
        ],
    )


def test_plan_has_dependency_graph_and_project_command() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
    )
    assert plan.registry_version == "editor:1:abcd"
    assert plan.assets[0].name == "Neon city"
    assert [stage.id for stage in plan.stages][0] == PROJECT_STAGE
    assert plan.stages[0].commands[0]["op"] == "project.update"
    assert plan.stages[0].commands[0]["patch"]["width"] == 1920
    assert plan.stages[0].commands[0]["patch"]["background"] == "#05070d"

    order = topological_order(plan)
    assert order.index(PROJECT_STAGE) < order.index(ASSETS_STAGE)
    assert order.index(ASSETS_STAGE) < order.index(BACKGROUND_STAGE)
    assert order.index(SPECTRUM_STAGE) < order.index(AUTOMATION_STAGE)
    assert order[-1] == "validate"


def test_assets_are_deduped_and_slug_collisions_become_unique() -> None:
    brief = CreativeBrief(
        asset_requests=[
            CreativeAssetRequest(name="Hero Car", category="object", prompt="car"),
            CreativeAssetRequest(name="Hero-Car", category="object", prompt="car 2"),
        ]
    )
    tasks = plan_assets(brief=brief, design=make_design())
    assert len(tasks) == 3  # two explicit + the design's Neon city
    assert len({task.id for task in tasks}) == len(tasks)


def test_audio_reactive_without_spectrum_is_a_warning() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.MODIFY,
        brief=make_brief(),
        design=make_design(with_spectrum=False),
        capabilities=CAPABILITIES,
    )
    assert plan.validation.ok is True
    assert any(
        issue.code == "AUDIO_REACTIVE_WITHOUT_SPECTRUM"
        for issue in plan.validation.issues
    )


def test_cycle_is_rejected() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
    )
    plan.stages = [
        AiStudioPlanStage(id="a", title="A", depends_on=["b"]),
        AiStudioPlanStage(id="b", title="B", depends_on=["a"]),
    ]
    with pytest.raises(ValidationError):
        validate_plan(plan)


def test_duplicate_stage_ids_are_rejected() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
    )
    plan.stages = [plan.stages[0], plan.stages[0]]
    with pytest.raises(ValidationError):
        validate_plan(plan)


def test_unloaded_audio_skips_analysers_and_automations() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
        audio={"loaded": False, "name": "", "duration": 0, "impactMax": 0},
    )
    issues = {issue.code for issue in plan.validation.issues}
    assert "AUDIO_NOT_LOADED" in issues
    stages = {stage.id: stage for stage in plan.stages}
    assert stages["analysers"].commands == []
    assert not any(
        command.get("type") == "audioImpact"
        for command in stages["automations"].commands
    )
    assert stages["spectrum"].commands


def test_loaded_audio_keeps_audio_stages() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
        audio={"loaded": True, "name": "track.mp3", "duration": 180, "impactMax": 1200},
    )
    issues = {issue.code for issue in plan.validation.issues}
    assert "AUDIO_NOT_LOADED" not in issues
    assert "AUDIO_IMPACT_DISABLED" not in issues
    stages = {stage.id: stage for stage in plan.stages}
    assert stages["analysers"].commands
    assert stages["automations"].commands


def test_zero_impact_normaliser_is_disclosed() -> None:
    plan = build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=make_brief(),
        design=make_design(),
        capabilities=CAPABILITIES,
        audio={"loaded": True, "name": "track.mp3", "duration": 180, "impactMax": 0},
    )
    issues = {issue.code for issue in plan.validation.issues}
    assert "AUDIO_IMPACT_DISABLED" in issues
    stages = {stage.id: stage for stage in plan.stages}
    assert stages["automations"].commands
