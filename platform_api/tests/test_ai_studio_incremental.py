"""Incremental modify-plan tests."""

from __future__ import annotations

from uuid import uuid4

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    DesignCanvas,
    DesignLayer,
    NormalizedRect,
    SpectrumDesign,
)
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.models import AiStudioMode
from platform_api.ai.studio.planner import build_plan

CAPABILITIES = {
    "registryVersion": "editor:1:incremental",
    "nodeTypes": [
        {
            "id": "media",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
                "transform.x",
                "transform.y",
                "transform.z",
            ],
            "parameters": [{"id": "channel.fitToScreen"}],
        },
        {
            "id": "effects",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.bands",
                "behaviour.scale",
                "behaviour.feather",
                "transform.x",
                "transform.y",
                "transform.z",
                "channel.circleSize",
            ],
            "parameters": [
                {"id": "behaviour.type"},
                {"id": "behaviour.draw"},
                {"id": "behaviour.fillStyle"},
                {"id": "behaviour.mirror"},
                {"id": "channel.circleColor"},
            ],
        },
        {
            "id": "skia-text",
            "animatablePaths": [
                "transform.x",
                "transform.y",
                "transform.z",
                "transform.scaleX",
                "transform.scaleY",
            ],
            "parameters": [],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [],
}


def design(*, with_title: bool = False, background: str = "#05070d") -> CompositionDesign:
    layers = [
        DesignLayer(
            id="spectrum",
            name="Bass ring",
            role="spectrum",
            node_kind="effects",
            order=0,
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
        )
    ]
    if with_title:
        layers.append(
            DesignLayer(
                id="title",
                name="Title",
                role="text",
                node_kind="skia-text",
                order=1,
                rect=NormalizedRect(x=0.2, y=0.72, width=0.6, height=0.12),
            )
        )
    return CompositionDesign(
        canvas=DesignCanvas(width=1920, height=1080, aspect="16:9", fps=30),
        background=background,
        layers=layers,
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            bands=64,
            colors=["#F72585"],
            mirror=False,
            draw="Line",
        ),
        audio_reactive=True,
    )


def composition(background: str = "#05070d", title: bool = False) -> dict:
    layers = [
        {"id": "layer-spectrum", "name": "Bass ring", "nodeIds": ["node-spectrum"]}
    ]
    nodes = [
        {
            "id": "node-spectrum",
            "kind": "effects",
            "name": "Bass ring",
            "layerId": "layer-spectrum",
            "properties": {
                "behaviour.type": "Circle",
                "behaviour.draw": "Line",
                "behaviour.fillStyle": "Stroke",
                "behaviour.mirror": False,
                "channel.circleColor": "#8B5CF6",
                "behaviour.scale": 40.0,
                "behaviour.bands": 64,
                "behaviour.opacity": 100.0,
                "transform.x": 0.0,
                "transform.y": 0.0,
                "transform.z": 0.0,
                "channel.circleSize": 40.0,
            },
        }
    ]
    if title:
        layers.append({"id": "layer-title", "name": "Title", "nodeIds": ["node-title"]})
        nodes.append(
            {
                "id": "node-title",
                "kind": "skia-text",
                "name": "Title",
                "layerId": "layer-title",
                "properties": {},
            }
        )
    return {
        "schemaVersion": 1,
        "project": {
            "id": "project-1",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "background": background,
            "duration": 10,
        },
        "layers": layers,
        "nodes": nodes,
        "effects": [],
        "analysers": [],
        "automations": [],
        "assets": [],
        "selection": {"nodeId": None, "layerId": None},
        "audio": {"loaded": False, "name": "", "duration": 0, "impactMax": 0},
        "registryVersion": "editor:1:incremental",
    }


def plan_for(
    *,
    design_obj: CompositionDesign,
    composition_obj: dict,
    options: dict | None = None,
):
    return build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.MODIFY,
        brief=CreativeBrief(style="Cyberpunk", subject="Bass ring", spectrum="Circle"),
        design=design_obj,
        capabilities=CAPABILITIES,
        composition=composition_obj,
        options=options,
    )


def commands(plan, stage_id: str):
    stage = next((entry for entry in plan.stages if entry.id == stage_id), None)
    return stage.commands if stage else []


def test_only_the_changed_property_is_updated() -> None:
    plan = plan_for(
        design_obj=design(),
        composition_obj=composition(),
    )
    assert plan.intent is AiStudioMode.MODIFY
    assert plan.summary.startswith("Modify:")

    project_commands = commands(plan, "project")
    assert project_commands == []

    spectrum_commands = commands(plan, "spectrum")
    assert len(spectrum_commands) == 1
    update = spectrum_commands[0]
    assert update["op"] == "node.setProps"
    assert update["nodeId"] == "node-spectrum"
    assert update["props"] == {"channel.circleColor": "#F72585"}
    assert "mapping" not in update
    assert not any(command["op"] == "layer.create" for command in spectrum_commands)

    assert commands(plan, "analysers") == []
    assert commands(plan, "automations") == []
    assert commands(plan, "effects") == []
    assert plan.assets == []
    assert set(plan.affected_component_ids) == {"node-spectrum"}
    assert plan.revert_supported is True
    assert plan.revert_commands == [
        {
            "id": "revert-node-spectrum",
            "op": "node.setProps",
            "nodeId": "node-spectrum",
            "props": {"channel.circleColor": "#8B5CF6"},
        }
    ]


