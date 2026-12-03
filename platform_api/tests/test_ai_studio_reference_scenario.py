"""Scenario 5: reference screenshot -> labelled, editable approximation."""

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

PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)

CAPABILITIES = {
    "registryVersion": "editor:1:reference",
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
    "effects": [],
}

BRIEF = {
    "style": "Cinematic neon",
    "subject": "Artist title above a circular spectrum",
    "background": "Dark city skyline",
    "composition": "Title above a centred ring",
    "spectrum": "Circle",
    "spectrumColors": ["#F72585", "#06B6D4"],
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
            "id": "background",
            "name": "Reference background",
            "role": "background",
            "nodeKind": "media",
            "order": 0,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
        },
        {
            "id": "title",
            "name": "Artist title",
            "role": "text",
            "nodeKind": "skia-text",
            "order": 1,
            "rect": {"x": 0.2, "y": 0.1, "width": 0.6, "height": 0.12},
        },
        {
            "id": "spectrum",
            "name": "Reference ring",
            "role": "spectrum",
            "nodeKind": "effects",
            "order": 2,
            "rect": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5},
        },
    ],
    "palette": ["#F72585", "#06B6D4"],
    "spectrum": {
        "type": "Circle",
        "rect": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5},
        "bands": 64,
        "colors": ["#F72585", "#06B6D4"],
        "mirror": False,
        "draw": "Line",
    },
    "effects": [],
    "audioReactive": True,
    "notes": [],
}

ANALYSIS = {
    "summary": "Dark stage with a centred circular spectrum and a title above it",
    "background": "Near-black with a faint skyline",
    "layout": "Title above a centred ring",
    "layers": [
        {
            "name": "Background",
            "kind": "background",
            "description": "Dark city photograph",
            "position": "full frame",
            "colors": ["#05070d"],
            "text": None,
            "confidence": 0.9,
        },
        {
            "name": "Artist",
            "kind": "text",
            "description": "White title above the ring",
            "position": "upper third",
            "colors": ["#ffffff"],
            "text": "ARTIST",
            "confidence": 0.7,
        },
        {
            "name": "Spectrum",
            "kind": "spectrum",
            "description": "Circular pink and cyan bars",
            "position": "centred",
            "colors": ["#F72585", "#06B6D4"],
            "text": None,
            "confidence": 0.85,
        },
    ],
    "palette": ["#F72585", "#06B6D4"],
    "typography": "Bold sans",
    "spectrumType": "Circle",
    "effects": [],
    "limitations": ["Exact font is not identifiable"],
}


class SequenceGateway:
    def __init__(self, contents: list[dict[str, Any]]) -> None:
        self.contents = [json.dumps(content) for content in contents]
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        return {"choices": [{"message": {"content": self.contents[index]}}]}


class FakeVision:
    def __init__(self, content: dict[str, Any]) -> None:
        self.content = json.dumps(content)
        self.calls: list[dict[str, Any]] = []

    async def describe(self, **kwargs: Any):
        from platform_api.ai.providers.vision.gateway import VisionDescription

        self.calls.append(kwargs)
        return VisionDescription(
            content=self.content,
            provider="openai",
            model="gpt-4o-mini",
        )


class FakeChangeRow:
    def __init__(self) -> None:
        self.id = uuid4()


class FakeRepo:
    def __init__(self) -> None:
        self.changes: list[dict[str, Any]] = []

    async def create_asset(self, **kwargs: Any):
        raise AssertionError("scenario 5 has no generated assets")

    async def update_asset(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("scenario 5 has no generated assets")

    async def find_reusable_asset(self, user_id, dedupe_key: str):
        _ = user_id, dedupe_key
        return None

    async def record_change(self, **kwargs: Any) -> FakeChangeRow:
        self.changes.append(kwargs)
        return FakeChangeRow()


class FakeStream:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.repo = FakeRepo()
        self.user_id = uuid4()

    async def event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))

    async def progress(self, value: float) -> None:
        return None

    async def record_usage(self, record: Any, totals: Any) -> None:
        return None

    def find(self, event_type: str) -> list[dict[str, Any]]:
        return [payload for kind, payload in self.events if kind == event_type]


def make_task() -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=uuid4(),
        task_type="recreate",
        status="queued",
        prompt="Rebuild this screenshot",
        options={"style": "Cinematic"},
        progress=0.0,
        error=None,
        registry_version="editor:1:reference",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=None,
        completed_at=None,
    )


def check_fixture(stages: list[dict[str, Any]]) -> None:
    path = FIXTURE_DIR / "scenario-reference.stages.json"
    payload = {"registryVersion": CAPABILITIES["registryVersion"], "stages": stages}
    if WRITE_FIXTURES:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert path.exists(), (
        "Missing reference fixture. Regenerate with "
        "AI_STUDIO_WRITE_FIXTURES=1 pytest platform_api/tests/test_ai_studio_reference_scenario.py"
    )
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == payload, "Reference fixture is out of date; regenerate it."


@pytest.mark.asyncio
async def test_reference_reconstruction_is_labelled_and_editable() -> None:
    vision = FakeVision(ANALYSIS)
    gateway = SequenceGateway([BRIEF, DESIGN])
    stream = FakeStream()

    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        reference_image=PNG_DATA_URL,
        vision_gateway=vision,
    )

    plan = stream.find("plan.created")[0]
    recreation = plan["recreation"]
    assert recreation["approximate"] is True
    assert "approximation" in recreation["notes"][0].casefold()
    assert "Exact font is not identifiable" in recreation["notes"]
    assert recreation["template"]["id"] == "circular-bass"
    assert any("approximation" in note.casefold() for note in plan["assumptions"])

    kinds = [
        command["kind"]
        for payload in stream.find("stage.commands")
        for command in payload["commands"]
        if command["op"] == "node.create"
    ]
    assert sorted(kinds) == ["effects", "media", "skia-text"]
    assert result["reference"]["analyzed"] is True
    assert result["reference"]["limitations"]
    assert result["template"]["id"] == "circular-bass"
    assert result["canUndo"] is True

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
