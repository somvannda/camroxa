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
        if not effect_type or effect_type in seen:
            continue
        seen.add(effect_type)
        stage.commands.append(
            {
                "id": f"effect-{_slug(effect_type)}:create",
                "op": "effect.create",
                "type": effect_type,
                "name": str(entry.get("name") or effect_type),
                "targets": ["global"],
            }
        )
    return plan
