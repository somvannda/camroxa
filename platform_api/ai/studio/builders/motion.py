"""Deterministic motion automations.

Keyframe and math automations are authored without an LLM call:

- ``fade`` (default): the spectrum fades in over 0.7s.
- ``drift``: the spectrum rotates slowly via a math formula.
- ``fade+drift`` / comma lists: combine both.
- ``none``: no extra motion.

Motion never targets the properties used by audio presets, so the two systems
compose instead of fighting.
"""

from __future__ import annotations

from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import AiStudioPlan, AiStudioPlanStage
from platform_api.exceptions import ValidationError

MOTION_STAGE = "automations"
SPECTRUM_NODE_REF = "spectrum-node"
DEFAULT_MOTION = "fade"

FADE_DURATION_SECONDS = 0.7
DRIFT_DEGREES_PER_SECOND = 8.0


def _stage(plan: AiStudioPlan) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == MOTION_STAGE:
            return stage
    raise ValidationError("Composition plan is missing the automations stage.")


def parse_motion(options: dict[str, Any] | None) -> set[str]:
    raw = str((options or {}).get("motion") or DEFAULT_MOTION).strip().lower()
    if raw in {"", "none", "off", "static"}:
        return set()
    parts = {part.strip() for part in raw.replace(",", "+").split("+") if part.strip()}
    if not parts:
        return {DEFAULT_MOTION}
    return parts


def _fade_command() -> dict[str, Any]:
    return {
        "id": "automation-intro-fade:create",
        "op": "automation.create",
        "ref": "automation-intro-fade",
        "name": "Intro fade",
        "type": "property",
        "target": {
            "kind": "node",
            "nodeId": SPECTRUM_NODE_REF,
            "propertyId": "behaviour.opacity",
        },
        "keyframes": [
            {"t": 0.0, "value": 0.0, "easing": "easeOutCubic"},
            {"t": FADE_DURATION_SECONDS, "value": 100.0, "easing": "linear"},
        ],
    }


def _drift_command() -> dict[str, Any]:
    formula = f"t*{DRIFT_DEGREES_PER_SECOND:g}"
    return {
        "id": "automation-drift-rotation:create",
        "op": "automation.create",
        "ref": "automation-drift-rotation",
        "name": "Slow rotation",
        "type": "math",
        "target": {
            "kind": "node",
            "nodeId": SPECTRUM_NODE_REF,
            "propertyId": "transform.rotation",
        },
        "formula": formula,
    }


def attach_motion_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    options: dict[str, Any] | None = None,
) -> AiStudioPlan:
    if design.spectrum is None:
        return plan
    motion = parse_motion(options)
    if not motion:
        return plan

    stage = _stage(plan)
    existing = {
        command.get("id")
        for command in stage.commands
        if isinstance(command, dict)
    }
    if "fade" in motion and "automation-intro-fade:create" not in existing:
        stage.commands.append(_fade_command())
    if "drift" in motion and "automation-drift-rotation:create" not in existing:
        stage.commands.append(_drift_command())
    return plan
