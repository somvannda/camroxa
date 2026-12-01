"""Audio-reactive automation builder.

Each preset maps one analyzer band to one native numeric property. Values are
absolute (the editor's audio-impact engine writes between min and max), so the
base values match the spectrum node defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import AiStudioPlan, AiStudioPlanStage, AiStudioValidationIssue
from platform_api.exceptions import ValidationError

AUTOMATION_STAGE = "automations"
SPECTRUM_NODE_REF = "spectrum-node"

DEFAULT_INTENSITY = 1.0
MIN_INTENSITY = 0.25
MAX_INTENSITY = 3.0


@dataclass(frozen=True, slots=True)
class AutomationPreset:
    key: str
    name: str
    analyzer: str
    property_id: str
    base: float
    amplitude: float
    sensitivity: float
    smoothing: float
    floor: float = 0.0
    ceiling: float = 0.0
    delta_smoothing: bool = False
    delta_decay: float = 0.01
    delta_threshold: float = 0.0


AUTOMATION_PRESETS: tuple[AutomationPreset, ...] = (
    AutomationPreset(
        key="bass-pulse",
        name="Bass pulse",
        analyzer="analyzer-bass",
        property_id="behaviour.scale",
        base=100.0,
        amplitude=12.0,
        sensitivity=1.0,
        smoothing=0.92,
    ),
    AutomationPreset(
        key="treble-shimmer",
        name="Treble shimmer",
        analyzer="analyzer-treble",
        property_id="behaviour.feather",
        base=8.0,
        amplitude=16.0,
        sensitivity=0.7,
        smoothing=0.84,
        floor=0.04,
        delta_smoothing=True,
        delta_decay=0.02,
        delta_threshold=0.01,
    ),
)


def _stage(plan: AiStudioPlan) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == AUTOMATION_STAGE:
            return stage
    raise ValidationError("Composition plan is missing the automations stage.")


def _intensity(options: dict[str, Any] | None) -> float:
    raw = (options or {}).get("audioIntensity")
    try:
        value = float(raw) if raw is not None else DEFAULT_INTENSITY
    except (TypeError, ValueError):
        return DEFAULT_INTENSITY
    if value != value:  # NaN
        return DEFAULT_INTENSITY
    return max(MIN_INTENSITY, min(MAX_INTENSITY, value))


def _impact(preset: AutomationPreset, intensity: float) -> dict[str, Any]:
    upper = preset.base + preset.amplitude * intensity
    return {
        "min": round(preset.base, 3),
        "max": round(upper, 3),
        "sensitivity": preset.sensitivity,
        "smoothing": preset.smoothing,
        "floor": preset.floor,
        "ceiling": preset.ceiling,
        "cumulative": False,
        "deltaSmoothing": preset.delta_smoothing,
        "deltaDecay": preset.delta_decay,
        "deltaThreshold": preset.delta_threshold,
    }


def attach_automation_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    options: dict[str, Any] | None = None,
) -> AiStudioPlan:
    if not design.audio_reactive or design.spectrum is None:
        return plan
    stage = _stage(plan)
    if stage.commands:
        return plan

    if not any(
        isinstance(command, dict)
        and command.get("op") == "analyzer.create"
        for candidate in plan.stages
        for command in candidate.commands
    ):
        plan.validation.issues.append(
            AiStudioValidationIssue(
                code="AUTOMATION_WITHOUT_ANALYSER",
                severity="warning",
                message="Audio automations were skipped because no analysers were created.",
            )
        )
        return plan

    analyser_refs = {
        str(command.get("ref"))
        for candidate in plan.stages
        for command in candidate.commands
        if isinstance(command, dict) and command.get("op") == "analyzer.create"
    }
    intensity = _intensity(options)
    for preset in AUTOMATION_PRESETS:
        if preset.analyzer not in analyser_refs:
            continue
        stage.commands.append(
            {
                "id": f"automation-{preset.key}:create",
                "op": "automation.create",
                "ref": f"automation-{preset.key}",
                "name": preset.name,
                "type": "audioImpact",
                "target": {
                    "kind": "node",
                    "nodeId": SPECTRUM_NODE_REF,
                    "propertyId": preset.property_id,
                },
                "audioAnalyzer": preset.analyzer,
                "impact": _impact(preset, intensity),
            }
        )
    return plan
