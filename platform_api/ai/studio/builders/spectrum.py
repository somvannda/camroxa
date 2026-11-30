"""Native Spectrum command builder."""

from __future__ import annotations

from typing import Any

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import AiStudioPlan, AiStudioPlanStage
from platform_api.exceptions import ValidationError

SPECTRUM_STAGE = "spectrum"
REFERENCE_UNIT = 1000.0


def _stage(plan: AiStudioPlan) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == SPECTRUM_STAGE:
            return stage
    raise ValidationError("Composition plan is missing the spectrum stage.")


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


def _put_mapping(
    mapping: dict[str, float],
    paths: set[str],
    path: str,
    value: float,
) -> None:
    if not paths or path in paths:
        mapping[path] = round(value, 3)


def _put_prop(
    props: dict[str, Any],
    parameters: set[str],
    key: str,
    value: Any,
) -> None:
    if not parameters or key in parameters:
        props[key] = value


def attach_spectrum_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    capabilities: dict[str, Any],
) -> AiStudioPlan:
    spectrum = design.spectrum
    if spectrum is None:
        return plan
    stage = _stage(plan)
    if any(
        isinstance(command, dict) and command.get("op") == "node.create"
        for command in stage.commands
    ):
        return plan

    layer = next(
        (entry for entry in design.layers if entry.role == "spectrum"),
        None,
    )
    name = layer.name if layer else "Spectrum"
    rect = spectrum.rect
    layer_ref = "spectrum-layer"
    node_ref = "spectrum-node"
    x = (rect.x + rect.width / 2 - 0.5) * REFERENCE_UNIT
    y = -(rect.y + rect.height / 2 - 0.5) * REFERENCE_UNIT
    size = max(rect.width, rect.height) * 100

    paths, parameters = _node_capability(capabilities, "effects")
    props: dict[str, Any] = {}
    mapping: dict[str, float] = {}

    _put_prop(props, parameters, "behaviour.type", spectrum.type)
    _put_prop(props, parameters, "behaviour.draw", spectrum.draw)
    _put_prop(props, parameters, "behaviour.fillStyle", "Stroke")
    _put_prop(props, parameters, "behaviour.mirror", spectrum.mirror)
    color = (
        spectrum.colors[0]
        if spectrum.colors
        else next(iter(design.palette), "#8B5CF6")
    )
    _put_prop(props, parameters, "channel.circleColor", color)

    _put_mapping(mapping, paths, "transform.x", x)
    _put_mapping(mapping, paths, "transform.y", y)
    _put_mapping(mapping, paths, "transform.z", 0)
    _put_mapping(mapping, paths, "behaviour.opacity", 100)
    _put_mapping(mapping, paths, "behaviour.bands", max(1, min(512, spectrum.bands)))
    _put_mapping(mapping, paths, "behaviour.scale", size)
    if spectrum.type in {"Bars", "Custom"}:
        _put_mapping(mapping, paths, "transform.width", rect.width * 100)
        _put_mapping(mapping, paths, "transform.height", rect.height * 100)
    if spectrum.type in {"Circle", "Image"}:
        _put_mapping(mapping, paths, "channel.circleSize", size)

    stage.commands.append(
        {
            "id": "spectrum-layer:create",
            "op": "layer.create",
            "ref": layer_ref,
            "name": name,
        }
    )
    stage.commands.append(
        {
            "id": "spectrum-node:create",
            "op": "node.create",
            "ref": node_ref,
            "kind": "effects",
            "name": name,
            "layerId": layer_ref,
            "props": props,
            "mapping": mapping,
        }
    )
    return plan
