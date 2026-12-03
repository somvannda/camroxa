"""Composition planning engine.

Turns a validated Creative Brief + composition design + capability digest into
an ordered execution plan. Component builders (layers, spectrum, effects,
analyzers, automations) attach their commands to the named stages.
"""

from __future__ import annotations

import re
from typing import Any, Iterable
from uuid import UUID, uuid4

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    validate_design,
)
from platform_api.ai.studio.agents.image import enrich_asset_tasks
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.builders.analysers import attach_analyser_commands
from platform_api.ai.studio.builders.automations import attach_automation_commands
from platform_api.ai.studio.builders.effects import attach_effect_commands
from platform_api.ai.studio.builders.layers import attach_layer_commands
from platform_api.ai.studio.builders.motion import attach_motion_commands
from platform_api.ai.studio.builders.spectrum import attach_spectrum_commands
from platform_api.ai.studio.limits import StudioLimits, enforce_plan_limits, get_studio_limits
from platform_api.ai.studio.recipes import apply_recipe
from platform_api.ai.studio.models import (
    AiStudioAssetTask,
    AiStudioMode,
    AiStudioPlan,
    AiStudioPlanStage,
    AiStudioValidation,
    AiStudioValidationIssue,
)
from platform_api.ai.studio.validator import validate_plan_report
from platform_api.exceptions import ValidationError

PROJECT_STAGE = "project"
ASSETS_STAGE = "assets"
BACKGROUND_STAGE = "background"
HERO_STAGE = "hero"
SPECTRUM_STAGE = "spectrum"
ANALYSER_STAGE = "analysers"
AUTOMATION_STAGE = "automations"
EFFECTS_STAGE = "effects"
VALIDATE_STAGE = "validate"

STAGE_TITLES = {
    PROJECT_STAGE: "Configure composition",
    ASSETS_STAGE: "Prepare generated assets",
    BACKGROUND_STAGE: "Create background",
    HERO_STAGE: "Create hero elements",
    SPECTRUM_STAGE: "Create spectrum",
    ANALYSER_STAGE: "Configure audio analysers",
    AUTOMATION_STAGE: "Connect audio automations",
    EFFECTS_STAGE: "Apply visual effects",
    VALIDATE_STAGE: "Validate composition",
}


def _slug(value: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:40] or fallback


def plan_assets(
    *,
    brief: CreativeBrief,
    design: CompositionDesign,
    options: dict[str, Any] | None = None,
) -> list[AiStudioAssetTask]:
    tasks: list[AiStudioAssetTask] = []
    by_name: dict[str, AiStudioAssetTask] = {}
    used_ids: set[str] = set()

    def unique_id(name: str, fallback: str) -> str:
        base = f"asset-{_slug(name, fallback)}"
        candidate = base
        index = 2
        while candidate in used_ids:
            candidate = f"{base}-{index}"
            index += 1
        used_ids.add(candidate)
        return candidate

    for request in brief.asset_requests:
        name = request.name.strip() or request.category
        key = name.casefold()
        if key in by_name:
            continue
        task = AiStudioAssetTask(
            id=unique_id(name, "generated"),
            name=name,
            category=request.category or "background",
            prompt=request.prompt or name,
            transparent=request.transparent,
        )
        by_name[key] = task
        tasks.append(task)

    for layer in design.layers:
        if not layer.asset:
            continue
        key = layer.asset.casefold()
        if key in by_name:
            continue
        category = "background" if layer.role == "background" else "object"
        task = AiStudioAssetTask(
            id=unique_id(layer.asset, layer.id),
            name=layer.asset,
            category=category,
            prompt=layer.asset,
            transparent=layer.role not in {"background", "hero"},
        )
        by_name[key] = task
        tasks.append(task)

    return enrich_asset_tasks(
        tasks,
        brief=brief,
        design=design,
        options=options,
    )


def _stage(
    stage_id: str,
    depends_on: Iterable[str],
    commands: list[dict[str, Any]] | None = None,
) -> AiStudioPlanStage:
    return AiStudioPlanStage(
        id=stage_id,
        title=STAGE_TITLES[stage_id],
        depends_on=list(depends_on),
        commands=commands or [],
    )


