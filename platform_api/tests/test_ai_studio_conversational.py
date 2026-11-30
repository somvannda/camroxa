"""Scenario 3: conversational edit without unrelated regeneration."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from platform_api.ai.studio.models import AiStudioTaskRow
from platform_api.ai.studio.orchestrator import run_generation_task

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "ai_studio"
WRITE_FIXTURES = os.environ.get("AI_STUDIO_WRITE_FIXTURES") == "1"

CAPABILITIES = {
    "registryVersion": "editor:1:conversation",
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
    ],
    "spectrums": {"types": ["Circle", "Bars"]},
    "effects": [],
}

BRIEF = {
    "style": "Cyberpunk EDM",
    "subject": "Black supercar",
    "background": "Neon city",
    "composition": "Centred hero with a circular spectrum",
    "spectrum": "Circle",
    "spectrumColors": ["#F72585"],
    "effects": [],
    "audioReactive": True,
    "resolution": "1920x1080",
    "aspectRatio": "16:9",
    "assetRequests": [],
    "notes": [],
}

DESIGN = {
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
            "id": "hero",
            "name": "Hero",
            "role": "hero",
            "nodeKind": "media",
            "order": 1,
            "rect": {"x": 0.2, "y": 0.1, "width": 0.6, "height": 0.7},
        },
        {
            "id": "spectrum",
            "name": "Bass ring",
            "role": "spectrum",
            "nodeKind": "effects",
            "order": 2,
            "rect": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.6},
        },
    ],
    "palette": ["#F72585"],
    "spectrum": {
        "type": "Circle",
        "rect": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.6},
        "bands": 64,
        "colors": ["#F72585"],
        "mirror": False,
        "draw": "Line",
    },
    "effects": [],
    "audioReactive": True,
    "notes": [],
}


def semantic_composition() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "project": {
            "id": "project-1",
            "name": "Singles",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 30,
            "bpm": 128,
            "background": "#05070d",
        },
        "layers": [
            {"id": "layer-backdrop", "name": "Backdrop", "nodeIds": ["node-backdrop"]},
            {"id": "layer-hero", "name": "Hero", "nodeIds": ["node-hero"]},
            {"id": "layer-spectrum", "name": "Bass ring", "nodeIds": ["node-spectrum"]},
        ],
        "nodes": [
            {
                "id": "node-backdrop",
                "kind": "media",
                "name": "Backdrop",
                "layerId": "layer-backdrop",
                "properties": {
                    "behaviour.opacity": 100.0,
                    "transform.x": 0.0,
                    "transform.y": 0.0,
                    "transform.z": 0.0,
                    "channel.fitToScreen": True,
                },
            },
            {
                "id": "node-hero",
                "kind": "media",
                "name": "Hero",
                "layerId": "layer-hero",
                "properties": {
                    "behaviour.opacity": 100.0,
                    "behaviour.scale": 70.0,
                    "transform.x": 0.0,
                    "transform.y": 50.0,
                    "transform.z": 0.0,
                    "channel.fitToScreen": False,
                },
            },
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
            },
        ],
        "effects": [],
        "analyzers": [],
        "automations": [],
        "assets": [],
        "selection": {
            "nodeId": "node-spectrum",
            "layerId": "layer-spectrum",
            "nodeName": "Bass ring",
            "layerName": "Bass ring",
        },
        "audio": {"loaded": False, "name": "", "duration": 0, "impactMax": 0},
        "registryVersion": "editor:1:conversation",
    }


class SequenceGateway:
    def __init__(self, contents: list[dict[str, Any]]) -> None:
        self.contents = [json.dumps(content) for content in contents]
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        return {"choices": [{"message": {"content": self.contents[index]}}]}


class FakeChangeRow:
    def __init__(self) -> None:
        self.id = uuid4()


class FakeRepo:
    def __init__(self) -> None:
        self.changes: list[dict[str, Any]] = []

    async def create_asset(self, **kwargs: Any):
        raise AssertionError("conversational edits must not generate assets")

    async def update_asset(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("conversational edits must not update assets")

    async def find_reusable_asset(self, user_id: UUID, dedupe_key: str):
        _ = user_id, dedupe_key
        return None

    async def record_change(self, **kwargs: Any) -> FakeChangeRow:
        self.changes.append(kwargs)
        return FakeChangeRow()


class FakeStream:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.progress_values: list[float] = []
        self.usage: list[tuple[Any, Any]] = []
        self.repo = FakeRepo()
        self.user_id = uuid4()

    async def event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))

    async def progress(self, value: float) -> None:
        self.progress_values.append(value)

    async def record_usage(self, record: Any, totals: Any) -> None:
        self.usage.append((record, totals))

    def find(self, event_type: str) -> list[dict[str, Any]]:
        return [payload for kind, payload in self.events if kind == event_type]

    def commands(self) -> list[dict[str, Any]]:
        return [
            command
            for payload in self.find("stage.commands")
            for command in payload["commands"]
        ]


def make_task() -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=uuid4(),
        task_type="modify",
        status="queued",
        prompt="Make the spectrum pink and larger",
        options={"scope": "selection"},
        progress=0.0,
        error=None,
        registry_version="editor:1:conversation",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=None,
        completed_at=None,
    )


def check_fixture(stages: list[dict[str, Any]]) -> None:
    path = FIXTURE_DIR / "scenario-conversational.stages.json"
    payload = {
        "registryVersion": CAPABILITIES["registryVersion"],
        "stages": stages,
    }
    if WRITE_FIXTURES:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert path.exists(), (
        "Missing conversational fixture. Regenerate with "
        "AI_STUDIO_WRITE_FIXTURES=1 pytest platform_api/tests/test_ai_studio_conversational.py"
    )
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == payload, "Conversational fixture is out of date; regenerate it."


@pytest.mark.asyncio
async def test_conversation_updates_only_the_selected_component() -> None:
    stream = FakeStream()
    gateway = SequenceGateway([BRIEF, DESIGN])

    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=semantic_composition(),
        capabilities=CAPABILITIES,
        gateway=gateway,
        audio={"loaded": False, "name": "", "duration": 0, "impactMax": 0},
    )

    commands = stream.commands()
    assert [command["op"] for command in commands] == ["node.setProps"]
    update = commands[0]
    assert update["nodeId"] == "node-spectrum"
    assert update["props"] == {"channel.circleColor": "#F72585"}
    assert update["mapping"] == {
        "behaviour.scale": 60.0,
        "channel.circleSize": 60.0,
    }
    assert not any(command.get("op") in {"layer.create", "node.create"} for command in commands)
    assert not any(
        command.get("nodeId") in {"node-backdrop", "node-hero"} for command in commands
    )

    plan = stream.find("plan.created")[0]
    assert plan["affectedComponentIds"] == ["node-spectrum"]
    assert plan["revertSupported"] is True
    assert "Modify:" in plan["summary"]
    assert result["canUndo"] is True
    assert result["changeId"]

    change = stream.repo.changes[0]
    assert change["operation"] == "modify"
    assert change["composition_id"] == "project-1"
    assert change["affected_component_ids"] == ["node-spectrum"]
    assert change["previous_state"]["commands"][0]["props"] == {
        "channel.circleColor": "#8B5CF6"
    }
    assert change["new_state"]["commandCount"] == 1

    stage_commands = {
        payload["stageId"]: payload["commands"]
        for payload in stream.find("stage.commands")
    }
    check_fixture(
        [
            {"id": stage["id"], "commands": stage_commands.get(stage["id"], [])}
            for stage in plan["stages"]
        ]
    )
