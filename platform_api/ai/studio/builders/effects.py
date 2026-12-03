"""Effect command builder."""

from __future__ import annotations

import re
from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import (
    AiStudioPlan,
    AiStudioPlanStage,
    AiStudioValidationIssue,
)
from platform_api.exceptions import ValidationError

EFFECTS_STAGE = "effects"
MAX_EFFECTS = 3

# Effect defaults are tuned for manual authoring and can destroy an AI build:
# Gradient map defaults to a black-to-white ramp (grayscale frame), Glow's
# threshold 0 blooms everything, and Streak Glow's brightness 5 adds white
# rays. The planner therefore keeps a short, explicitly parameterised stack.
SKIP_EFFECT_TYPES = {"gradient-map"}
EFFECT_PRIORITY = (
    "color-correction",
    "vignette",
    "glow-bloom",
    "bloom",
    "drop-shadow",
    "streak-glow",
)
EFFECT_PARAMS: dict[str, dict[str, Any]] = {
    "color-correction": {
        "brightness": 1.0,
        "contrast": 1.06,
        "saturation": 1.08,
        "vibrance": 0.3,
    },
    "vignette": {"size": 0.45, "smoothness": 0.6, "opacity": 0.55},
    "glow-bloom": {
        "strength": 0.55,
        "threshold": 0.7,
        "radius": 0.25,
        "renderBaseTexture": True,
        "renderBaseAdditive": True,
    },
    "bloom": {
        "strength": 0.55,
        "threshold": 0.7,
        "radius": 0.25,
        "renderBaseTexture": True,
        "renderBaseAdditive": True,
    },
    "drop-shadow": {
        "offsetX": 2,
        "offsetY": 2,
        "opacity": 0.22,
        "size": 3,
        "steps": 5,
    },
    "streak-glow": {
        "range": 0.04,
        "threshold": 0.82,
        "brightness": 1.2,
        "numRays": 4,
        "renderInputOnTop": True,
    },
}


def _priority(effect_type: str) -> int:
    try:
        return EFFECT_PRIORITY.index(effect_type)
    except ValueError:
        return len(EFFECT_PRIORITY)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _stage(plan: AiStudioPlan) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == EFFECTS_STAGE:
            return stage
    raise ValidationError("Composition plan is missing the effects stage.")


def _catalogue(capabilities: dict[str, Any]) -> list[dict[str, Any]]:
    effects = capabilities.get("effects")
    return [entry for entry in effects if isinstance(entry, dict)] if isinstance(effects, list) else []


def _match_effect(
    intent: str,
    catalogue: list[dict[str, Any]],
) -> dict[str, Any] | None:
    wanted = intent.casefold().strip()
    wanted_slug = _slug(intent)
    for entry in catalogue:
        name = str(entry.get("name") or "")
        effect_type = str(entry.get("type") or "")
        if name.casefold() == wanted or effect_type.casefold() == wanted:
            return entry
    for entry in catalogue:
        effect_type = _slug(str(entry.get("type") or ""))
        name_slug = _slug(str(entry.get("name") or ""))
        if wanted_slug and (wanted_slug in effect_type or wanted_slug in name_slug):
            return entry
    return None


def attach_effect_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    capabilities: dict[str, Any],
) -> AiStudioPlan:
    if not design.effects:
        return plan
    stage = _stage(plan)
    catalogue = _catalogue(capabilities)
    matched: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()

    for intent in design.effects:
        entry = _match_effect(intent, catalogue)
        if entry is None:
            plan.validation.issues.append(
                AiStudioValidationIssue(
                    code="EFFECT_NOT_FOUND",
                    severity="warning",
                    message=f"The design requested an unsupported effect: {intent}",
                )
            )
            continue
        effect_type = str(entry.get("type") or "")
        if (
            not effect_type
            or effect_type in SKIP_EFFECT_TYPES
            or effect_type in seen
        ):
            continue
        seen.add(effect_type)
        matched.append((_priority(effect_type), entry))

    matched.sort(key=lambda item: item[0])
    for _, entry in matched[:MAX_EFFECTS]:
        effect_type = str(entry.get("type") or "")
        command: dict[str, Any] = {
            "id": f"effect-{_slug(effect_type)}:create",
            "op": "effect.create",
            "type": effect_type,
            "name": str(entry.get("name") or effect_type),
            "targets": ["global"],
        }
        params = EFFECT_PARAMS.get(effect_type)
        if params:
            command["params"] = dict(params)
        stage.commands.append(command)
    return plan