def _project_commands(
    *,
    brief: CreativeBrief,
    design: CompositionDesign,
) -> list[dict[str, Any]]:
    _ = brief
    return [
        {
            "id": "plan-project",
            "op": "project.update",
            "patch": {
                "width": design.canvas.width,
                "height": design.canvas.height,
                "fps": design.canvas.fps,
                "background": design.background,
            },
        }
    ]


def _build_full_plan(
    *,
    session_id: UUID,
    intent: AiStudioMode,
    brief: CreativeBrief,
    design: CompositionDesign,
    capabilities: dict[str, Any],
    limits: StudioLimits | None = None,
    options: dict[str, Any] | None = None,
    audio: dict[str, Any] | None = None,
    performance: dict[str, Any] | None = None,
) -> AiStudioPlan:
    if intent is not AiStudioMode.MODIFY:
        design = apply_recipe(design)
    validate_design(design, capabilities)
    assets = plan_assets(brief=brief, design=design, options=options)

    stages = [
        _stage(PROJECT_STAGE, [], _project_commands(brief=brief, design=design)),
        _stage(ASSETS_STAGE, [PROJECT_STAGE]),
        _stage(BACKGROUND_STAGE, [PROJECT_STAGE, ASSETS_STAGE]),
        _stage(HERO_STAGE, [PROJECT_STAGE, ASSETS_STAGE]),
        # Generated "cut-outs" can come back as full scenes with an opaque
        # background (the jellyfish did). Draw the spectrum after the hero so it
        # is always visible; the ring overlaps the subject instead of vanishing
        # behind an opaque asset.
        _stage(SPECTRUM_STAGE, [PROJECT_STAGE, BACKGROUND_STAGE, HERO_STAGE]),
        _stage(ANALYSER_STAGE, [SPECTRUM_STAGE, HERO_STAGE]),
        _stage(AUTOMATION_STAGE, [ANALYSER_STAGE, SPECTRUM_STAGE, HERO_STAGE]),
        _stage(
            EFFECTS_STAGE,
            [BACKGROUND_STAGE, HERO_STAGE, SPECTRUM_STAGE],
        ),
        _stage(
            VALIDATE_STAGE,
            [
                BACKGROUND_STAGE,
                HERO_STAGE,
                SPECTRUM_STAGE,
                ANALYSER_STAGE,
                AUTOMATION_STAGE,
                EFFECTS_STAGE,
            ],
        ),
    ]

    issues: list[AiStudioValidationIssue] = []
    audio_loaded: bool | None = None
    if isinstance(audio, dict):
        audio_loaded = bool(audio.get("loaded"))
    if design.audio_reactive and design.spectrum is None:
        issues.append(
            AiStudioValidationIssue(
                code="AUDIO_REACTIVE_WITHOUT_SPECTRUM",
                severity="warning",
                message="The brief is audio-reactive but the design has no spectrum element.",
            )
        )
    if design.audio_reactive and audio_loaded is False:
        issues.append(
            AiStudioValidationIssue(
                code="AUDIO_NOT_LOADED",
                severity="warning",
                message=(
                    "No audio track is loaded, so audio-impact automations were "
                    "skipped. The spectrum still runs on the synthetic source; "
                    "load a track for a fully reactive build."
                ),
            )
        )
    if design.audio_reactive and audio_loaded and isinstance(audio, dict):
        try:
            impact_max = float(audio.get("impactMax") or 0)
        except (TypeError, ValueError):
            impact_max = 0.0
        if impact_max <= 0:
            issues.append(
                AiStudioValidationIssue(
                    code="AUDIO_IMPACT_DISABLED",
                    severity="warning",
                    message=(
                        "The track's audio-impact normaliser has not been computed, "
                        "so audio-impact automations stay at their minimum value."
                    ),
                )
            )

    plan = AiStudioPlan(
        plan_id=str(uuid4()),
        session_id=session_id,
        registry_version=str(capabilities.get("registryVersion") or "unknown"),
        intent=intent,
        summary=f"{brief.style or 'Visualizer'}: {brief.subject or brief.background or 'composition'}",
        assumptions=[
            "Assets are imported before any layer that references them.",
            "Each design layer maps to a native editor layer/node.",
            "Audio automations require a loaded track before validation.",
        ],
        assets=assets,
        stages=stages,
        validation=AiStudioValidation(ok=True, issues=issues),
    )
    attach_layer_commands(plan, design, capabilities)
    attach_spectrum_commands(plan, design, capabilities)
    # The synthetic spectrum source still needs an analyser binding, otherwise
    # the ring renders empty when a track has not been loaded yet.
    attach_analyser_commands(plan, design)
    if audio_loaded is not False:
        attach_automation_commands(plan, design, options)
    attach_motion_commands(plan, design, options)
    attach_effect_commands(plan, design, capabilities)
    validate_plan(plan)
    apply_validation(
        plan,
        capabilities,
        limits=limits,
        performance=performance,
    )
    enforce_plan_limits(plan, design, limits or get_studio_limits())
    return plan


