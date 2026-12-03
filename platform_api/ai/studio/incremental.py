"""Incremental modify plans.

A modification starts from a full design (the same blueprint path as generate)
and then diffs it against the live semantic snapshot:

- project fields are patched only when they change;
- existing layers/nodes are matched by name and updated in place;
- nothing unrelated is deleted or recreated;
- analysers, automations, effects that already exist are preserved.

The result is a plan whose commands carry real existing ids. The editor applies
it in one undo group like any other AI build.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.limits import StudioLimits, enforce_plan_limits
from platform_api.ai.studio.models import (
    AiStudioMode,
    AiStudioPlan,
    AiStudioPlanStage,
    AiStudioValidationIssue,
)
from platform_api.ai.studio.planner import (
    _build_full_plan,
    apply_validation,
    validate_plan,
)
from platform_api.exceptions import ValidationError

PROJECT_KEYS = ("width", "height", "fps", "background")
MOTION_STAGES = {"analysers", "automations"}
LAYER_STAGES = {"background", "hero", "spectrum"}
EPSILON = 0.0006


def _stage(plan: AiStudioPlan, stage_id: str) -> AiStudioPlanStage | None:
    for stage in plan.stages:
        if stage.id == stage_id:
            return stage
    return None


def _existing_ids(composition: dict[str, Any]) -> set[str]:
    ids = {"project"}
    for layer in composition.get("layers") or []:
        if isinstance(layer, dict) and layer.get("id"):
            ids.add(str(layer["id"]))
    for node in composition.get("nodes") or []:
        if isinstance(node, dict) and node.get("id"):
            ids.add(str(node["id"]))
    for effect in composition.get("effects") or []:
        if isinstance(effect, dict) and effect.get("id"):
            ids.add(str(effect["id"]))
    return ids


def _patches(plan: AiStudioPlan, composition: dict[str, Any]) -> None:
    stage = _stage(plan, "project")
    if stage is None:
        return
    project = composition.get("project")
    project = project if isinstance(project, dict) else {}
    kept: list[dict[str, Any]] = []
    for command in stage.commands:
        patch = command.get("patch")
        if not isinstance(patch, dict):
            continue
        changed = {
            key: value
            for key, value in patch.items()
            if key in PROJECT_KEYS and project.get(key) != value
        }
        if changed:
            kept.append({**command, "patch": changed})
            previous = {key: project.get(key) for key in changed}
            plan.revert_commands.append(
                {
                    "id": f"revert-{command.get('id', 'project')}",
                    "op": "project.update",
                    "patch": previous,
                }
            )
    stage.commands = kept


def _diff_props(
    command: dict[str, Any],
    existing: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, float]]:
    props: dict[str, Any] = {}
    mapping: dict[str, float] = {}
    for key, value in (command.get("props") or {}).items():
        previous = existing.get(key)
        if key not in existing or previous != value:
            props[key] = value
    for key, value in (command.get("mapping") or {}).items():
        previous = existing.get(key)
        if (
            key not in existing
            or not isinstance(previous, (int, float))
            or abs(float(previous) - float(value)) > EPSILON
        ):
            mapping[key] = value
    return props, mapping


def _layer_and_node_commands(
    plan: AiStudioPlan,
    composition: dict[str, Any],
    affected: set[str],
) -> tuple[set[str], bool]:
    """Return (retained asset ids, revert-completeness)."""
    incomplete_revert = False
    layers = [
        layer
        for layer in composition.get("layers") or []
        if isinstance(layer, dict) and layer.get("id")
    ]
    existing_layer_ids = {str(layer["id"]) for layer in layers}
    layer_by_name = {str(layer.get("name") or "").casefold(): layer for layer in layers}
    nodes = [
        node
        for node in composition.get("nodes") or []
        if isinstance(node, dict) and node.get("id")
    ]
    existing_assets = {
        str(asset.get("id"))
        for asset in composition.get("assets") or []
        if isinstance(asset, dict) and asset.get("id")
    }

    layer_ref_map: dict[str, str] = {}
    retained_assets: set[str] = set()

    for stage_id in LAYER_STAGES:
        stage = _stage(plan, stage_id)
        if stage is None:
            continue
        kept: list[dict[str, Any]] = []
        for command in stage.commands:
            op = command.get("op")
            if op == "layer.create":
                name = str(command.get("name") or "").casefold()
                existing = layer_by_name.get(name)
                if existing is not None:
                    layer_ref_map[str(command.get("ref") or "")] = str(existing["id"])
                    continue
                kept.append(command)
                if command.get("ref"):
                    affected.add(str(command["ref"]))
                continue
            if op == "node.create":
                layer_ref = str(command.get("layerId") or "")
                layer_id = layer_ref_map.get(layer_ref, layer_ref)
                match = next(
                    (
                        node
                        for node in nodes
                        if str(node.get("layerId") or "") == layer_id
                        and str(node.get("kind")) == str(command.get("kind"))
                        and str(node.get("name") or "").casefold()
                        == str(command.get("name") or "").casefold()
                    ),
                    None,
                )
                if match is None:
                    updated = {**command, "layerId": layer_id}
                    kept.append(updated)
                    if command.get("ref"):
                        affected.add(str(command["ref"]))
                    # Adding a node to an existing layer changes that layer too;
                    # scoped validation must see the parent as intentionally touched.
                    if layer_id in existing_layer_ids:
                        affected.add(layer_id)
                    asset_id = updated.get("assetId")
                    if asset_id and str(asset_id) in existing_assets:
                        updated.pop("assetId", None)
                    elif asset_id:
                        retained_assets.add(str(asset_id))
                    continue

                existing_props = match.get("properties")
                existing_props = (
                    existing_props if isinstance(existing_props, dict) else {}
                )
                props, mapping = _diff_props(command, existing_props)
                if not props and not mapping:
                    continue
                update: dict[str, Any] = {
                    "id": f"{command.get('id', match['id'])}:update",
                    "op": "node.setProps",
                    "nodeId": str(match["id"]),
                }
                if props:
                    update["props"] = props
                if mapping:
                    update["mapping"] = mapping
                kept.append(update)
                affected.add(str(match["id"]))

                previous_props = {
                    key: existing_props[key]
                    for key in props
                    if key in existing_props
                }
                previous_mapping = {
                    key: float(existing_props[key])
                    for key in mapping
                    if isinstance(existing_props.get(key), (int, float))
                }
                if previous_props or previous_mapping:
                    inverse: dict[str, Any] = {
                        "id": f"revert-{match['id']}",
                        "op": "node.setProps",
                        "nodeId": str(match["id"]),
                    }
                    if previous_props:
                        inverse["props"] = previous_props
                    if previous_mapping:
                        inverse["mapping"] = previous_mapping
                    plan.revert_commands.append(inverse)
                else:
                    incomplete_revert = True
                continue
            kept.append(command)
        stage.commands = kept
    return retained_assets, incomplete_revert


def _effect_commands(plan: AiStudioPlan, composition: dict[str, Any], affected: set[str]) -> None:
    stage = _stage(plan, "effects")
    if stage is None:
        return
    existing_types = {
        str(effect.get("type"))
        for effect in composition.get("effects") or []
        if isinstance(effect, dict) and effect.get("type")
    }
    kept: list[dict[str, Any]] = []
    for command in stage.commands:
        if command.get("op") == "effect.create" and str(command.get("type")) in existing_types:
            for effect in composition.get("effects") or []:
                if isinstance(effect, dict) and effect.get("type") == command.get("type"):
                    affected.add(str(effect.get("id")))
                    break
            continue
        kept.append(command)
        if command.get("ref"):
            affected.add(str(command["ref"]))
    stage.commands = kept


def _drop_preserved_stages(plan: AiStudioPlan) -> None:
    for stage_id in MOTION_STAGES:
        stage = _stage(plan, stage_id)
        if stage is not None:
            stage.commands = []
    stage = _stage(plan, "assets")
    if stage is not None:
        stage.commands = []


def validate_plan_scope(
    plan: AiStudioPlan,
    composition: dict[str, Any],
) -> None:
    """Every update command must target an existing, affected component."""
    existing = _existing_ids(composition)
    created: set[str] = set()
    for stage in plan.stages:
        for command in stage.commands:
            if command.get("op") in {
                "layer.create",
                "node.create",
                "effect.create",
                "analyzer.create",
                "automation.create",
                "asset.import",
            } and command.get("ref"):
                created.add(str(command["ref"]))
    allowed = existing | created
    affected = set(plan.affected_component_ids)
    for stage in plan.stages:
        for command in stage.commands:
            for key in ("nodeId", "layerId", "effectId", "analyzerId", "automationId"):
                target = command.get(key)
                if target is None:
                    continue
                target = str(target)
                if target not in allowed:
                    raise ValidationError(
                        f"Modify plan targets an unknown component: {target}",
                        details={"command": command.get("id"), "target": target},
                    )
                if target not in affected and target not in created:
                    raise ValidationError(
                        f"Modify plan changes a component outside its scope: {target}",
                        details={"command": command.get("id"), "target": target},
                    )


def _scope_targets(
    options: dict[str, Any] | None,
    composition: dict[str, Any],
) -> tuple[str, str] | None:
    raw = str((options or {}).get("scope") or "").strip().lower()
    if raw in {"", "composition", "whole", "none"}:
        return None
    selection = composition.get("selection")
    selection = selection if isinstance(selection, dict) else {}
    if raw in {"selection", "selected"}:
        node_id = selection.get("nodeId")
        layer_id = selection.get("layerId")
        if isinstance(node_id, str) and node_id:
            return ("node", node_id)
        if isinstance(layer_id, str) and layer_id:
            return ("layer", layer_id)
        return None
    if raw.startswith("node:") and len(raw) > 5:
        return ("node", raw[5:])
    if raw.startswith("layer:") and len(raw) > 6:
        return ("layer", raw[6:])
    return None


def _apply_scope(
    plan: AiStudioPlan,
    composition: dict[str, Any],
    options: dict[str, Any] | None,
) -> None:
    raw = str((options or {}).get("scope") or "").strip().lower()
    if raw in {"", "composition", "whole", "none"}:
        return
    targets = _scope_targets(options, composition)
    if targets is None:
        plan.validation.issues.append(
            AiStudioValidationIssue(
                code="SCOPE_SELECTION_MISSING",
                severity="warning",
                message=(
                    "The prompt was scoped to the current selection, but nothing "
                    "is selected. Select a component and ask again."
                ),
            )
        )
        for stage in plan.stages:
            stage.commands = []
        plan.assets = []
        plan.affected_component_ids = []
        plan.revert_commands = []
        plan.revert_supported = False
        return

    kind, target_id = targets
    plan.assets = []
    node_layers = {
        str(node.get("id")): str(node.get("layerId") or "")
        for node in composition.get("nodes") or []
        if isinstance(node, dict) and node.get("id")
    }
    kept_ids: set[str] = set()
    for stage in plan.stages:
        kept: list[dict[str, Any]] = []
        for command in stage.commands:
            op = str(command.get("op") or "")
            if kind == "node":
                if op == "node.create":
                    continue
                if command.get("nodeId") == target_id:
                    kept.append(command)
                    kept_ids.add(target_id)
                continue
            # layer scope
            if op == "layer.create":
                continue
            if op == "layer.update" and command.get("layerId") == target_id:
                kept.append(command)
                kept_ids.add(target_id)
                continue
            node_id = command.get("nodeId")
            if node_id and node_layers.get(str(node_id)) == target_id:
                kept.append(command)
                kept_ids.add(str(node_id))
        stage.commands = kept

    plan.affected_component_ids = sorted(kept_ids)
    plan.revert_commands = [
        command
        for command in plan.revert_commands
        if (
            command.get("nodeId") == target_id
            if kind == "node"
            else node_layers.get(str(command.get("nodeId"))) == target_id
        )
    ]
    plan.revert_supported = plan.revert_supported and bool(plan.revert_commands)


def build_incremental_plan(
    *,
    session_id: UUID,
    brief: CreativeBrief,
    design: CompositionDesign,
    capabilities: dict[str, Any],
    composition: dict[str, Any],
    limits: StudioLimits,
    options: dict[str, Any] | None = None,
    audio: dict[str, Any] | None = None,
    performance: dict[str, Any] | None = None,
) -> AiStudioPlan:
    full = _build_full_plan(
        session_id=session_id,
        intent=AiStudioMode.MODIFY,
        brief=brief,
        design=design,
        capabilities=capabilities,
        limits=limits,
        options=options,
        audio=audio,
        performance=performance,
    )
    _drop_preserved_stages(full)
    affected: set[str] = set()
    _patches(full, composition)
    if any(
        stage.commands for stage in full.stages if stage.id == "project"
    ):
        affected.add("project")

    retained_assets, incomplete_revert = _layer_and_node_commands(
        full, composition, affected
    )
    _effect_commands(full, composition, affected)

    create_ops = {
        "layer.create",
        "node.create",
        "effect.create",
        "analyzer.create",
        "automation.create",
        "asset.import",
    }
    has_creates = any(
        command.get("op") in create_ops
        for stage in full.stages
        for command in stage.commands
    )
    full.revert_supported = (
        bool(full.revert_commands) and not has_creates and not incomplete_revert
    )

    full.assets = [
        asset for asset in full.assets if str(asset.id) in retained_assets
    ]
    affected.update(str(asset.id) for asset in full.assets)

    full.intent = AiStudioMode.MODIFY
    full.summary = f"Modify: {full.summary}"
    full.assumptions = [
        "Only components that differ from the live composition are changed.",
        "Existing ids, asset bindings and unrelated layers are preserved.",
    ]
    full.affected_component_ids = sorted(affected)
    _apply_scope(full, composition, options)

    validate_plan(full)
    validate_plan_scope(full, composition)
    apply_validation(
        full,
        capabilities,
        limits=limits,
        performance=performance,
    )
    enforce_plan_limits(full, design, limits)
    return full
