"""Composition plan validation.

The editor remains the final authority. This validator catches malformed plans,
unsupported native kinds, broken references and obvious performance issues
before a plan is sent to the desktop.
"""

from __future__ import annotations

import re
from typing import Any

from platform_api.ai.studio.limits import StudioLimits, get_studio_limits
from platform_api.ai.studio.models import (
    AiStudioPlan,
    AiStudioValidation,
    AiStudioValidationIssue,
)

KNOWN_COMMANDS = {
    "project.update",
    "layer.create",
    "layer.update",
    "layer.delete",
    "layer.reorder",
    "layer.moveNode",
    "node.create",
    "node.update",
    "node.setProps",
    "node.delete",
    "node.duplicate",
    "node.reorder",
    "effect.create",
    "effect.update",
    "effect.delete",
    "effect.reorder",
    "analyzer.create",
    "analyzer.update",
    "analyzer.delete",
    "analyzer.bind",
    "automation.create",
    "automation.update",
    "automation.delete",
    "asset.import",
    "asset.remove",
}

HEAVY_NODES = {"particles", "particle-lines", "particle-system", "confetti", "shader-item"}
PARTICLE_NODES = {"particles", "particle-lines", "particle-system", "confetti"}
HEAVY_EFFECTS = {
    "bloom",
    "glow-bloom",
    "god-rays",
    "box-blur",
    "two-pass-blur",
    "channel-blur",
    "displacement",
    "liquify",
    "glitch",
    "vhs",
    "vhs2",
}


def _issue(
    issues: list[AiStudioValidationIssue],
    severity: str,
    code: str,
    message: str,
    *,
    path: str | None = None,
    component_id: str | None = None,
) -> None:
    issues.append(
        AiStudioValidationIssue(
            code=code,
            severity=severity,
            message=message,
            path=path,
            component_id=component_id,
        )
    )


