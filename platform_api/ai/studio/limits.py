"""AI Studio execution limits.

Limits are deliberately conservative and environment-overridable. They protect
the editor, the provider budget and the database from a single runaway plan:
every number here is enforced before any model output reaches the editor.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import AiStudioPlan
from platform_api.exceptions import ValidationError


@dataclass(frozen=True, slots=True)
class StudioLimits:
    max_plan_stages: int = 24
    max_plan_commands: int = 400
    max_stage_commands: int = 200
    max_plan_assets: int = 12
    max_layers: int = 32
    max_plan_bytes: int = 1_048_576
    max_asset_bytes: int = 20_971_520
    max_assets_total_bytes: int = 104_857_600
    max_asset_retries: int = 1
    max_text_calls: int = 6
    max_total_nodes: int = 80
    max_heavy_nodes: int = 8
    max_heavy_effects: int = 6
    max_particles: int = 4
    max_resolution_pixels: int = 8_294_400
    max_frame_ms: float = 33.0
    max_task_cost_usd: float = 0.75
    max_session_cost_usd: float = 3.00
    max_user_cost_usd: float = 25.00
    max_concurrent_tasks: int = 2
    max_capabilities_bytes: int = 524_288
    max_composition_bytes: int = 8_388_608
    task_timeout_seconds: float = 300.0


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def get_studio_limits() -> StudioLimits:
    """Current limits with operator overrides from the environment."""
    return StudioLimits(
        max_plan_stages=_int_env("AI_STUDIO_MAX_PLAN_STAGES", 24),
        max_plan_commands=_int_env("AI_STUDIO_MAX_PLAN_COMMANDS", 400),
        max_stage_commands=_int_env("AI_STUDIO_MAX_STAGE_COMMANDS", 200),
        max_plan_assets=_int_env("AI_STUDIO_MAX_PLAN_ASSETS", 12),
        max_layers=_int_env("AI_STUDIO_MAX_LAYERS", 32),
        max_plan_bytes=_int_env("AI_STUDIO_MAX_PLAN_BYTES", 1_048_576),
        max_asset_bytes=_int_env("AI_STUDIO_MAX_ASSET_BYTES", 20_971_520),
        max_assets_total_bytes=_int_env(
            "AI_STUDIO_MAX_ASSETS_TOTAL_BYTES", 104_857_600
        ),
        max_asset_retries=_int_env("AI_STUDIO_MAX_ASSET_RETRIES", 1),
        max_text_calls=_int_env("AI_STUDIO_MAX_TEXT_CALLS", 6),
        max_total_nodes=_int_env("AI_STUDIO_MAX_TOTAL_NODES", 80),
        max_heavy_nodes=_int_env("AI_STUDIO_MAX_HEAVY_NODES", 8),
        max_heavy_effects=_int_env("AI_STUDIO_MAX_HEAVY_EFFECTS", 6),
        max_particles=_int_env("AI_STUDIO_MAX_PARTICLES", 4),
        max_resolution_pixels=_int_env(
            "AI_STUDIO_MAX_RESOLUTION_PIXELS", 8_294_400
        ),
        max_frame_ms=_float_env("AI_STUDIO_MAX_FRAME_MS", 33.0),
        max_task_cost_usd=_float_env("AI_STUDIO_MAX_TASK_COST_USD", 0.75),
        max_session_cost_usd=_float_env("AI_STUDIO_MAX_SESSION_COST_USD", 3.00),
        max_user_cost_usd=_float_env("AI_STUDIO_MAX_USER_COST_USD", 25.00),
        max_concurrent_tasks=_int_env("AI_STUDIO_MAX_CONCURRENT_TASKS", 2),
        max_capabilities_bytes=_int_env(
            "AI_STUDIO_MAX_CAPABILITIES_BYTES", 524_288
        ),
        max_composition_bytes=_int_env(
            "AI_STUDIO_MAX_COMPOSITION_BYTES", 8_388_608
        ),
        task_timeout_seconds=_float_env("AI_STUDIO_TASK_TIMEOUT_SECONDS", 300.0),
    )


def json_size(value: Any) -> int:
    if value is None:
        return 0
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        return 0


def enforce_payload_limits(
    *,
    capabilities: Any,
    composition: Any,
    limits: StudioLimits,
) -> None:
    """Reject oversized start payloads before they are persisted or planned."""
    checks = (
        ("capabilities", capabilities, limits.max_capabilities_bytes),
        ("composition", composition, limits.max_composition_bytes),
    )
    for field, value, limit in checks:
        size = json_size(value)
        if size > limit:
            raise ValidationError(
                f"The {field} payload is too large for AI Studio.",
                details={
                    "field": field,
                    "bytes": size,
                    "limit": limit,
                },
            )


def _violation(
    violations: list[dict[str, Any]],
    code: str,
    message: str,
    *,
    limit: int | float,
    actual: int | float,
) -> None:
    violations.append(
        {
            "code": code,
            "message": message,
            "limit": limit,
            "actual": actual,
        }
    )


def enforce_plan_limits(
    plan: AiStudioPlan,
    design: CompositionDesign,
    limits: StudioLimits,
) -> None:
    """Fail closed when a plan exceeds any structural or size budget."""
    violations: list[dict[str, Any]] = []

    if len(plan.stages) > limits.max_plan_stages:
        _violation(
            violations,
            "TOO_MANY_STAGES",
            "The plan has too many stages.",
            limit=limits.max_plan_stages,
            actual=len(plan.stages),
        )

    command_count = sum(len(stage.commands) for stage in plan.stages)
    if command_count > limits.max_plan_commands:
        _violation(
            violations,
            "TOO_MANY_COMMANDS",
            "The plan has too many commands.",
            limit=limits.max_plan_commands,
            actual=command_count,
        )

    for stage in plan.stages:
        if len(stage.commands) > limits.max_stage_commands:
            _violation(
                violations,
                "TOO_MANY_STAGE_COMMANDS",
                f"Stage '{stage.id}' has too many commands.",
                limit=limits.max_stage_commands,
                actual=len(stage.commands),
            )

    if len(plan.assets) > limits.max_plan_assets:
        _violation(
            violations,
            "TOO_MANY_ASSETS",
            "The plan requests too many generated assets.",
            limit=limits.max_plan_assets,
            actual=len(plan.assets),
        )

    if len(design.layers) > limits.max_layers:
        _violation(
            violations,
            "TOO_MANY_LAYERS",
            "The design has too many layers.",
            limit=limits.max_layers,
            actual=len(design.layers),
        )

    size = json_size(plan.model_dump(mode="json", by_alias=True))
    if size > limits.max_plan_bytes:
        _violation(
            violations,
            "PLAN_TOO_LARGE",
            "The serialized plan is too large.",
            limit=limits.max_plan_bytes,
            actual=size,
        )

    if violations:
        raise ValidationError(
            "The composition plan exceeds AI Studio limits.",
            details={"violations": violations},
        )