def test_new_layer_is_created_without_touching_existing_ones() -> None:
    design_obj = design(with_title=True)
    design_obj.spectrum.colors = ["#8B5CF6"]
    plan = plan_for(
        design_obj=design_obj,
        composition_obj=composition(),
    )
    spectrum_commands = commands(plan, "spectrum")
    assert spectrum_commands == []

    hero_commands = commands(plan, "hero")
    assert [command["op"] for command in hero_commands] == [
        "layer.create",
        "node.create",
    ]
    assert hero_commands[0]["name"] == "Title"
    assert hero_commands[1]["kind"] == "skia-text"
    assert hero_commands[1]["layerId"] == hero_commands[0]["ref"]
    assert "node-spectrum" not in plan.affected_component_ids
    assert plan.revert_supported is False


def test_project_patch_only_contains_changed_fields() -> None:
    design_obj = design(background="#03040a")
    design_obj.spectrum.colors = ["#8B5CF6"]
    plan = plan_for(
        design_obj=design_obj,
        composition_obj=composition(),
    )
    project_commands = commands(plan, "project")
    assert len(project_commands) == 1
    assert project_commands[0]["patch"] == {"background": "#03040a"}
    assert "project" in plan.affected_component_ids
    assert plan.revert_supported is True
    assert plan.revert_commands == [
        {
            "id": "revert-plan-project",
            "op": "project.update",
            "patch": {"background": "#05070d"},
        }
    ]


def test_unchanged_design_emits_no_commands() -> None:
    design_obj = design()
    design_obj.spectrum.colors = ["#8B5CF6"]
    plan = plan_for(design_obj=design_obj, composition_obj=composition())
    for stage in plan.stages:
        assert stage.commands == [], stage.id
    assert plan.affected_component_ids == []


def test_node_selection_scope_drops_unrelated_changes() -> None:
    composition_obj = composition()
    composition_obj["selection"] = {"nodeId": "node-spectrum", "layerId": None}
    design_obj = design(background="#03040a")
    plan = plan_for(
        design_obj=design_obj,
        composition_obj=composition_obj,
        options={"scope": "selection"},
    )
    assert commands(plan, "project") == []
    spectrum = commands(plan, "spectrum")
    assert len(spectrum) == 1
    assert spectrum[0]["nodeId"] == "node-spectrum"
    assert plan.affected_component_ids == ["node-spectrum"]
    assert plan.revert_commands[0]["nodeId"] == "node-spectrum"
    assert all(
        command.get("nodeId") in (None, "node-spectrum")
        for stage in plan.stages
        for command in stage.commands
    )


def test_layer_selection_scope_keeps_nodes_in_that_layer() -> None:
    composition_obj = composition()
    composition_obj["selection"] = {"nodeId": None, "layerId": "layer-spectrum"}
    plan = plan_for(
        design_obj=design(background="#03040a"),
        composition_obj=composition_obj,
        options={"scope": "selection"},
    )
    assert commands(plan, "project") == []
    spectrum = commands(plan, "spectrum")
    assert spectrum and spectrum[0]["nodeId"] == "node-spectrum"
    assert plan.affected_component_ids == ["node-spectrum"]


def test_explicit_node_scope_is_supported() -> None:
    plan = plan_for(
        design_obj=design(),
        composition_obj=composition(),
        options={"scope": "node:node-spectrum"},
    )
    spectrum = commands(plan, "spectrum")
    assert spectrum and spectrum[0]["props"] == {"channel.circleColor": "#F72585"}


def test_scope_without_a_selection_emits_nothing() -> None:
    plan = plan_for(
        design_obj=design(),
        composition_obj=composition(),
        options={"scope": "selection"},
    )
    for stage in plan.stages:
        assert stage.commands == [], stage.id
    assert plan.assets == []
    assert plan.affected_component_ids == []
    codes = {issue.code for issue in plan.validation.issues}
    assert "SCOPE_SELECTION_MISSING" in codes


def test_new_node_in_an_existing_layer_is_in_scope() -> None:
    """Regression: reusing an existing layer name while adding a node to it
    must mark the parent layer as affected, otherwise scoped validation
    rejects the plan with 'changes a component outside its scope' forever."""
    composition_obj = composition()
    composition_obj["layers"][0]["nodeIds"] = []
    composition_obj["nodes"] = []

    plan = plan_for(
        design_obj=design(),
        composition_obj=composition_obj,
    )

    spectrum = commands(plan, "spectrum")
    assert [command["op"] for command in spectrum] == ["node.create"]
    assert spectrum[0]["layerId"] == "layer-spectrum"
    assert set(plan.affected_component_ids) == {"layer-spectrum", "spectrum-node"}

