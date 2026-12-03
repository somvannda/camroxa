"""Native layer / background / hero command builders."""

from __future__ import annotations

import re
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

_STOPWORDS = {
    "a",
    "an",
    "and",
    "at",
    "by",
    "for",
    "from",
    "in",
    "of",
    "on",
    "the",
    "to",
    "with",
}


def _stage(plan: AiStudioPlan, stage_id: str) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == stage_id:
            return stage
    raise ValidationError(
        f"Composition plan is missing the '{stage_id}' stage.",
        details={"stage": stage_id},
    )


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.casefold())
        if token and token not in _STOPWORDS
    }


def _particle_color(palette: list[str] | None) -> str:
    """Pick a bright cyan-ish palette entry; dark background colors vanish."""
    best: str | None = None
    best_score = -1.0
    for color in palette or []:
        text = str(color or "").strip().lstrip("#")
        if len(text) != 6:
            continue
        try:
            red, green, blue = (int(text[index : index + 2], 16) for index in (0, 2, 4))
        except ValueError:
            continue
        luminance = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255
        if not 0.18 <= luminance <= 0.92:
            continue
        score = (blue + green) - red
        if score > best_score:
            best_score = score
            best = str(color)
    return best or "#00E5FF"


def _pick_asset(
    plan: AiStudioPlan,
    layer: DesignLayer,
    used: set[str],
) -> Any | None:
    """Resolve the image for a media layer.

    The design agent is supposed to copy an asset name from the brief, but it
    often leaves ``asset`` empty or paraphrases it. Match explicitly first,
    then by name tokens and role so a generated image is never silently
    dropped (which used to leave blank media nodes and a black preview).
    """
    wanted = (layer.asset or "").strip().casefold()
    if wanted:
        for asset in plan.assets:
            if asset.name.strip().casefold() == wanted:
                return asset

    candidates = [asset for asset in plan.assets if str(asset.id) not in used]
    if not candidates:
        if layer.role not in {"background", "hero"}:
            return None
        # A primary layer is better off reusing a planned image than rendering
        # an empty media node; the role/category score below still filters it.
        candidates = list(plan.assets)
    if not candidates:
        return None

    wanted_tokens = _tokens(" ".join(filter(None, [layer.asset or "", layer.name or ""])))
    role = (layer.role or "").casefold()

    def score(asset: Any) -> int:
        value = len(wanted_tokens & _tokens(asset.name)) * 10
        category = str(getattr(asset, "category", "") or "").casefold()
        if role == "background":
            value += 6 if category == "background" else -4
        else:
            value += 6 if category != "background" else -4
        return value

    best = max(candidates, key=score)
    return best if score(best) > 0 else None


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
    palette: list[str] | None = None,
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
        if layer.node_kind == "noise":
            # Noise renders a full-frame static field. The design agent likes to
            # use it for "haze"/"grain"; at its default opacity it becomes a
            # white TV-static rectangle that hides the composition. Keep it as a
            # faint, animated texture instead.
            put("behaviour.opacity", 12.0)
            if not parameters or "blending.opacity" in parameters:
                props["blending.opacity"] = 12
            if not parameters or "behaviour.animate" in parameters:
                props["behaviour.animate"] = True
            if not parameters or "behaviour.animateSpeed" in parameters:
                props["behaviour.animateSpeed"] = 0.2
        if layer.node_kind == "particles":
            # The particle node has its own colour, count and sprite; without
            # them "plankton" is a default white particle field.
            if "appearance.color" in parameters:
                props["appearance.color"] = _particle_color(palette)
            if "appearance.amount" in parameters:
                props["appearance.amount"] = 120
            if "appearance.particleImage" in parameters:
                props["appearance.particleImage"] = (
                    "/media/particles/circle_05_alpha.webp"
                )
            if "appearance.fadeIn" in parameters:
                props["appearance.fadeIn"] = True
            if "appearance.fadeOut" in parameters:
                props["appearance.fadeOut"] = True
            if "appearance.constantSize" in parameters:
                props["appearance.constantSize"] = True

    return props, mapping


def attach_layer_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
    capabilities: dict[str, Any],
) -> AiStudioPlan:
    """Attach background/hero layer and node commands to their stages."""
    used_assets: set[str] = set()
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

        explicit_asset = bool((layer.asset or "").strip())
        should_bind = explicit_asset or layer.role in {"background", "hero"}
        picked = (
            _pick_asset(plan, layer, used_assets)
            if layer.node_kind == "media" and should_bind
            else None
        )
        asset_id = str(picked.id) if picked is not None else None
        if asset_id is not None:
            used_assets.add(asset_id)
        if (
            layer.role in {"background", "hero"}
            and layer.node_kind == "media"
            and not asset_id
        ):
            plan.validation.issues.append(
                AiStudioValidationIssue(
                    code="MEDIA_LAYER_WITHOUT_ASSET",
                    severity="warning",
                    message=(
                        f"Design layer '{layer.name}' is a media layer but no "
                        "planned image could be assigned to it."
                    ),
                    component_id=layer.id,
                )
            )
        elif layer.asset and not asset_id:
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
            palette=design.palette,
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
