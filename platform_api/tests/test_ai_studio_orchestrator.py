"""Orchestrator tests: real agents stream native stages."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.studio.models import AiStudioTaskRow
from platform_api.ai.studio.orchestrator import run_generation_task
from platform_api.exceptions import ValidationError

CAPABILITIES = {
    "registryVersion": "editor:1:abcd",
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
    "composition": "Centered hero with a circular spectrum",
    "spectrum": "Circle",
    "spectrumColors": ["#8B5CF6"],
    "effects": [],
    "audioReactive": True,
    "resolution": "1920x1080",
    "aspectRatio": "16:9",
    "assetRequests": [
        {
            "name": "Neon city",
            "category": "background",
            "prompt": "A neon city at night",
            "transparent": False,
        }
    ],
    "notes": [],
}


def design_payload(spectrum_type: str = "Circle") -> dict[str, Any]:
    return {
        "canvas": {"width": 1920, "height": 1080, "aspect": "16:9", "fps": 30},
        "background": "#05070d",
        "layers": [
            {
                "id": "background",
                "name": "Neon city",
                "role": "background",
                "nodeKind": "media",
                "order": 0,
                "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
                "asset": "Neon city",
            },
            {
                "id": "hero",
                "name": "Hero car",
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
                "rect": {"x": 0.3, "y": 0.3, "width": 0.4, "height": 0.4},
            },
        ],
        "palette": ["#8B5CF6"],
        "spectrum": {
            "type": spectrum_type,
            "rect": {"x": 0.3, "y": 0.3, "width": 0.4, "height": 0.4},
            "bands": 64,
            "colors": ["#8B5CF6"],
            "mirror": False,
            "draw": "Line",
        },
        "effects": [],
        "audioReactive": True,
        "notes": [],
    }


class SequenceGateway:
    def __init__(self, contents: list[Any]) -> None:
        self.contents = contents
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        content = self.contents[index]
        if callable(content):
            content = content()
        return {"choices": [{"message": {"content": content}}]}


PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)


class FakeImageGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def dispatch_routing(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"images": [{"url": PNG_DATA_URL}]}


class FakeAssetRow:
    def __init__(self) -> None:
        self.id = uuid4()


class FakeAssetRepo:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.updated: list[tuple[str, dict[str, Any]]] = []
        self.reusable: Any = None
        self.changes: list[dict[str, Any]] = []

    async def create_asset(self, **kwargs: Any) -> FakeAssetRow:
        row = FakeAssetRow()
        self.created.append({**kwargs, "id": row.id})
        return row

    async def update_asset(self, asset_id, user_id, **kwargs: Any):
        _ = user_id
        self.updated.append((str(asset_id), kwargs))
        return None

    async def find_reusable_asset(self, user_id, dedupe_key: str):
        _ = user_id, dedupe_key
        return self.reusable

    async def record_change(self, **kwargs: Any):
        self.changes.append(kwargs)
        row = FakeAssetRow()
        return row


class FakeBilling:
    def __init__(self) -> None:
        self.charges: list[dict[str, Any]] = []

    async def charge(self, **kwargs: Any) -> Any:
        self.charges.append(kwargs)
        return object()

    async def refund(self, charge: Any, *, reason: str) -> None:
        _ = charge, reason

    async def refund_all(self, *, reason: str) -> None:
        _ = reason

    @property
    def total_credits(self) -> int:
        return len(self.charges) * 10

    @property
    def call_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for charge in self.charges:
            operation = str(charge.get("operation") or "")
            counts[operation] = counts.get(operation, 0) + 1
        return counts


class FakeStream:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.progress_values: list[float] = []
        self.usage: list[tuple[Any, Any]] = []
        self.repo: Any = None
        self.user_id = uuid4()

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

    def types(self) -> list[str]:
        return [event_type for event_type, _ in self.events]

    def find(self, event_type: str) -> list[dict[str, Any]]:
        return [payload for kind, payload in self.events if kind == event_type]


def make_task() -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=uuid4(),
        task_type="generate",
        status="queued",
        prompt="A cyberpunk supercar with a circular bass spectrum",
        options={"aspect": "16:9"},
        progress=0.0,
        error=None,
        registry_version="editor:1:abcd",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=None,
        completed_at=None,
    )


@pytest.mark.asyncio
async def test_streams_plan_then_each_stage_commands(tmp_path) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()
    billing = FakeBilling()
    result = await run_generation_task(
        stream,
        task=make_task(),
        composition={"project": {"id": "project-1", "width": 1920}},
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
        billing=billing,
    )
    assert result["credits"]["total"] == 30
    assert result["credits"]["calls"] == {"ai_studio_text": 2, "visualizer_asset": 1}

    types = [kind for kind in stream.types() if kind != "usage.updated"]
    assert types[:2] == ["stage.started", "stage.completed"]
    assert stream.find("stage.started")[0]["stageId"] == "understand"
    assert stream.find("stage.started")[1]["stageId"] == "design"
    assert types.count("plan.created") == 1
    assert types.index("plan.created") == 4
    assert stream.types().count("usage.updated") >= 3
    assert result["usage"]["calls"] == 3
    assert result["usage"]["inputTokens"] > 0

    plan_payload = stream.find("plan.created")[0]
    stage_ids = [stage["id"] for stage in plan_payload["stages"]]
    assert stage_ids[0] == "project"
    assert stage_ids.index("assets") < stage_ids.index("background")
    assert stage_ids.index("background") < stage_ids.index("validate")
    assert stage_ids[-1] == "validate"
    assert plan_payload["fake"] is False
    assert plan_payload["assets"][0]["name"] == "Neon city"

    created_index = next(
        index
        for index, (kind, _) in enumerate(stream.events)
        if kind == "plan.created"
    )
    stage_events = [
        event
        for event in stream.events[created_index + 1 :]
        if event[0] != "usage.updated" and not event[0].startswith("asset.")
    ]
    streamed: list[str] = []
    index = 0
    while index < len(stage_events):
        kind, payload = stage_events[index]
        assert kind == "stage.started"
        stage_id = payload["stageId"]
        streamed.append(stage_id)
        index += 1
        if stage_events[index][0] == "stage.commands":
            commands = stage_events[index][1]["commands"]
            assert stage_events[index][1]["stageId"] == stage_id
            if stage_id == "project":
                assert commands[0]["op"] == "project.update"
                assert commands[0]["patch"]["background"] == "#05070d"
            if stage_id == "spectrum":
                node = next(
                    command for command in commands if command["op"] == "node.create"
                )
                assert node["props"]["behaviour.type"] == "Circle"
            index += 1
        assert stage_events[index][0] == "stage.completed"
        index += 1

    assert streamed == stage_ids
    assert stream.progress_values[-1] == 1.0
    assert result["canUndo"] is True
    assert result["appliedStages"] == len(stage_ids)


@pytest.mark.asyncio
async def test_invalid_design_is_repaired_before_streaming(tmp_path) -> None:
    gateway = SequenceGateway(
        [
            json.dumps(BRIEF),
            json.dumps(design_payload("Radial")),
            json.dumps(design_payload("Circle")),
        ]
    )
    stream = FakeStream()
    stream.repo = FakeAssetRepo()
    await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
    )
    assert len(gateway.calls) == 3
    assert stream.types().count("plan.created") == 1
    repair = json.loads(gateway.calls[2]["messages"][1]["content"])
    assert repair["compositionContext"]["repair"]["issues"]
    spectrum_commands = [
        payload
        for payload in stream.find("stage.commands")
        if payload["stageId"] == "spectrum"
    ]
    node = next(
        command
        for command in spectrum_commands[0]["commands"]
        if command["op"] == "node.create"
    )
    assert node["props"]["behaviour.type"] == "Circle"


@pytest.mark.asyncio
async def test_exhausted_repairs_fail_without_streaming_stages() -> None:
    gateway = SequenceGateway(
        [json.dumps(BRIEF), json.dumps(design_payload("Radial"))]
    )
    stream = FakeStream()
    with pytest.raises(ValidationError):
        await run_generation_task(
            stream,
            task=make_task(),
            composition=None,
            capabilities=CAPABILITIES,
            gateway=gateway,
        )
    assert stream.find("plan.created") == []
    assert not any(kind == "stage.commands" for kind in stream.types())


class FailingImageGateway:
    async def dispatch_routing(self, **kwargs):
        _ = kwargs
        from platform_api.exceptions import ExternalServiceError

        raise ExternalServiceError("provider down", is_retryable=True)


@pytest.mark.asyncio
async def test_generates_assets_and_streams_ready_events(tmp_path) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    repo = FakeAssetRepo()
    stream.repo = repo
    task = make_task()
    image_gateway = FakeImageGateway()

    result = await run_generation_task(
        stream,
        task=task,
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=image_gateway,
        asset_storage_root=str(tmp_path),
    )

    ready = stream.find("asset.ready")[0]
    row_id = repo.created[0]["id"]
    assert ready["planAssetId"] == "asset-neon-city"
    assert ready["assetId"] == str(row_id)
    assert ready["extension"] == ".png"
    assert ready["url"] == f"/ai/studio/assets/{row_id}/content"
    assert ready["sessionId"] == str(task.session_id)

    stored = tmp_path / str(task.session_id) / f"{row_id}.png"
    assert stored.exists()
    assert stored.stat().st_size > 0

    created = repo.created[0]
    assert created["status"] == "generating"
    assert created["metadata"]["planAssetId"] == "asset-neon-city"
    assert "Cyberpunk EDM" in created["prompt"]

    updated = repo.updated[0][1]
    assert updated["status"] == "ready"
    assert updated["storage_reference"].endswith(f"{row_id}.png")
    assert updated["cost"] is None or updated["cost"] >= 0

    kinds = [
        payload["stageId"]
        for event_type, payload in stream.events
        if event_type == "stage.commands"
    ]
    assert "background" in kinds
    assert "spectrum" in kinds

    assert image_gateway.calls
    image_usage = [record for record, _ in stream.usage if record.kind == "image"]
    assert image_usage and image_usage[0].cost > 0
    assert result["usage"]["cost"] > 0
    assert repo.created[0]["dedupe_key"]


class ReusableAsset:
    def __init__(self) -> None:
        self.id = uuid4()
        self.storage_reference = "previous-session/original.png"


@pytest.mark.asyncio
async def test_reuses_an_identical_asset_without_calling_the_provider(
    tmp_path,
) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    repo = FakeAssetRepo()
    repo.reusable = ReusableAsset()
    stream.repo = repo
    image_gateway = FakeImageGateway()

    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=image_gateway,
        asset_storage_root=str(tmp_path),
    )

    assert image_gateway.calls == []
    assert stream.find("asset.reused")
    ready = stream.find("asset.ready")[0]
    assert ready["reused"] is True
    assert ready["cost"] == 0.0
    assert ready["extension"] == ".png"

    created = repo.created[0]
    assert created["status"] == "reused"
    assert created["storage_reference"] == repo.reusable.storage_reference
    assert created["metadata"]["reusedFrom"] == str(repo.reusable.id)
    assert repo.updated == []
    assert not (tmp_path / str(repo.created[0]["id"])).exists()
    assert result["usage"]["calls"] == 2


@pytest.mark.asyncio
async def test_asset_failure_fails_before_layer_commands(tmp_path) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    repo = FakeAssetRepo()
    stream.repo = repo

    with pytest.raises(Exception):
        await run_generation_task(
            stream,
            task=make_task(),
            composition=None,
            capabilities=CAPABILITIES,
            gateway=gateway,
            image_gateway=FailingImageGateway(),
            asset_storage_root=str(tmp_path),
        )

    assert stream.find("asset.failed")
    assert repo.updated[-1][1]["status"] == "failed"
    stages = [
        payload["stageId"]
        for event_type, payload in stream.events
        if event_type == "stage.commands"
    ]
    assert "background" not in stages
    assert "spectrum" not in stages


@pytest.mark.asyncio
async def test_unsupported_transparency_is_disclosed(tmp_path) -> None:
    brief = {
        **BRIEF,
        "assetRequests": [
            {
                "name": "Hero",
                "category": "object",
                "prompt": "The hero car",
                "transparent": True,
            }
        ],
    }
    gateway = SequenceGateway([json.dumps(brief), json.dumps(design_payload())])
    stream = FakeStream()
    repo = FakeAssetRepo()
    stream.repo = repo
    image_gateway = FakeImageGateway()

    await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=image_gateway,
        asset_storage_root=str(tmp_path),
    )

    hero = next(
        ready for ready in stream.find("asset.ready") if ready["name"] == "Hero"
    )
    assert hero["transparent"] is False
    assert hero["transparency"] == "unsupported"

    created = next(row for row in repo.created if row["name"] == "Hero")
    assert created["metadata"]["transparentRequested"] is True
    assert created["metadata"]["transparent"] is False
    assert created["metadata"]["transparency"] == "unsupported"
    assert created["metadata"]["promptAdjusted"] is True
    assert "transparent background" not in created["prompt"].casefold()

    hero_call = next(
        call for call in image_gateway.calls if "hero" in call["prompt"].casefold()
    )
    assert hero_call.get("extra_params") in (None, {})


@pytest.mark.asyncio
async def test_audio_status_gates_audio_stages(tmp_path) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()
    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
        audio={"loaded": False, "name": "", "duration": 0, "impactMax": 0},
    )

    assert result["audio"] == {
        "loaded": False,
        "name": "",
        "duration": 0.0,
        "impactMax": 0.0,
    }
    plan = stream.find("plan.created")[0]
    codes = {issue["code"] for issue in plan["validation"]["issues"]}
    assert "AUDIO_NOT_LOADED" in codes

    commands = [
        command
        for event_type, payload in stream.events
        if event_type == "stage.commands"
        for command in payload["commands"]
    ]
    ops = [command["op"] for command in commands]
    assert "analyzer.create" not in ops
    assert not any(
        command.get("op") == "automation.create"
        and command.get("type") == "audioImpact"
        for command in commands
    )
    assert "automation.create" in ops  # the motion fade still applies
    assert "node.create" in ops


@pytest.mark.asyncio
async def test_loaded_audio_builds_audio_reactive_motion(tmp_path) -> None:
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()
    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
        audio={
            "loaded": True,
            "name": "track.wav",
            "duration": 180.0,
            "impactMax": 1250.0,
        },
    )

    assert result["audio"]["loaded"] is True
    plan = stream.find("plan.created")[0]
    codes = {issue["code"] for issue in plan["validation"]["issues"]}
    assert "AUDIO_NOT_LOADED" not in codes
    assert not result["errors"]

    commands = [
        command
        for event_type, payload in stream.events
        if event_type == "stage.commands"
        for command in payload["commands"]
    ]
    analysers = [c for c in commands if c["op"] == "analyzer.create"]
    automations = [c for c in commands if c["op"] == "automation.create"]
    assert len(analysers) == 4
    assert {a["name"] for a in analysers} == {
        "AI Bass",
        "AI Mid",
        "AI Treble",
        "AI Overall",
    }
    bass = next(a for a in analysers if a["name"] == "AI Bass")
    assert bass["bind"] == ["spectrum-node"]

    audio_automations = [a for a in automations if a["type"] == "audioImpact"]
    assert {a["audioAnalyzer"] for a in audio_automations} == {
        "analyzer-bass",
        "analyzer-treble",
    }
    motion = [a for a in automations if a["type"] != "audioImpact"]
    assert motion and motion[0]["type"] == "property"


@pytest.mark.asyncio
async def test_semantic_composition_is_sent_to_the_design_agent(tmp_path) -> None:
    semantic = {
        "schemaVersion": 1,
        "project": {
            "id": "project-1",
            "name": "Singles",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 180,
            "bpm": 128,
            "background": "#05070d",
        },
        "layers": [
            {"id": "layer-1", "name": "Hero layer", "nodeIds": ["node-1"]}
        ],
        "nodes": [
            {
                "id": "node-1",
                "kind": "media",
                "name": "Hero car",
                "layerId": "layer-1",
                "start": 0,
                "duration": 180,
            }
        ],
        "effects": [{"type": "invert", "name": "Invert", "enabled": True}],
        "automations": [
            {
                "type": "property",
                "name": "Slide",
                "target": {"nodeId": "node-1", "propertyId": "transform.x"},
            }
        ],
        "assets": [
            {"id": "asset-1", "name": "Hero car", "kind": "image", "urlKind": "stable-ai-asset"}
        ],
        "selection": {
            "nodeId": "node-1",
            "layerId": "layer-1",
            "nodeName": "Hero car",
            "layerName": "Hero layer",
        },
        "audio": {
            "loaded": True,
            "name": "track.wav",
            "duration": 180,
            "impactMax": 900,
        },
        "registryVersion": "editor:1:test",
    }
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()

    await run_generation_task(
        stream,
        task=make_task(),
        composition=semantic,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
    )

    payload = json.loads(gateway.calls[0]["messages"][1]["content"])
    context = payload["compositionContext"]
    assert context["compositionId"] == "project-1"
    assert context["layers"][0]["name"] == "Hero layer"
    assert context["nodes"][0]["kind"] == "media"
    assert context["selection"]["layerId"] == "layer-1"
    assert context["selection"]["layerName"] == "Hero layer"
    assert context["audio"]["loaded"] is True
    assert context["registryVersion"] == "editor:1:test"
    assert context["assets"][0]["name"] == "Hero car"
    assert "data:" not in json.dumps(context)
    assert "/ai-assets/" not in json.dumps(context)

    assert len(stream.repo.changes) == 1
    change = stream.repo.changes[0]
    assert change["composition_id"] == "project-1"
    assert change["operation"] == "generate"
    assert change["status"] == "applied"
    assert change["new_state"]["summary"]
    assert change["previous_state"]["unsupported"]

REFERENCE_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)


class FakeVisionGateway:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def describe(self, **kwargs: Any):
        from platform_api.ai.providers.vision.gateway import VisionDescription

        self.calls.append(kwargs)
        return VisionDescription(
            content=self.content,
            provider="openai",
            model="gpt-4o-mini",
        )


@pytest.mark.asyncio
async def test_reference_analysis_enriches_the_design_context(tmp_path) -> None:
    analysis = {
        "summary": "Dark stage with a circular spectrum",
        "background": "Near-black city",
        "layout": "Centred ring",
        "layers": [
            {
                "name": "Spectrum",
                "kind": "spectrum",
                "description": "Circular pink bars",
                "position": "centred",
                "colors": ["#F72585"],
                "text": None,
                "confidence": 0.9,
            }
        ],
        "palette": ["#F72585"],
        "typography": "Bold sans",
        "spectrumType": "Circle",
        "effects": [],
        "limitations": ["Exact font is unknown"],
    }
    vision = FakeVisionGateway(json.dumps(analysis))
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()

    result = await run_generation_task(
        stream,
        task=make_task(),
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
        reference_image=REFERENCE_PNG,
        vision_gateway=vision,
    )

    assert vision.calls[0]["image_data_url"] == REFERENCE_PNG
    assert stream.find("stage.started")[0]["stageId"] == "reference"
    assert stream.find("stage.completed")[0]["stageId"] == "reference"

    payload = json.loads(gateway.calls[0]["messages"][1]["content"])
    reference = payload["compositionContext"]["reference"]
    assert reference["spectrumType"] == "Circle"
    assert reference["layers"][0]["kind"] == "spectrum"
    assert payload["compositionContext"]["template"]["id"] == "circular-bass"

    plan = stream.find("plan.created")[0]
    assert any("approximation" in note.casefold() for note in plan["assumptions"])
    assert plan["recreation"]["approximate"] is True
    assert "Exact font is unknown" in plan["recreation"]["notes"]
    assert plan["recreation"]["template"]["id"] == "circular-bass"
    assert result["reference"]["analyzed"] is True
    assert result["reference"]["layers"] == 1
    assert "Exact font is unknown" in result["reference"]["limitations"]


@pytest.mark.asyncio
async def test_template_retrieval_can_be_disabled(tmp_path) -> None:
    analysis = {
        "summary": "Dark stage with a circular spectrum",
        "layers": [{"name": "Spectrum", "kind": "spectrum"}],
        "spectrumType": "Circle",
    }
    vision = FakeVisionGateway(json.dumps(analysis))
    gateway = SequenceGateway([json.dumps(BRIEF), json.dumps(design_payload())])
    stream = FakeStream()
    stream.repo = FakeAssetRepo()
    task = make_task()
    task.options = {"template": "none"}

    result = await run_generation_task(
        stream,
        task=task,
        composition=None,
        capabilities=CAPABILITIES,
        gateway=gateway,
        image_gateway=FakeImageGateway(),
        asset_storage_root=str(tmp_path),
        reference_image=REFERENCE_PNG,
        vision_gateway=vision,
    )

    payload = json.loads(gateway.calls[0]["messages"][1]["content"])
    assert "template" not in payload["compositionContext"]
    assert result["template"] is None
