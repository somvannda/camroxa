"""Plan validator tests."""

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
from platform_api.ai.studio.models import AiStudioAssetTask, AiStudioMode
from platform_api.ai.studio.planner import (
    ANALYSER_STAGE,
    AUTOMATION_STAGE,
    EFFECTS_STAGE,
    SPECTRUM_STAGE,
    build_plan,
)
from platform_api.ai.studio.validator import validate_plan_report

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
    "nodeTypes": [
        {
            "id": "media",
            "animatablePaths": [
                "behaviour.opacity",
                "behaviour.scale",
                "behaviour.feather",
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
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [{"type": "bloom", "name": "Bloom"}],
}


def design() -> CompositionDesign:
    return CompositionDesign(
        canvas=DesignCanvas(width=1920, height=1080, aspect="16:9", fps=30),
        background="#05070d",
        layers=[
            DesignLayer(
                id="background",
                name="Background",
                role="background",
                node_kind="media",
                order=0,
                rect=NormalizedRect(x=0, y=0, width=1, height=1),
            ),
            DesignLayer(
                id="spectrum",
                name="Bass ring",
                role="spectrum",
                node_kind="effects",
                order=1,
                rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            ),
        ],
        spectrum=SpectrumDesign(
            type="Circle",
            rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4),
            colors=["#8B5CF6"],
        ),
        effects=["Bloom"],
        audio_reactive=True,
    )


def build():
    return build_plan(
        session_id=uuid4(),
        intent=AiStudioMode.GENERATE,
        brief=CreativeBrief(style="Neon", subject="Ring"),
        design=design(),
        capabilities=CAPABILITIES,
    )


def stage(plan, stage_id):
    return next(entry for entry in plan.stages if entry.id == stage_id)


def issue_codes(report) -> set[str]:
    return {issue.code for issue in report.issues}


def test_clean_plan_reports_checked_areas() -> None:
    plan = build()
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is True
    assert report.checked
    assert "stages" in report.checked
    assert "native-kinds" in report.checked
    assert "PLAN_ASSETS_PENDING" not in issue_codes(report)


def test_assets_without_import_commands_are_a_warning() -> None:
    plan = build()
    plan.assets.append(
        AiStudioAssetTask(
            id="asset-city",
            name="Neon city",
            category="background",
            prompt="Neon city",
        )
    )
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is True
    assert "PLAN_ASSETS_PENDING" in issue_codes(report)


def test_unknown_command_and_duplicate_id_are_errors() -> None:
    plan = build()
    spectral = stage(plan, SPECTRUM_STAGE)
    spectral.commands.append({"id": "bad", "op": "layer.teleport"})
    spectral.commands.append({"id": "dup", "op": "layer.create", "name": "A"})
    spectral.commands.append({"id": "dup", "op": "layer.create", "name": "B"})
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is False
    codes = issue_codes(report)
    assert "PLAN_UNKNOWN_COMMAND" in codes
    assert "PLAN_DUPLICATE_COMMAND" in codes


def test_unknown_node_kind_and_mapping_path_are_errors() -> None:
    plan = build()
    effects = stage(plan, EFFECTS_STAGE)
    effects.commands.append(
        {
            "id": "node-magic",
            "op": "node.create",
            "kind": "magic",
            "name": "Magic",
            "mapping": {"transform.x": 0},
        }
    )
    spectral = stage(plan, SPECTRUM_STAGE)
    spectrum_node = next(
        command for command in spectral.commands if command.get("op") == "node.create"
    )
    spectrum_node["mapping"]["behaviour.wobble"] = 1
    report = validate_plan_report(plan, CAPABILITIES)
    codes = issue_codes(report)
    assert "PLAN_NODE_KIND" in codes
    assert "PLAN_MAPPING_PATH" in codes


def test_unknown_asset_and_layer_refs_are_errors() -> None:
    plan = build()
    hero = stage(plan, "hero")
    hero.commands.append(
        {
            "id": "node-ghost",
            "op": "node.create",
            "kind": "media",
            "name": "Ghost",
            "layerId": "layer-missing",
            "assetId": "asset-missing",
        }
    )
    report = validate_plan_report(plan, CAPABILITIES)
    codes = issue_codes(report)
    assert "PLAN_LAYER_REF" in codes
    assert "PLAN_ASSET_REF" in codes


def test_analyzer_and_automation_references_are_checked() -> None:
    plan = build()
    analysers = stage(plan, ANALYSER_STAGE)
    analysers.commands[0]["settings"]["frequencyRange"] = [500, 100]
    analysers.commands[0]["bind"] = ["node-ghost"]
    automations = stage(plan, AUTOMATION_STAGE)
    automations.commands[0]["audioAnalyzer"] = "analyzer-ghost"
    automations.commands[0]["target"]["nodeId"] = "node-ghost"
    report = validate_plan_report(plan, CAPABILITIES)
    codes = issue_codes(report)
    assert "PLAN_ANALYZER_RANGE" in codes
    assert "PLAN_ANALYZER_BIND" in codes
    assert "PLAN_AUTOMATION_ANALYZER" in codes
    assert "PLAN_AUTOMATION_NODE" in codes


def test_stage_cycle_is_an_error() -> None:
    plan = build()
    plan.stages = [
        type(plan.stages[0])(id="a", title="A", depends_on=["b"]),
        type(plan.stages[0])(id="b", title="B", depends_on=["a"]),
    ]
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is False
    assert "PLAN_STAGE_CYCLE" in issue_codes(report)


def test_heavy_graph_is_a_warning_not_an_error() -> None:
    plan = build()
    effects = stage(plan, EFFECTS_STAGE)
    for index in range(8):
        effects.commands.append(
            {
                "id": f"effect-bloom-{index}",
                "op": "effect.create",
                "type": "bloom",
                "targets": ["global"],
            }
        )
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is True
    assert "PLAN_HEAVY_EFFECTS" in issue_codes(report)


def _automation_commands(plan):
    return [
        command
        for stage in plan.stages
        for command in stage.commands
        if command.get("op") == "automation.create"
    ]


def test_valid_plan_checks_audio_and_automation_areas() -> None:
    report = validate_plan_report(build(), CAPABILITIES)
    assert report.ok is True
    assert "automations" in report.checked
    assert "audio" in report.checked
    assert "AUDIO_SPECTRUM_UNBOUND" not in {issue.code for issue in report.issues}


def test_automation_target_path_is_checked() -> None:
    plan = build()
    automation = _automation_commands(plan)[0]
    automation["target"]["propertyId"] = "behaviour.missing"
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is False
    assert "PLAN_AUTOMATION_PATH" in {issue.code for issue in report.issues}


def test_keyframes_are_validated() -> None:
    plan = build()
    fade = next(
        command
        for command in _automation_commands(plan)
        if command.get("type") == "property"
    )
    fade["keyframes"] = []
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_AUTOMATION_KEYFRAMES" in {issue.code for issue in report.issues}

    fade["keyframes"] = [
        {"t": 0, "value": 0, "easing": "not-an-easing"},
    ]
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_AUTOMATION_KEYFRAMES" in {issue.code for issue in report.issues}


def test_math_formula_is_validated() -> None:
    plan = build()
    automation = _automation_commands(plan)[0]
    automation["type"] = "math"
    automation["formula"] = "t; window.alert(1)"
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_AUTOMATION_FORMULA" in {issue.code for issue in report.issues}

    automation["formula"] = ""
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_AUTOMATION_FORMULA" in {issue.code for issue in report.issues}


def test_audio_impact_settings_are_validated() -> None:
    plan = build()
    automation = next(
        command
        for command in _automation_commands(plan)
        if command.get("type") == "audioImpact"
    )
    automation["impact"]["min"] = 200
    automation["impact"]["max"] = 100
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_AUTOMATION_IMPACT" in {issue.code for issue in report.issues}


def test_unbound_spectrum_is_disclosed() -> None:
    plan = build()
    for stage in plan.stages:
        for command in stage.commands:
            if command.get("op") == "analyzer.create":
                command.pop("bind", None)
    report = validate_plan_report(plan, CAPABILITIES)
    assert report.ok is True
    assert "AUDIO_SPECTRUM_UNBOUND" in {issue.code for issue in report.issues}


def test_performance_summary_is_reported() -> None:
    report = validate_plan_report(build(), CAPABILITIES)
    performance = report.performance
    assert performance["nodes"] == 2
    assert performance["layers"] == 2
    assert performance["budget"]["heavyNodes"] >= 1
    assert performance["width"] == 1920
    assert performance["height"] == 1080


def test_measured_frame_time_over_budget_warns() -> None:
    report = validate_plan_report(
        build(),
        CAPABILITIES,
        measured={"averageMs": 45.2},
    )
    assert report.ok is True
    assert "PLAN_SLOW_FRAME_TIME" in {issue.code for issue in report.issues}
    assert report.performance["measuredFrameMs"] == 45.2


def test_performance_budgets_are_configurable() -> None:
    from dataclasses import replace

    from platform_api.ai.studio.limits import StudioLimits

    plan = build()
    report = validate_plan_report(
        plan,
        CAPABILITIES,
        limits=replace(StudioLimits(), max_total_nodes=1),
    )
    assert "PLAN_TOO_MANY_NODES" in {issue.code for issue in report.issues}

    project_stage = next(stage for stage in plan.stages if stage.id == "project")
    project_stage.commands[0]["patch"]["width"] = 7680
    project_stage.commands[0]["patch"]["height"] = 4320
    report = validate_plan_report(plan, CAPABILITIES)
    assert "PLAN_RESOLUTION_HEAVY" in {issue.code for issue in report.issues}
    assert report.performance["pixels"] == 7680 * 4320