def build_plan(
    *,
    session_id: UUID,
    intent: AiStudioMode,
    brief: CreativeBrief,
    design: CompositionDesign,
    capabilities: dict[str, Any],
    limits: StudioLimits | None = None,
    options: dict[str, Any] | None = None,
    audio: dict[str, Any] | None = None,
    composition: dict[str, Any] | None = None,
    performance: dict[str, Any] | None = None,
) -> AiStudioPlan:
    """Build a full plan, or an incremental plan when editing a live composition."""
    if (
        intent == AiStudioMode.MODIFY
        and isinstance(composition, dict)
        and composition.get("schemaVersion") == 1
        and isinstance(composition.get("layers"), list)
    ):
        from platform_api.ai.studio.incremental import build_incremental_plan

        return build_incremental_plan(
            session_id=session_id,
            brief=brief,
            design=design,
            capabilities=capabilities,
            composition=composition,
            limits=limits or get_studio_limits(),
            options=options,
            audio=audio,
            performance=performance,
        )
    return _build_full_plan(
        session_id=session_id,
        intent=intent,
        brief=brief,
        design=design,
        capabilities=capabilities,
        limits=limits,
        options=options,
        audio=audio,
        performance=performance,
    )


def apply_validation(
    plan: AiStudioPlan,
    capabilities: dict[str, Any],
    *,
    limits: StudioLimits | None = None,
    performance: dict[str, Any] | None = None,
) -> AiStudioPlan:
    """Run the full validator and merge its report into the plan."""
    report = validate_plan_report(
        plan,
        capabilities,
        limits=limits,
        measured=performance,
    )
    merged: list[AiStudioValidationIssue] = list(plan.validation.issues)
    seen = {
        (issue.code, issue.path, issue.message)
        for issue in merged
    }
    for issue in report.issues:
        key = (issue.code, issue.path, issue.message)
        if key in seen:
            continue
        seen.add(key)
        merged.append(issue)
    plan.validation = AiStudioValidation(
        ok=not any(issue.severity == "error" for issue in merged),
        issues=merged,
        checked=report.checked,
    )
    return plan


def topological_order(plan: AiStudioPlan) -> list[str]:
    ids = {stage.id for stage in plan.stages}
    dependencies = {stage.id: list(stage.depends_on) for stage in plan.stages}
    position = {stage.id: index for index, stage in enumerate(plan.stages)}
    for stage_id, deps in dependencies.items():
        for dependency in deps:
            if dependency not in ids:
                raise ValidationError(
                    f"Plan stage '{stage_id}' depends on missing stage '{dependency}'.",
                    details={"stage": stage_id, "dependency": dependency},
                )

    ordered: list[str] = []
    remaining = set(ids)
    while remaining:
        ordered_set = set(ordered)
        ready = sorted(
            (stage_id for stage_id in remaining if set(dependencies[stage_id]) <= ordered_set),
            key=lambda stage_id: position.get(stage_id, len(position)),
        )
        if not ready:
            raise ValidationError(
                "The composition plan contains a dependency cycle.",
                details={"remaining": sorted(remaining)},
            )
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def validate_plan(plan: AiStudioPlan) -> AiStudioPlan:
    if not plan.stages:
        raise ValidationError("The composition plan has no stages.")
    ids = [stage.id for stage in plan.stages]
    if len(ids) != len(set(ids)):
        raise ValidationError("The composition plan has duplicate stage ids.")
    asset_ids = [asset.id for asset in plan.assets]
    if len(asset_ids) != len(set(asset_ids)):
        raise ValidationError("The composition plan has duplicate asset ids.")
    topological_order(plan)
    return plan
