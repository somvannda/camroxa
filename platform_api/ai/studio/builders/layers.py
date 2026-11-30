"""Native layer / background / hero command builders."""

from __future__ import annotations

from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign, DesignLayer
from platform_api.ai.studio.models import (
    AiStudioPlan,
    AiStudioPlanStage,
    AiStudioValidationIssue,
)
from platform_api.exceptions import ValidationError

BACKGROUND_STAGE = "background"
HERO_STAGE = "hero"
SPECTRUM_ROLE = "spectrum"
REFERENCE_UNIT = 1000.0


def _stage(plan: AiStudioPlan, stage_id: str) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == stage_id:
            return stage
    raise ValidationError(
        f"Composition plan is missing the '{stage_id}' stage.",
        details={"stage": stage_id},
    )


def _asset_lookup(plan: AiStudioPlan) -> dict[str, str]:
    return {asset.name.casefold(): asset.id for asset in plan.assets}


def _stage_for(layer: DesignLayer) -> str:
    return BACKGROUND_STAGE if layer.role == "background" else HERO_STAGE


def _center(layer: DesignLayer) -> tuple[float, float]:
    return (
        (layer.rect.x + layer.rect.width / 2 - 0.5) * REFERENCE_UNIT,
        -(layer.rect.y + layer.rect.height / 2 - 0.5) * REFERENCE_UNIT,
    )


def _node_capability(
    capabilities: dict[str, Any],
    node_kind: str,
) -> tuple[set[str], set[str]]:
    nodes = capabilities.get("nodeTypes")
    if not isinstance(nodes, list):
        return set(), set()
    for node in nodes:
        if isinstance(node, dict) and node.get("id") == node_kind:
            paths = node.get("animatablePaths")
            parameters = node.get("parameters")
            return (
                {str(path) for path in paths} if isinstance(paths, list) else set(),
                {
                    str(parameter.get("id"))
                    for parameter in parameters
                    if isinstance(parameter, dict) and parameter.get("id")
                }
                if isinstance(parameters, list)
                else set(),
            )
    return set(), set()


def _node_props(
    layer: DesignLayer,
    *,
    capabilities: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, float]]:
    props: dict[str, Any] = {}
    mapping: dict[str, float] = {}
    paths, parameters = _node_capability(capabilities, layer.node_kind)

    def put(path: str, value: float) -> None:
        if not paths or path in paths:
            mapping[path] = round(value, 3)

    x, y = _center(layer)
    put("transform.x", x)
    put("transform.y", y)
    put("transform.z", 0.0)
    put("behaviour.opacity", max(0.0, min(1.0, layer.opacity)) * 100)

    if layer.node_kind == "media":
        if not parameters or "channel.fitToScreen" in parameters:
            props["channel.fitToScreen"] = layer.role == "background"
        if layer.role != "background":
            put("behaviour.scale", max(layer.rect.width, layer.rect.height) * 100)
    else:
        put("transform.scaleX", layer.rect.width * 100)
        put("transform.scaleY", layer.rect.height * 100)

    return props, mapping


def attach_layer_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    capabilities: dict[str, Any],
) -> AiStudioPlan:
    """Attach background/hero layer and node commands to their stages."""
    assets = _asset_lookup(plan)
    existing = {
        command.get("id")
        for stage in plan.stages
        for command in stage.commands
        if isinstance(command, dict)
    }

    for layer in design.layers:
        if layer.role == SPECTRUM_ROLE or layer.node_kind == "effects":
            continue
        stage = _stage(plan, _stage_for(layer))
        layer_ref = f"layer-{layer.id}"
        node_ref = f"node-{layer.id}"
        layer_command_id = f"{layer_ref}:create"
        node_command_id = f"{node_ref}:create"
        if layer_command_id in existing or node_command_id in existing:
            continue

        asset_name = (layer.asset or "").casefold()
        asset_id = assets.get(asset_name) if asset_name else None
        if layer.asset and not asset_id:
            plan.validation.issues.append(
                AiStudioValidationIssue(
                    code="ASSET_NOT_PLANNED",
                    severity="warning",
                    message=f"Design layer '{layer.name}' references an unplanned asset '{layer.asset}'.",
                    component_id=layer.id,
                )
            )

        props, mapping = _node_props(
            layer,
            capabilities=capabilities,
        )
        node_command: dict[str, Any] = {
            "id": node_command_id,
            "op": "node.create",
            "ref": node_ref,
            "kind": layer.node_kind,
            "name": layer.name,
            "layerId": layer_ref,
            "props": props,
            "mapping": mapping,
        }
        if asset_id and layer.node_kind == "media":
            node_command["assetId"] = asset_id
        stage.commands.append(
            {
                "id": layer_command_id,
                "op": "layer.create",
                "ref": layer_ref,
                "name": layer.name,
            }
        )
        stage.commands.append(node_command)
        existing.add(layer_command_id)
        existing.add(node_command_id)

    return plan