def _node_capabilities(capabilities: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    nodes = capabilities.get("nodeTypes")
    if not isinstance(nodes, list):
        return result
    for node in nodes:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        paths = node.get("animatablePaths")
        parameters = node.get("parameters")
        result[str(node["id"])] = {
            "paths": {str(path) for path in paths} if isinstance(paths, list) else set(),
            "parameters": {
                str(parameter.get("id"))
                for parameter in parameters
                if isinstance(parameter, dict) and parameter.get("id")
            }
            if isinstance(parameters, list)
            else set(),
        }
    return result


def _effect_types(capabilities: dict[str, Any]) -> set[str]:
    effects = capabilities.get("effects")
    if not isinstance(effects, list):
        return set()
    return {
        str(entry.get("type"))
        for entry in effects
        if isinstance(entry, dict) and entry.get("type")
    }


def _spectrum_types(capabilities: dict[str, Any]) -> set[str]:
    spectrums = capabilities.get("spectrums")
    if not isinstance(spectrums, dict):
        return set()
    values = spectrums.get("types")
    return {str(value) for value in values} if isinstance(values, list) else set()


DEFAULT_EASINGS = {
    "linear",
    "easeInQuad",
    "easeOutQuad",
    "easeInOutQuad",
    "easeInCubic",
    "easeOutCubic",
    "easeInOutCubic",
    "easeInQuart",
    "easeOutQuart",
    "easeInOutQuart",
    "easeInQuint",
    "easeOutQuint",
    "easeInOutQuint",
    "easeInSine",
    "easeOutSine",
    "easeInOutSine",
    "easeInCirc",
    "easeOutCirc",
    "easeInOutCirc",
    "easeInExpo",
    "easeOutExpo",
    "easeInOutExpo",
    "easeInBack",
    "easeOutBack",
    "easeInOutBack",
    "easeInElastic",
    "easeOutElastic",
    "easeInOutElastic",
    "easeInBounce",
    "easeOutBounce",
    "easeInOutBounce",
    "hold",
    "ease-in",
    "ease-out",
}

MAX_FORMULA_LENGTH = 500
FORMULA_FORBIDDEN = set(";{}[]\"'`\\")
FORMULA_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ALLOWED_FORMULA_IDENTIFIERS = {
    "t",
    "p",
    "a",
    "m",
    "d",
    "rx",
    "ry",
    "u1",
    "u2",
    "u3",
    "u4",
    "u5",
    "g1",
    "g2",
    "g3",
    "g4",
    "g5",
    "pi",
    "e",
    "sin",
    "cos",
    "tan",
    "asin",
    "acos",
    "atan",
    "atan2",
    "sqrt",
    "abs",
    "exp",
    "ln",
    "log",
    "floor",
    "ceil",
    "round",
    "sign",
    "sgn",
    "pow",
    "min",
    "max",
    "tanh",
    "clamp",
    "linear",
    "noise",
}


def _easing_set(capabilities: dict[str, Any]) -> set[str]:
    automations = capabilities.get("automations")
    if isinstance(automations, dict):
        values = automations.get("easings")
        if isinstance(values, list) and values:
            return {str(value) for value in values}
    return set(DEFAULT_EASINGS)


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _valid_keyframes(
    keyframes: Any,
    easings: set[str],
) -> str | None:
    if not isinstance(keyframes, list) or not keyframes:
        return "property automation needs keyframes"
    previous_t = -1.0
    for entry in keyframes:
        if not isinstance(entry, dict):
            return "each keyframe must be an object"
        t = entry.get("t")
        value = entry.get("value")
        easing = entry.get("easing")
        if not _finite(t) or float(t) < 0:
            return "keyframe times must be finite and >= 0"
        if float(t) < previous_t:
            return "keyframes must be ordered by time"
        previous_t = float(t)
        if not _finite(value):
            return "keyframe values must be finite"
        if isinstance(easing, str) and easings and easing not in easings:
            return f"unknown keyframe easing: {easing}"
    return None


def _valid_formula(formula: Any) -> str | None:
    if not isinstance(formula, str) or not formula.strip():
        return "math automation needs a formula"
    if len(formula) > MAX_FORMULA_LENGTH:
        return "the formula is too long"
    if any(character in FORMULA_FORBIDDEN for character in formula):
        return "the formula contains unsupported characters"
    for identifier in FORMULA_IDENTIFIER.findall(formula):
        if identifier.lower() not in ALLOWED_FORMULA_IDENTIFIERS:
            return f"unknown formula identifier: {identifier}"
    return None


def _valid_impact(impact: Any) -> str | None:
    if not isinstance(impact, dict):
        return "audio-impact automation needs impact settings"
    for key in ("min", "max", "sensitivity", "smoothing", "floor", "ceiling"):
        if key in impact and not _finite(impact.get(key)):
            return f"impact.{key} must be a finite number"
    minimum = impact.get("min")
    maximum = impact.get("max")
    if _finite(minimum) and _finite(maximum) and float(maximum) < float(minimum):
        return "impact.max must be >= impact.min"
    smoothing = impact.get("smoothing")
    if _finite(smoothing) and not 0 <= float(smoothing) <= 1:
        return "impact.smoothing must be between 0 and 1"
    sensitivity = impact.get("sensitivity")
    if _finite(sensitivity) and not 0 <= float(sensitivity) <= 5:
        return "impact.sensitivity must be between 0 and 5"
    return None


def _validate_stage_graph(
    plan: AiStudioPlan,
    issues: list[AiStudioValidationIssue],
) -> set[str]:
    stage_ids = [stage.id for stage in plan.stages]
    if not stage_ids:
        _issue(issues, "error", "PLAN_NO_STAGES", "The plan has no stages.")
        return set()
    if len(stage_ids) != len(set(stage_ids)):
        _issue(issues, "error", "PLAN_DUPLICATE_STAGE", "The plan has duplicate stage ids.")
    ids = set(stage_ids)
    dependencies = {stage.id: list(stage.depends_on) for stage in plan.stages}
    for stage_id, deps in dependencies.items():
        for dependency in deps:
            if dependency not in ids:
                _issue(
                    issues,
                    "error",
                    "PLAN_MISSING_DEPENDENCY",
                    f"Stage '{stage_id}' depends on missing stage '{dependency}'.",
                    path=stage_id,
                )
    remaining = set(ids)
    ordered: set[str] = set()
    while remaining:
        ready = {stage_id for stage_id in remaining if set(dependencies[stage_id]) <= ordered}
        if not ready:
            _issue(
                issues,
                "error",
                "PLAN_STAGE_CYCLE",
                "The plan stage graph contains a cycle.",
                path=",".join(sorted(remaining)),
            )
            break
        ordered.update(ready)
        remaining.difference_update(ready)
    return ids


def _command_list(plan: AiStudioPlan) -> list[tuple[str, dict[str, Any]]]:
    commands: list[tuple[str, dict[str, Any]]] = []
    for stage in plan.stages:
        for command in stage.commands:
            if isinstance(command, dict):
                commands.append((stage.id, command))
    return commands


def validate_plan_report(
    plan: AiStudioPlan,
    capabilities: dict[str, Any],
    *,
    limits: StudioLimits | None = None,
    measured: dict[str, Any] | None = None,
) -> AiStudioValidation:
    issues: list[AiStudioValidationIssue] = []
    budget = limits or get_studio_limits()
    checked = [
        "stages",
        "commands",
        "references",
        "native-kinds",
        "properties",
        "automations",
        "audio",
        "performance",
    ]
    _validate_stage_graph(plan, issues)

    nodes = _node_capabilities(capabilities)
    effect_types = _effect_types(capabilities)
    spectrum_types = _spectrum_types(capabilities)
    asset_ids = {asset.id for asset in plan.assets}
    layer_refs = {
        str(command.get("ref"))
        for _, command in _command_list(plan)
        if command.get("op") == "layer.create" and command.get("ref")
    }
    node_refs = {
        str(command.get("ref"))
        for _, command in _command_list(plan)
        if command.get("op") == "node.create" and command.get("ref")
    }
    node_kind_by_ref = {
        str(command.get("ref")): str(command.get("kind"))
        for _, command in _command_list(plan)
        if command.get("op") == "node.create" and command.get("ref")
    }
    analyzer_refs = {
        str(command.get("ref"))
        for _, command in _command_list(plan)
        if command.get("op") == "analyzer.create" and command.get("ref")
    }
    analyzer_bindings: set[str] = set()
    for _, command in _command_list(plan):
        if command.get("op") not in {"analyzer.create", "analyzer.bind"}:
            continue
        bind = command.get("bind")
        if isinstance(bind, list):
            analyzer_bindings.update(str(entry) for entry in bind)
        node_ids = command.get("nodeIds")
        if isinstance(node_ids, list):
            analyzer_bindings.update(str(entry) for entry in node_ids)
    easings = _easing_set(capabilities)
    command_ids: set[str] = set()

    for stage_id, command in _command_list(plan):
        op = command.get("op")
        if not isinstance(op, str) or op not in KNOWN_COMMANDS:
            _issue(
                issues,
                "error",
                "PLAN_UNKNOWN_COMMAND",
                f"Unknown editor command: {op}",
                path=stage_id,
            )
            continue
        command_id = command.get("id")
        if isinstance(command_id, str):
            if command_id in command_ids:
                _issue(
                    issues,
                    "error",
                    "PLAN_DUPLICATE_COMMAND",
                    f"Duplicate command id: {command_id}",
                    path=stage_id,
                )
            command_ids.add(command_id)

        if op == "layer.create":
            if not isinstance(command.get("name"), str) or not command.get("name"):
                _issue(
                    issues,
                    "error",
                    "PLAN_LAYER_NAME",
                    "layer.create needs a name.",
                    path=stage_id,
                )
        elif op == "node.create":
            kind = command.get("kind")
            if not isinstance(kind, str) or kind not in nodes:
                _issue(
                    issues,
                    "error",
                    "PLAN_NODE_KIND",
                    f"Unsupported native node kind: {kind}",
                    path=stage_id,
                )
                continue
            layer_id = command.get("layerId")
            if layer_id and str(layer_id) not in layer_refs:
                _issue(
                    issues,
                    "error",
                    "PLAN_LAYER_REF",
                    f"Node references an unknown layer ref: {layer_id}",
                    path=stage_id,
                )
            asset_id = command.get("assetId")
            if asset_id and str(asset_id) not in asset_ids:
                _issue(
                    issues,
                    "error",
                    "PLAN_ASSET_REF",
                    f"Node references an unknown asset: {asset_id}",
                    path=stage_id,
                )
            paths = nodes[kind]["paths"]
            mapping = command.get("mapping")
            if isinstance(mapping, dict):
                for path in mapping:
                    if paths and path not in paths:
                        _issue(
                            issues,
                            "error",
                            "PLAN_MAPPING_PATH",
                            f"Node kind '{kind}' has no animatable path '{path}'.",
                            path=stage_id,
                        )
            parameters = nodes[kind]["parameters"]
            props = command.get("props")
            if isinstance(props, dict):
                for key in props:
                    if parameters and key not in parameters:
                        _issue(
                            issues,
                            "error",
                            "PLAN_NODE_PARAM",
                            f"Node kind '{kind}' has no controller '{key}'.",
                            path=stage_id,
                        )
            if kind == "effects" and isinstance(props, dict):
                spectrum_type = props.get("behaviour.type")
                if (
                    isinstance(spectrum_type, str)
                    and spectrum_types
                    and spectrum_type not in spectrum_types
                ):
                    _issue(
                        issues,
                        "error",
                        "PLAN_SPECTRUM_TYPE",
                        f"Unsupported spectrum type: {spectrum_type}",
                        path=stage_id,
                    )
        elif op == "effect.create":
            effect_type = command.get("type")
            if not isinstance(effect_type, str) or effect_type not in effect_types:
                _issue(
                    issues,
                    "error",
                    "PLAN_EFFECT_TYPE",
                    f"Unsupported native effect: {effect_type}",
                    path=stage_id,
                )
            targets = command.get("targets")
            if not isinstance(targets, list) or not targets:
                _issue(
                    issues,
                    "error",
                    "PLAN_EFFECT_TARGET",
                    "effect.create needs targets.",
                    path=stage_id,
                )
            else:
                for target in targets:
                    if target != "global" and str(target) not in layer_refs:
                        _issue(
                            issues,
                            "error",
                            "PLAN_EFFECT_LAYER_REF",
                            f"Effect targets an unknown layer: {target}",
                            path=stage_id,
                        )
        elif op == "analyzer.create":
            settings = command.get("settings")
            if isinstance(settings, dict):
                frequency = settings.get("frequencyRange")
                if (
                    not isinstance(frequency, list)
                    or len(frequency) != 2
                    or not all(isinstance(value, (int, float)) for value in frequency)
                    or frequency[1] <= frequency[0]
                ):
                    _issue(
                        issues,
                        "error",
                        "PLAN_ANALYZER_RANGE",
                        "Analyzer frequencyRange must be [low, high].",
                        path=stage_id,
                    )
            bind = command.get("bind")
            if isinstance(bind, list):
                for node_ref in bind:
                    if str(node_ref) not in node_refs:
                        _issue(
                            issues,
                            "error",
                            "PLAN_ANALYZER_BIND",
                            f"Analyzer binds an unknown node: {node_ref}",
                            path=stage_id,
                        )
        elif op == "automation.create":
            target = command.get("target")
            property_id: Any = None
            node_ref: Any = None
            if not isinstance(target, dict):
                _issue(
                    issues,
                    "error",
                    "PLAN_AUTOMATION_TARGET",
                    "automation.create needs a target.",
                    path=stage_id,
                )
            elif target.get("kind") == "node":
                node_ref = target.get("nodeId")
                property_id = target.get("propertyId")
                if str(node_ref) not in node_refs:
                    _issue(
                        issues,
                        "error",
                        "PLAN_AUTOMATION_NODE",
                        f"Automation targets an unknown node: {node_ref}",
                        path=stage_id,
                    )
                else:
                    kind = node_kind_by_ref.get(str(node_ref))
                    paths = nodes.get(kind or "", {}).get("paths", set())
                    if not isinstance(property_id, str) or not property_id:
                        _issue(
                            issues,
                            "error",
                            "PLAN_AUTOMATION_PROPERTY",
                            "A node automation needs a propertyId.",
                            path=stage_id,
                        )
                    elif paths and property_id not in paths:
                        _issue(
                            issues,
                            "error",
                            "PLAN_AUTOMATION_PATH",
                            f"Node kind '{kind}' has no animatable path '{property_id}'.",
                            path=stage_id,
                        )
            automation_type = command.get("type")
            if automation_type == "property":
                problem = _valid_keyframes(command.get("keyframes"), easings)
                if problem:
                    _issue(
                        issues,
                        "error",
                        "PLAN_AUTOMATION_KEYFRAMES",
                        f"Invalid keyframes: {problem}.",
                        path=stage_id,
                    )
            elif automation_type == "math":
                problem = _valid_formula(command.get("formula"))
                if problem:
                    _issue(
                        issues,
                        "error",
                        "PLAN_AUTOMATION_FORMULA",
                        f"Invalid math formula: {problem}.",
                        path=stage_id,
                    )
                units = command.get("units")
                if units is not None and (
                    not isinstance(units, list)
                    or len(units) != 5
                    or not all(_finite(entry) for entry in units)
                ):
                    _issue(
                        issues,
                        "error",
                        "PLAN_AUTOMATION_UNITS",
                        "Math automation units must be five finite numbers.",
                        path=stage_id,
                    )
            elif automation_type == "audioImpact":
                problem = _valid_impact(command.get("impact"))
                if problem:
                    _issue(
                        issues,
                        "error",
                        "PLAN_AUTOMATION_IMPACT",
                        problem[0].upper() + problem[1:] + ".",
                        path=stage_id,
                    )
            else:
                _issue(
                    issues,
                    "error",
                    "PLAN_AUTOMATION_TYPE",
                    f"Unknown automation type: {automation_type}",
                    path=stage_id,
                )
            analyzer = command.get("audioAnalyzer")
            if analyzer and str(analyzer) not in analyzer_refs:
                _issue(
                    issues,
                    "error",
                    "PLAN_AUTOMATION_ANALYZER",
                    f"Automation references an unknown analyzer: {analyzer}",
                    path=stage_id,
                )
        elif op == "asset.import":
            url = command.get("url")
            if not isinstance(url, str) or not url:
                _issue(
                    issues,
                    "error",
                    "PLAN_ASSET_URL",
                    "asset.import needs a URL.",
                    path=stage_id,
                )

    has_audio_automation = any(
        command.get("op") == "automation.create"
        and command.get("type") == "audioImpact"
        for _, command in _command_list(plan)
    )
    if has_audio_automation and not analyzer_refs:
        _issue(
            issues,
            "warning",
            "AUDIO_ANALYSER_MISSING",
            "Audio automations exist without any analyzer.",
            path="audio",
        )
    if has_audio_automation and "spectrum-node" not in analyzer_bindings:
        _issue(
            issues,
            "warning",
            "AUDIO_SPECTRUM_UNBOUND",
            "No analyzer is bound to the spectrum node, so the spectrum will not react.",
            path="audio",
        )

    has_asset_import = any(
        command.get("op") == "asset.import" for _, command in _command_list(plan)
    )
    if plan.assets and not has_asset_import:
        _issue(
            issues,
            "warning",
            "PLAN_ASSETS_PENDING",
            "Planned assets have no asset.import commands yet.",
            path="assets",
        )

    command_list = [command for _, command in _command_list(plan)]
    total_nodes = sum(
        1 for command in command_list if command.get("op") == "node.create"
    )
    layer_count = sum(
        1 for command in command_list if command.get("op") == "layer.create"
    )
    heavy_nodes = sum(
        1
        for command in command_list
        if command.get("op") == "node.create" and command.get("kind") in HEAVY_NODES
    )
    heavy_effects = sum(
        1
        for command in command_list
        if command.get("op") == "effect.create" and command.get("type") in HEAVY_EFFECTS
    )
    particles = sum(
        1
        for command in command_list
        if command.get("op") == "node.create" and command.get("kind") in PARTICLE_NODES
    )

    width = height = 0
    for command in command_list:
        if command.get("op") != "project.update":
            continue
        patch = command.get("patch")
        if isinstance(patch, dict):
            width = int(patch.get("width") or width)
            height = int(patch.get("height") or height)
    if not width or not height:
        canvas = capabilities.get("canvas")
        defaults = canvas.get("defaults") if isinstance(canvas, dict) else None
        if isinstance(defaults, dict):
            width = int(defaults.get("width") or 0)
            height = int(defaults.get("height") or 0)
    pixels = width * height

    measured = measured if isinstance(measured, dict) else {}
    frame_ms = measured.get("averageMs", measured.get("averageFrameMs"))
    try:
        frame_ms = float(frame_ms) if frame_ms is not None else None
    except (TypeError, ValueError):
        frame_ms = None

    if heavy_nodes > budget.max_heavy_nodes:
        _issue(
            issues,
            "warning",
            "PLAN_HEAVY_NODES",
            f"{heavy_nodes} heavy native nodes are planned (budget {budget.max_heavy_nodes}).",
            path="performance",
        )
    if heavy_effects > budget.max_heavy_effects:
        _issue(
            issues,
            "warning",
            "PLAN_HEAVY_EFFECTS",
            f"{heavy_effects} heavy global effects are planned (budget {budget.max_heavy_effects}).",
            path="performance",
        )
    if total_nodes > budget.max_total_nodes:
        _issue(
            issues,
            "warning",
            "PLAN_TOO_MANY_NODES",
            f"{total_nodes} nodes are planned (budget {budget.max_total_nodes}).",
            path="performance",
        )
    if particles > budget.max_particles:
        _issue(
            issues,
            "warning",
            "PLAN_TOO_MANY_PARTICLES",
            f"{particles} particle systems are planned (budget {budget.max_particles}).",
            path="performance",
        )
    if pixels and pixels > budget.max_resolution_pixels:
        _issue(
            issues,
            "warning",
            "PLAN_RESOLUTION_HEAVY",
            f"{width}x{height} is above the performance budget.",
            path="performance",
        )
    if frame_ms is not None and frame_ms > budget.max_frame_ms:
        _issue(
            issues,
            "warning",
            "PLAN_SLOW_FRAME_TIME",
            f"The live preview measured {frame_ms:.1f} ms per frame "
            f"(budget {budget.max_frame_ms:.1f} ms).",
            path="performance",
        )

    performance = {
        "nodes": total_nodes,
        "layers": layer_count,
        "heavyNodes": heavy_nodes,
        "heavyEffects": heavy_effects,
        "particles": particles,
        "width": width,
        "height": height,
        "pixels": pixels,
        "measuredFrameMs": round(frame_ms, 3) if frame_ms is not None else None,
        "budget": {
            "nodes": budget.max_total_nodes,
            "heavyNodes": budget.max_heavy_nodes,
            "heavyEffects": budget.max_heavy_effects,
            "particles": budget.max_particles,
            "resolutionPixels": budget.max_resolution_pixels,
            "frameMs": budget.max_frame_ms,
        },
    }

    return AiStudioValidation(
        ok=not any(issue.severity == "error" for issue in issues),
        issues=issues,
        checked=checked,
        performance=performance,
    )
