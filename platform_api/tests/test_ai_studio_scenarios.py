"""Scenario E2E: prompt -> plan -> native stage commands.

Scenario 1 is the basic visualizer, scenario 2 the complex EDM composition.
Both run through the real orchestrator with a fake text provider. The streamed
stage commands are stored as golden fixtures so the desktop editor test can
apply the exact same commands to the live command API.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.studio.models import AiStudioTaskRow
from platform_api.ai.studio.orchestrator import run_generation_task

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "ai_studio"
WRITE_FIXTURES = os.environ.get("AI_STUDIO_WRITE_FIXTURES") == "1"

CAPABILITIES = {
    "registryVersion": "editor:1:scenarios",
    "editorVersion": "2.0.3",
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
                "transform.width",
                "transform.height",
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
            "id": "particles",
            "animatablePaths": ["behaviour.opacity"],
            "parameters": [],
        },
        {
            "id": "skia-text",
            "animatablePaths": [
                "transform.z",
                "transform.x",
                "transform.y",
                "transform.scaleX",
                "transform.scaleY",
            ],
            "parameters": [],
        },
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [
        {"type": "glow-bloom", "name": "Glow"},
        {"type": "bloom", "name": "Bloom"},
        {"type": "glitch", "name": "Glitch"},
        {"type": "vignette", "name": "Vignette"},
    ],
}

BASIC_BRIEF = {
    "style": "Clean neon",
    "subject": "Artist name over a circular bass ring",
    "background": "Deep navy",
    "composition": "Title above a centered circle spectrum",
    "spectrum": "Circle",
    "spectrumColors": ["#8B5CF6", "#06B6D4"],
    "effects": [],
    "audioReactive": True,
    "resolution": "1920x1080",
    "aspectRatio": "16:9",
    "mood": "calm",
    "assetRequests": [],
    "notes": [],
}

BASIC_DESIGN = {
    "canvas": {"width": 1920, "height": 1080, "aspect": "16:9", "fps": 30},
    "background": "#05070d",
    "layers": [
        {
            "id": "backdrop",
            "name": "Backdrop",
            "role": "background",
            "nodeKind": "media",
            "order": 0,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
        },
        {
            "id": "title",
            "name": "Artist name",
            "role": "text",
            "nodeKind": "skia-text",
            "order": 1,
            "rect": {"x": 0.2, "y": 0.72, "width": 0.6, "height": 0.14},
        },
        {
            "id": "spectrum",
            "name": "Bass ring",
            "role": "spectrum",
            "nodeKind": "effects",
            "order": 2,
            "rect": {"x": 0.25, "y": 0.2, "width": 0.5, "height": 0.5},
        },
    ],
    "palette": ["#8B5CF6", "#06B6D4"],
    "spectrum": {
        "type": "Circle",
        "rect": {"x": 0.25, "y": 0.2, "width": 0.5, "height": 0.5},
        "bands": 64,
        "colors": ["#8B5CF6", "#06B6D4"],
        "mirror": False,
        "draw": "Line",
    },
    "effects": [],
    "audioReactive": True,
    "notes": [],
}

EDM_BRIEF = {
    "style": "Cyberpunk EDM",
    "subject": "Glitching hero art over a wide mirrored spectrum",
    "background": "Neon rain city",
    "composition": "Hero above a wide bars spectrum with sparks",
    "spectrum": "Bars",
    "spectrumColors": ["#F72585", "#8B5CF6", "#06B6D4"],
    "effects": ["Bloom", "Glitch"],
    "audioReactive": True,
    "resolution": "1920x1080",
    "aspectRatio": "16:9",
    "mood": "high energy",
    "assetRequests": [],
    "notes": ["Keep the hero readable"],
}

EDM_DESIGN = {
    "canvas": {"width": 1920, "height": 1080, "aspect": "16:9", "fps": 60},
    "background": "#03040a",
    "layers": [
        {
            "id": "backdrop",
            "name": "City",
            "role": "background",
            "nodeKind": "media",
            "order": 0,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
        },
        {
            "id": "hero",
            "name": "Hero",
            "role": "hero",
            "nodeKind": "media",
            "order": 1,
            "rect": {"x": 0.18, "y": 0.08, "width": 0.64, "height": 0.62},
        },
        {
            "id": "sparks",
            "name": "Sparks",
            "role": "particles",
            "nodeKind": "particles",
            "order": 2,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
        },
        {
            "id": "title",
            "name": "Track title",
            "role": "text",
            "nodeKind": "skia-text",
            "order": 3,
            "rect": {"x": 0.1, "y": 0.68, "width": 0.8, "height": 0.1},
        },
        {
            "id": "spectrum",
            "name": "Main bars",
            "role": "spectrum",
            "nodeKind": "effects",
            "order": 4,
            "rect": {"x": 0.08, "y": 0.8, "width": 0.84, "height": 0.16},
        },
    ],
    "palette": ["#F72585", "#8B5CF6", "#06B6D4"],
    "spectrum": {
        "type": "Bars",
        "rect": {"x": 0.08, "y": 0.8, "width": 0.84, "height": 0.16},
        "bands": 128,
        "colors": ["#F72585", "#8B5CF6"],
        "mirror": True,
        "draw": "Curve",
    },
    "effects": ["Bloom", "Glitch"],
    "audioReactive": True,
    "notes": ["Keep the hero readable"],
}


class SequenceGateway:
    def __init__(self, contents: list[dict[str, Any]]) -> None:
        self.contents = [json.dumps(content) for content in contents]
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        return {"choices": [{"message": {"content": self.contents[index]}}]}


class RecordingStream:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.progress_values: list[float] = []
        self.usage: list[tuple[Any, Any]] = []

    async def event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))

    async def progress(self, value: float) -> None:
        self.progress_values.append(value)

    async def record_usage(self, record: Any, totals: Any) -> None:
        self.usage.append((record, totals))
        await self.event(
            "usage.updated",
            {"call": record.to_payload() if hasattr(record, "to_payload") else record},
        )

    def stage_commands(self) -> dict[str, list[dict[str, Any]]]:
        return {
            payload["stageId"]: payload["commands"]
            for event_type, payload in self.events
            if event_type == "stage.commands"
        }

    def plan(self) -> dict[str, Any]:
        return next(
            payload
            for event_type, payload in self.events
            if event_type == "plan.created"
        )


def make_task(prompt: str, task_type: str = "generate") -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=uuid4(),
        task_type=task_type,
        status="queued",
        prompt=prompt,
        options={},
        progress=0.0,
        error=None,
        registry_version="editor:1:scenarios",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=None,
        completed_at=None,
    )


async def run_scenario(
    prompt: str,
    brief: dict[str, Any],
    design: dict[str, Any],
) -> tuple[RecordingStream, dict[str, Any]]:
    stream = RecordingStream()
    result = await run_generation_task(
        stream,
        task=make_task(prompt),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=SequenceGateway([brief, design]),
    )
    return stream, result


def fixture_path(name: str) -> Path:
    return FIXTURE_DIR / f"{name}.stages.json"


def check_fixture(name: str, stages: dict[str, list[dict[str, Any]]]) -> None:
    payload = {
        "registryVersion": CAPABILITIES["registryVersion"],
        "stages": [
            {"id": stage_id, "commands": commands}
            for stage_id, commands in stages.items()
        ],
    }
    path = fixture_path(name)
    if WRITE_FIXTURES:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert path.exists(), (
        f"Missing fixture {path}. Regenerate with "
        "AI_STUDIO_WRITE_FIXTURES=1 pytest platform_api/tests/test_ai_studio_scenarios.py"
    )
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == payload, (
        f"Fixture {path.name} is out of date. Regenerate with "
        "AI_STUDIO_WRITE_FIXTURES=1 pytest platform_api/tests/test_ai_studio_scenarios.py"
    )


@pytest.mark.asyncio
async def test_scenario_1_basic_visualizer() -> None:
    stream, result = await run_scenario(
        "Artist name with a circular bass ring on deep navy",
        BASIC_BRIEF,
        BASIC_DESIGN,
    )
    stages = stream.stage_commands()
    plan = stream.plan()

    assert plan["validation"]["ok"] is True
    assert result["canUndo"] is True
    assert result["appliedStages"] == len(plan["stages"])

    ops = [command["op"] for commands in stages.values() for command in commands]
    assert ops.count("layer.create") == 3
    assert ops.count("node.create") == 3
    assert ops.count("analyzer.create") == 4
    assert ops.count("automation.create") == 3
    assert ops.count("effect.create") == 0

    kinds = [
        command["kind"]
        for commands in stages.values()
        for command in commands
        if command["op"] == "node.create"
    ]
    assert sorted(kinds) == ["effects", "media", "skia-text"]

    spectrum_node = next(
        command
        for command in stages["spectrum"]
        if command["op"] == "node.create"
    )
    assert spectrum_node["props"]["behaviour.type"] == "Circle"
    assert spectrum_node["mapping"]["behaviour.bands"] == 64

    check_fixture("scenario-basic", stages)


@pytest.mark.asyncio
async def test_scenario_2_complex_edm() -> None:
    stream, result = await run_scenario(
        "Cyberpunk EDM visualizer with a wide mirrored spectrum and sparks",
        EDM_BRIEF,
        EDM_DESIGN,
    )
    stages = stream.stage_commands()
    plan = stream.plan()

    assert plan["validation"]["ok"] is True
    assert result["canUndo"] is True

    ops = [command["op"] for commands in stages.values() for command in commands]
    assert ops.count("layer.create") == 5
    assert ops.count("node.create") == 5
    assert ops.count("effect.create") == 2
    assert ops.count("analyzer.create") == 4
    assert ops.count("automation.create") == 3

    effect_types = [
        command["type"]
        for command in stages["effects"]
        if command["op"] == "effect.create"
    ]
    assert effect_types == ["bloom", "glitch"]

    spectrum_node = next(
        command
        for command in stages["spectrum"]
        if command["op"] == "node.create"
    )
    assert spectrum_node["props"]["behaviour.type"] == "Bars"
    assert spectrum_node["props"]["behaviour.mirror"] is True
    assert spectrum_node["mapping"]["behaviour.bands"] == 128
    assert spectrum_node["mapping"]["transform.width"] == 84

    particle_node = next(
        command
        for command in stages["hero"]
        if command["op"] == "node.create" and command["kind"] == "particles"
    )
    assert particle_node["mapping"] == {"behaviour.opacity": 100}

    check_fixture("scenario-edm", stages)
