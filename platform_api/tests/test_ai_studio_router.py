"""AI Studio router contract tests with a fake repository."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from platform_api.ai.studio.models import (
    AiStudioAssetRow,
    AiStudioCapabilityVersionRow,
    AiStudioChangeRow,
    AiStudioEventRow,
    AiStudioSessionRow,
    AiStudioTaskRow,
    AiStudioUsageRow,
    AiStudioUsageTotals,
)
from platform_api.exceptions import PlatformAPIError
from platform_api.middleware.auth import AuthContext, get_current_user
from platform_api.routers import ai_studio

USER_ID = uuid4()


class FakeRepo:
    def __init__(self) -> None:
        self.sessions: dict[UUID, AiStudioSessionRow] = {}
        self.tasks: dict[UUID, AiStudioTaskRow] = {}
        self.events: list[AiStudioEventRow] = []
        self.usage: list[AiStudioUsageRow] = []
        self.assets: dict[UUID, AiStudioAssetRow] = {}
        self.changes: dict[UUID, Any] = {}
        self.capability: AiStudioCapabilityVersionRow | None = None

    async def record_capability_version(self, **kwargs: Any):
        self.capability = AiStudioCapabilityVersionRow(
            id=uuid4(),
            registry_version=kwargs["registry_version"],
            editor_version=kwargs["editor_version"],
            registry_data=kwargs["registry_data"],
            created_at=datetime.utcnow(),
        )
        return self.capability

    async def create_session(self, **kwargs: Any):
        row = AiStudioSessionRow(
            id=uuid4(),
            user_id=kwargs["user_id"],
            composition_id=kwargs.get("composition_id"),
            title=kwargs["title"],
            prompt=kwargs["prompt"],
            status=kwargs.get("status", "active"),
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.sessions[row.id] = row
        return row

    async def create_task(self, **kwargs: Any):
        row = AiStudioTaskRow(
            id=uuid4(),
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            task_type=kwargs["task_type"],
            status=kwargs.get("status", "queued"),
            prompt=kwargs["prompt"],
            options=kwargs.get("options") or {},
            progress=0.0,
            error=None,
            registry_version=kwargs.get("registry_version"),
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
            started_at=None,
            completed_at=None,
        )
        self.tasks[row.id] = row
        return row

    async def append_event(self, **kwargs: Any):
        row = AiStudioEventRow(
            sequence=len(self.events) + 1,
            session_id=kwargs["session_id"],
            task_id=kwargs["task_id"],
            user_id=kwargs["user_id"],
            event_type=kwargs["event_type"],
            payload=kwargs.get("payload") or {},
            created_at=datetime.utcnow(),
        )
        self.events.append(row)
        return row

    async def list_events(
        self,
        task_id: UUID,
        user_id: UUID,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ):
        _ = task_id, user_id, limit
        return [row for row in self.events if row.sequence > after_sequence]

    async def get_task(self, task_id: UUID, user_id: UUID):
        task = self.tasks.get(task_id)
        return task if task and task.user_id == user_id else None

    async def list_tasks(self, session_id: UUID, user_id: UUID, *, limit: int = 100):
        return [
            task
            for task in self.tasks.values()
            if task.session_id == session_id and task.user_id == user_id
        ][:limit]

    async def update_task_status(
        self,
        task_id: UUID,
        user_id: UUID,
        *,
        status: str,
        error: str | None = None,
        progress: float | None = None,
    ):
        task = self.tasks.get(task_id)
        if not task or task.user_id != user_id:
            return None
        task.status = status
        task.error = error
        if progress is not None:
            task.progress = progress
        return task

    async def update_task_progress(
        self, task_id: UUID, user_id: UUID, progress: float
    ) -> None:
        task = self.tasks.get(task_id)
        if task and task.user_id == user_id:
            task.progress = progress

    async def get_session(self, session_id: UUID, user_id: UUID):
        session = self.sessions.get(session_id)
        return session if session and session.user_id == user_id else None

    async def list_changes(self, **kwargs: Any):
        return []

    async def get_change(self, change_id: UUID, user_id: UUID):
        change = self.changes.get(change_id)
        return change if change and change.user_id == user_id else None

    async def mark_change_reverted(self, change_id: UUID, user_id: UUID) -> None:
        change = self.changes.get(change_id)
        if change and change.user_id == user_id:
            change.status = "reverted"

    async def get_asset(self, asset_id: UUID, user_id: UUID) -> AiStudioAssetRow | None:
        row = self.assets.get(asset_id)
        return row if row and row.user_id == user_id else None

    async def get_latest_capability_version(self):
        return self.capability

    async def usage_totals(self, user_id: UUID, session_id: UUID | None = None):
        rows = [
            row
            for row in self.usage
            if row.user_id == user_id
            and (session_id is None or row.session_id == session_id)
        ]
        return AiStudioUsageTotals(
            calls=len(rows),
            input_tokens=sum(row.input_tokens for row in rows),
            output_tokens=sum(row.output_tokens for row in rows),
            cost=sum(row.cost for row in rows),
        )

    async def list_usage(self, session_id: UUID, user_id: UUID, *, limit: int = 50):
        return [
            row
            for row in self.usage
            if row.session_id == session_id and row.user_id == user_id
        ][:limit]


class FakeTaskManager:
    def start_fake(self, task, repo, user_id) -> None:
        _ = task, repo, user_id

    async def cancel(self, task_id, repo, user_id) -> bool:
        _ = task_id, repo, user_id
        return False


def make_client(
    repo: FakeRepo,
    monkeypatch,
    *,
    fake_manager: bool = True,
) -> TestClient:
    app = FastAPI()
    app.include_router(ai_studio.router)
    app.include_router(ai_studio.capabilities_router)
    app.dependency_overrides[ai_studio._get_ai_studio_repo] = lambda: repo
    app.dependency_overrides[get_current_user] = lambda: AuthContext(
        user_id=str(USER_ID),
        email="test@example.com",
        role="user",
    )
    if fake_manager:
        monkeypatch.setattr(
            ai_studio,
            "get_ai_studio_task_manager",
            lambda: FakeTaskManager(),
        )

    async def platform_error_handler(_request: Request, exc: PlatformAPIError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.error_code, "message": exc.message}},
        )

    app.add_exception_handler(PlatformAPIError, platform_error_handler)
    return TestClient(app)


def test_start_task_and_read_back_state(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    response = client.post(
        "/ai/studio/generate",
        json={
            "mode": "generate",
            "prompt": "Build a neon spectrum",
            "options": {"style": "Neon"},
            "composition": {"project": {"id": "project-1"}},
            "revision": "abc123",
            "registryVersion": "editor:1:abcd",
            "capabilities": {"editorVersion": "2.0.3"},
        },
    )
    assert response.status_code == 202
    data = response.json()
    assert data["sessionId"]
    assert data["taskId"]
    assert repo.sessions[UUID(data["sessionId"])].composition_id == "project-1"
    assert repo.tasks[UUID(data["taskId"])].status == "queued"
    assert repo.events[0].event_type == "task.queued"

    task = client.get(f"/ai/studio/tasks/{data['taskId']}")
    assert task.status_code == 200
    assert task.json()["status"] == "queued"

    session = client.get(f"/ai/studio/sessions/{data['sessionId']}")
    assert session.status_code == 200
    assert session.json()["tasks"][0]["id"] == data["taskId"]

    capabilities = client.get("/editor/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["registryVersion"] == "editor:1:abcd"


def test_cancel_uses_task_manager(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    created = client.post(
        "/ai/studio/modify",
        json={"mode": "modify", "prompt": "Make it red"},
    ).json()

    cancelled = client.post(f"/ai/studio/tasks/{created['taskId']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json() == {"cancelled": False}


def test_missing_task_is_404(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    response = client.get(f"/ai/studio/tasks/{uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_event_stream_carries_planned_events(monkeypatch) -> None:
    repo = FakeRepo()
    task_id = uuid4()
    session_id = uuid4()
    repo.tasks[task_id] = AiStudioTaskRow(
        id=task_id,
        session_id=session_id,
        user_id=USER_ID,
        task_type="generate",
        status="succeeded",
        prompt="A neon spectrum",
        options={},
        progress=1.0,
        error=None,
        registry_version=None,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
    )
    for index, (event_type, payload) in enumerate(
        [
            ("task.queued", {"mode": "generate"}),
            ("plan.created", {"stages": [{"id": "design", "title": "Designing"}], "fake": True}),
            ("stage.started", {"stageId": "design", "title": "Designing"}),
            ("stage.completed", {"stageId": "design", "title": "Designing"}),
            ("task.completed", {"summary": "Done", "canUndo": False, "fake": True}),
        ],
        start=1,
    ):
        repo.events.append(
            AiStudioEventRow(
                sequence=index,
                session_id=session_id,
                task_id=task_id,
                user_id=USER_ID,
                event_type=event_type,
                payload=payload,
                created_at=datetime.utcnow(),
            )
        )

    client = make_client(repo, monkeypatch)
    with client.stream("GET", f"/ai/studio/tasks/{task_id}/events") as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    assert "event: task.queued" in body
    assert "event: plan.created" in body
    assert "event: stage.started" in body
    assert "event: stage.completed" in body
    assert "event: task.completed" in body
    assert '"fake":true' in body


class RecordingTaskManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def start_fake(self, task, repo, user_id) -> None:
        _ = repo, user_id
        self.calls.append(("fake", task))

    def start(self, task, repo, user_id, runner, **kwargs) -> None:
        _ = repo, user_id, kwargs
        self.calls.append(("plan", (task, runner)))

    async def cancel(self, task_id, repo, user_id) -> bool:
        _ = task_id, repo, user_id
        return False


def test_capability_digest_selects_the_real_planner(monkeypatch) -> None:
    repo = FakeRepo()
    manager = RecordingTaskManager()
    client = make_client(repo, monkeypatch)
    monkeypatch.setattr(ai_studio, "get_ai_studio_task_manager", lambda: manager)
    monkeypatch.setattr(ai_studio, "_text_gateway", lambda: object())

    response = client.post(
        "/ai/studio/generate",
        json={
            "mode": "generate",
            "prompt": "Build a neon spectrum",
            "composition": {"project": {"id": "project-1"}},
            "revision": "abc123",
            "registryVersion": "editor:1:abcd",
            "capabilities": {
                "editorVersion": "2.0.3",
                "nodeTypes": [{"id": "media"}, {"id": "effects"}],
            },
        },
    )
    assert response.status_code == 202
    assert manager.calls[0][0] == "plan"
    task, runner = manager.calls[0][1]
    assert task.prompt == "Build a neon spectrum"
    assert callable(runner)


def test_missing_node_kinds_keep_the_fake_planner(monkeypatch) -> None:
    repo = FakeRepo()
    manager = RecordingTaskManager()
    client = make_client(repo, monkeypatch)
    monkeypatch.setattr(ai_studio, "get_ai_studio_task_manager", lambda: manager)

    response = client.post(
        "/ai/studio/generate",
        json={
            "prompt": "Build a neon spectrum",
            "capabilities": {"editorVersion": "2.0.3"},
        },
    )
    assert response.status_code == 202
    assert manager.calls[0][0] == "fake"



def test_session_usage_endpoint(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    created = client.post(
        "/ai/studio/generate",
        json={"prompt": "Usage check"},
    ).json()
    repo.usage.append(
        AiStudioUsageRow(
            id=uuid4(),
            session_id=UUID(created["sessionId"]),
            task_id=UUID(created["taskId"]),
            user_id=USER_ID,
            kind="text",
            provider="deepseek",
            model="deepseek-v4-flash",
            input_tokens=120,
            output_tokens=80,
            cost=0.00028,
            latency_ms=25,
            metadata={"estimatedTokens": False},
            created_at=datetime.utcnow(),
        )
    )

    response = client.get(f"/ai/studio/sessions/{created['sessionId']}/usage")
    assert response.status_code == 200
    data = response.json()
    assert data["sessionId"] == created["sessionId"]
    assert data["calls"] == 1
    assert data["inputTokens"] == 120
    assert data["outputTokens"] == 80
    assert data["cost"] == 0.00028
    assert data["recent"][0]["provider"] == "deepseek"


def test_session_usage_is_404_for_unknown_session(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    response = client.get(f"/ai/studio/sessions/{uuid4()}/usage")
    assert response.status_code == 404


def test_start_rejects_oversized_capabilities(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    response = client.post(
        "/ai/studio/generate",
        json={
            "prompt": "Too big",
            "capabilities": {
                "nodeTypes": [{"id": "media"}],
                "blob": "x" * 600_000,
            },
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert repo.sessions == {}


class BusyTaskManager(RecordingTaskManager):
    def active_count(self, user_id) -> int:
        _ = user_id
        return 2


def test_concurrent_builds_are_limited(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    monkeypatch.setattr(ai_studio, "get_ai_studio_task_manager", lambda: BusyTaskManager())

    response = client.post(
        "/ai/studio/generate",
        json={
            "prompt": "Busy",
            "capabilities": {"nodeTypes": [{"id": "media"}]},
        },
    )
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMITED"
    assert repo.sessions == {}


def test_user_cost_cap_blocks_generation(monkeypatch) -> None:
    repo = FakeRepo()
    repo.usage.append(
        AiStudioUsageRow(
            id=uuid4(),
            session_id=uuid4(),
            task_id=uuid4(),
            user_id=USER_ID,
            kind="text",
            provider="deepseek",
            model="deepseek-v4-flash",
            input_tokens=0,
            output_tokens=0,
            cost=30.0,
            latency_ms=None,
            metadata={},
            created_at=datetime.utcnow(),
        )
    )
    manager = RecordingTaskManager()
    client = make_client(repo, monkeypatch)
    monkeypatch.setattr(ai_studio, "get_ai_studio_task_manager", lambda: manager)
    monkeypatch.setattr(ai_studio, "_text_gateway", lambda: object())

    response = client.post(
        "/ai/studio/generate",
        json={
            "prompt": "Over budget",
            "capabilities": {"nodeTypes": [{"id": "media"}]},
        },
    )
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "QUOTA_EXCEEDED"
    assert manager.calls == []
    assert repo.sessions == {}


PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da63f8ff1f00027903d15d2c9a7c0000000049454e44ae426082"
)


def test_asset_content_is_served(monkeypatch, tmp_path) -> None:
    from platform_api.ai.studio.assets import save_asset_bytes

    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    asset_id = uuid4()
    session_id = uuid4()
    reference = save_asset_bytes(
        tmp_path,
        session_id=session_id,
        asset_id=asset_id,
        extension=".png",
        data=PNG_BYTES,
    )
    repo.assets[asset_id] = AiStudioAssetRow(
        id=asset_id,
        session_id=session_id,
        user_id=USER_ID,
        asset_type="image",
        name="Neon city",
        prompt="neon city",
        provider="fal",
        model="flux-pro",
        storage_reference=reference,
        status="ready",
        width=1024,
        height=576,
        cost=0.01,
        metadata={},
        created_at=datetime.utcnow(),
    )
    monkeypatch.setattr(ai_studio, "_asset_storage_root", lambda: str(tmp_path))

    response = client.get(f"/ai/studio/assets/{asset_id}/content")
    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["content-type"] == "image/png"


def test_asset_content_is_404_without_bytes(monkeypatch, tmp_path) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    asset_id = uuid4()
    repo.assets[asset_id] = AiStudioAssetRow(
        id=asset_id,
        session_id=uuid4(),
        user_id=USER_ID,
        asset_type="image",
        name="Missing",
        prompt="missing",
        provider=None,
        model=None,
        storage_reference=None,
        status="planned",
        width=None,
        height=None,
        cost=None,
        metadata={},
        created_at=datetime.utcnow(),
    )
    monkeypatch.setattr(ai_studio, "_asset_storage_root", lambda: str(tmp_path))

    response = client.get(f"/ai/studio/assets/{asset_id}/content")
    assert response.status_code == 404


def _change_row(
    *,
    previous_state=None,
    status: str = "applied",
) -> AiStudioChangeRow:
    return AiStudioChangeRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=USER_ID,
        task_id=uuid4(),
        composition_id="project-1",
        operation="modify",
        affected_component_ids=["node-1"],
        previous_state=previous_state,
        new_state={"summary": "Modify"},
        status=status,
        created_at=datetime.utcnow(),
    )


def test_revert_returns_compensating_commands(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    change = _change_row(
        previous_state={
            "commands": [
                {
                    "op": "node.setProps",
                    "nodeId": "node-1",
                    "props": {"channel.circleColor": "#8B5CF6"},
                }
            ]
        }
    )
    repo.changes[change.id] = change

    response = client.post(f"/ai/studio/history/{change.id}/revert")
    assert response.status_code == 200
    data = response.json()
    assert data["changeId"] == str(change.id)
    assert data["compositionId"] == "project-1"
    assert data["label"] == "Revert modify"
    assert data["commands"][0]["nodeId"] == "node-1"
    assert change.status == "reverted"


def test_revert_rejects_created_components(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    change = _change_row(
        previous_state={"unsupported": "Use the editor's Undo AI build."}
    )
    repo.changes[change.id] = change

    response = client.post(f"/ai/studio/history/{change.id}/revert")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONFLICT"
    assert change.status == "applied"


def test_revert_rejects_already_reverted_changes(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    change = _change_row(
        previous_state={"commands": [{"op": "project.update", "patch": {}}]},
        status="reverted",
    )
    repo.changes[change.id] = change

    response = client.post(f"/ai/studio/history/{change.id}/revert")
    assert response.status_code == 409


class _CritiqueRouting:
    async def vision(self):
        from types import SimpleNamespace

        return SimpleNamespace(provider="test", model="vision")


class _CritiqueVision:
    def __init__(self, content: str) -> None:
        self.content = content

    async def describe(self, **_kwargs):
        from types import SimpleNamespace

        return SimpleNamespace(content=self.content, provider="test", model="vision")


class _CritiqueBilling:
    def __init__(self) -> None:
        self.charges: list[dict[str, Any]] = []
        self.refunds: list[dict[str, Any]] = []

    async def charge(self, **kwargs: Any):
        self.charges.append(kwargs)
        return object()

    async def refund(self, _charge, **kwargs: Any) -> None:
        self.refunds.append(kwargs)


def _succeeded_task(client: TestClient, repo: FakeRepo) -> UUID:
    response = client.post(
        "/ai/studio/generate",
        json={"mode": "generate", "prompt": "Build a neon spectrum"},
    )
    assert response.status_code == 202
    task_id = UUID(response.json()["taskId"])
    repo.tasks[task_id].status = "succeeded"
    return task_id


def _critique_payload(task_id: UUID) -> dict[str, Any]:
    return {
        "taskId": str(task_id),
        "prompt": "Cyberpunk supercar visualizer",
        "summary": "7 layers",
        "image": "data:image/jpeg;base64," + "A" * 64,
        "nodes": [{"id": "node-glow", "name": "Glow ring", "kind": "effects"}],
        "effects": [{"id": "effect-glow", "name": "Glow", "type": "glow-bloom"}],
    }


def test_critique_filters_and_clamps_repairs(monkeypatch) -> None:
    import json

    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    task_id = _succeeded_task(client, repo)
    report = {
        "score": 6.5,
        "verdict": "Good structure, blown highlights",
        "issues": [
            {"code": "BLOWN_HIGHLIGHTS", "severity": "error", "message": "The glow clips white."}
        ],
        "repairs": [
            {
                "kind": "node.property",
                "target": "Glow ring",
                "property": "behaviour.opacity",
                "value": 180,
            },
            {
                "kind": "node.property",
                "target": "Glow ring",
                "property": "behaviour.unknown",
                "value": 1,
            },
            {
                "kind": "effect.param",
                "target": "Glow",
                "param": "strength",
                "value": 99,
            },
            {"kind": "layer.create", "target": "x", "value": 1},
        ],
    }
    billing = _CritiqueBilling()
    monkeypatch.setattr(ai_studio, "_studio_routing", lambda: _CritiqueRouting())
    monkeypatch.setattr(ai_studio, "_vision_gateway", lambda: _CritiqueVision(json.dumps(report)))
    monkeypatch.setattr(ai_studio, "_studio_billing", lambda *_args: billing)

    response = client.post("/ai/studio/critique", json=_critique_payload(task_id))

    assert response.status_code == 200
    body = response.json()
    assert body["score"] == 6.5
    assert [repair["kind"] for repair in body["repairs"]] == [
        "node.property",
        "effect.param",
    ]
    assert body["repairs"][0]["value"] == 100
    assert body["repairs"][1]["value"] == 3
    assert len(billing.charges) == 1
    assert billing.charges[0]["operation"] == "ai_studio_vision"
    assert billing.refunds == []


def test_critique_rejects_unfinished_tasks(monkeypatch) -> None:
    repo = FakeRepo()
    client = make_client(repo, monkeypatch)
    response = client.post(
        "/ai/studio/generate",
        json={"mode": "generate", "prompt": "Build a neon spectrum"},
    )
    task_id = UUID(response.json()["taskId"])

    result = client.post("/ai/studio/critique", json=_critique_payload(task_id))

    assert result.status_code == 409
    assert result.json()["error"]["code"] == "CONFLICT"
