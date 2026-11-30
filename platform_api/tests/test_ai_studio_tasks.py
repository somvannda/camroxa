"""In-process fake planner/task runner tests."""

from __future__ import annotations

import asyncio
from datetime import datetime
from uuid import UUID, uuid4

import pytest

from platform_api.ai.studio.models import AiStudioEventRow, AiStudioTaskRow
from platform_api.ai.studio.tasks import AiStudioTaskManager
from platform_api.exceptions import ValidationError


def make_task() -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=uuid4(),
        session_id=uuid4(),
        user_id=uuid4(),
        task_type="generate",
        status="queued",
        prompt="A neon spectrum",
        options={},
        progress=0.0,
        error=None,
        registry_version="editor:1:abcd",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        started_at=None,
        completed_at=None,
    )


class FakeRepo:
    def __init__(self, task: AiStudioTaskRow) -> None:
        self.task = task
        self.events: list[AiStudioEventRow] = []
        self.progress = 0.0

    async def get_task(self, task_id: UUID, user_id: UUID):
        _ = task_id, user_id
        return self.task

    async def update_task_status(
        self,
        task_id: UUID,
        user_id: UUID,
        *,
        status: str,
        error: str | None = None,
        progress: float | None = None,
    ):
        _ = task_id, user_id
        self.task.status = status
        self.task.error = error
        if progress is not None:
            self.task.progress = progress
        return self.task

    async def update_task_progress(
        self, task_id: UUID, user_id: UUID, progress: float
    ) -> None:
        _ = task_id, user_id
        self.progress = progress
        self.task.progress = progress

    async def append_event(self, **kwargs):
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


@pytest.mark.asyncio
async def test_fake_planner_streams_stages_and_completes() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()
    manager.start_fake(task, repo, task.user_id)

    deadline = asyncio.get_running_loop().time() + 4.0
    while task.status != "succeeded" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)

    assert task.status == "succeeded"
    assert repo.progress == 1.0
    types = [event.event_type for event in repo.events]
    assert types[0] == "task.started"
    assert types[1] == "plan.created"
    assert types.count("stage.started") == 5
    assert types.count("stage.completed") == 5
    assert types[-1] == "task.completed"
    plan = repo.events[1].payload
    assert plan["fake"] is True
    assert len(plan["stages"]) == 5


@pytest.mark.asyncio
async def test_cancel_stops_the_fake_planner() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()
    manager.start_fake(task, repo, task.user_id)
    await asyncio.sleep(0.05)

    assert await manager.cancel(task.id, repo, task.user_id) is True
    assert task.status == "cancelled"
    assert repo.events[-1].event_type == "task.cancelled"
    assert not any(event.event_type == "task.completed" for event in repo.events)


@pytest.mark.asyncio
async def test_real_runner_streams_events_and_completes() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()

    async def runner(stream):
        await stream.event(
            "stage.commands",
            {"stageId": "project", "commands": [{"op": "project.update"}]},
        )
        await stream.progress(0.5)
        return {"summary": "Streamed", "canUndo": True}

    manager.start(task, repo, task.user_id, runner)
    deadline = asyncio.get_running_loop().time() + 4.0
    while task.status != "succeeded" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)

    assert task.status == "succeeded"
    assert task.progress == 1.0
    types = [event.event_type for event in repo.events]
    assert types == [
        "task.started",
        "stage.commands",
        "task.completed",
    ]
    assert repo.events[-1].payload["canUndo"] is True


@pytest.mark.asyncio
async def test_runner_failure_records_details() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()

    async def runner(stream):
        _ = stream
        raise ValidationError("Design failed.", details={"issues": [{"code": "X"}]})

    manager.start(task, repo, task.user_id, runner)
    deadline = asyncio.get_running_loop().time() + 4.0
    while task.status != "failed" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)

    assert task.status == "failed"
    assert task.error == "Design failed."
    failure = repo.events[-1]
    assert failure.event_type == "task.failed"
    assert failure.payload["message"] == "Design failed."
    assert failure.payload["details"] == {"issues": [{"code": "X"}]}


@pytest.mark.asyncio
async def test_cancel_stops_a_real_runner() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()

    async def runner(stream):
        await stream.event("stage.started", {"stageId": "project"})
        await asyncio.sleep(30)

    manager.start(task, repo, task.user_id, runner)
    await asyncio.sleep(0.05)

    assert await manager.cancel(task.id, repo, task.user_id) is True
    assert task.status == "cancelled"
    assert repo.events[-1].event_type == "task.cancelled"
    assert not any(event.event_type == "task.completed" for event in repo.events)


@pytest.mark.asyncio
async def test_runner_timeout_fails_the_task() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()

    async def runner(stream):
        _ = stream
        await asyncio.sleep(30)

    manager.start(task, repo, task.user_id, runner, timeout=0.05)
    deadline = asyncio.get_running_loop().time() + 4.0
    while task.status != "failed" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)

    assert task.status == "failed"
    assert task.error == "The AI Studio task timed out."
    assert repo.events[-1].event_type == "task.failed"
    assert repo.events[-1].payload["details"] == {"timeoutSeconds": 0.05}
    assert manager.active_count(task.user_id) == 0


@pytest.mark.asyncio
async def test_active_count_tracks_running_tasks() -> None:
    task = make_task()
    repo = FakeRepo(task)
    manager = AiStudioTaskManager()

    async def runner(stream):
        _ = stream
        await asyncio.sleep(30)

    manager.start(task, repo, task.user_id, runner)
    await asyncio.sleep(0.02)
    assert manager.active_count(task.user_id) == 1

    await manager.cancel(task.id, repo, task.user_id)
    assert manager.active_count(task.user_id) == 0
