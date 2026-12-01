"""In-process AI Studio task runner.

The runner owns task lifecycle (status, events, cancellation) and delegates the
actual work to a coroutine that receives a `TaskStream`. The fake planner and the
real agent orchestrator use the same event protocol, so the editor streaming
path does not change when durable workers replace the in-process tasks.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable
from uuid import UUID

from platform_api.ai.studio.models import (
    AiStudioTaskRow,
    AiStudioTaskStatus,
)
from platform_api.ai.studio.repository import AiStudioRepository

FAKE_STAGES: tuple[tuple[str, str], ...] = (
    ("understand", "Understanding prompt"),
    ("design", "Designing composition"),
    ("layers", "Creating layers"),
    ("audio", "Connecting audio intelligence"),
    ("validate", "Validating composition"),
)

TERMINAL_STATUSES = {
    AiStudioTaskStatus.SUCCEEDED.value,
    AiStudioTaskStatus.FAILED.value,
    AiStudioTaskStatus.CANCELLED.value,
}

RunnerResult = dict[str, Any]
TaskRunner = Callable[["TaskStream"], Awaitable[RunnerResult | None]]


class TaskStream:
    """Event/progress emitter scoped to one task."""

    def __init__(
        self,
        task: AiStudioTaskRow,
        repo: AiStudioRepository,
        user_id: UUID,
    ) -> None:
        self.task = task
        self.repo = repo
        self.user_id = user_id
        self._progress = 0.0

    async def event(self, event_type: str, payload: dict[str, Any]) -> None:
        await self.repo.append_event(
            task_id=self.task.id,
            session_id=self.task.session_id,
            user_id=self.user_id,
            event_type=event_type,
            payload=payload,
        )

    async def progress(self, value: float) -> None:
        self._progress = max(0.0, min(1.0, value))
        await self.repo.update_task_progress(
            self.task.id,
            self.user_id,
            self._progress,
        )

    async def record_usage(self, record: Any, totals: Any) -> None:
        """Persist one provider call and broadcast the running totals."""
        payload = (
            record.to_payload()
            if hasattr(record, "to_payload")
            else dict(record)
        )
        totals_payload = {
            "calls": int(getattr(totals, "calls", 0)),
            "inputTokens": int(getattr(totals, "input_tokens", 0)),
            "outputTokens": int(getattr(totals, "output_tokens", 0)),
            "cost": round(float(getattr(totals, "cost", 0.0)), 6),
        }
        await self.repo.record_usage(
            session_id=self.task.session_id,
            task_id=self.task.id,
            user_id=self.user_id,
            kind=str(payload.get("kind") or "text"),
            provider=str(payload.get("provider") or ""),
            model=str(payload.get("model") or ""),
            input_tokens=int(payload.get("inputTokens") or 0),
            output_tokens=int(payload.get("outputTokens") or 0),
            cost=float(payload.get("cost") or 0.0),
            latency_ms=payload.get("latencyMs"),
            metadata=payload.get("metadata") or {},
        )
        await self.event(
            "usage.updated",
            {"call": payload, "totals": totals_payload},
        )

    @property
    def current_progress(self) -> float:
        return self._progress


class AiStudioTaskManager:
    """Owns in-process AI Studio tasks and their cancellation."""

    def __init__(self) -> None:
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._owners: dict[UUID, UUID] = {}

    def start(
        self,
        task: AiStudioTaskRow,
        repo: AiStudioRepository,
        user_id: UUID,
        runner: TaskRunner,
        *,
        timeout: float | None = None,
    ) -> None:
        if task.id in self._tasks:
            return
        self._owners[task.id] = user_id
        self._tasks[task.id] = asyncio.create_task(
            self._run(task, repo, user_id, runner, timeout),
            name=f"ai-studio-{task.id}",
        )

    def active_count(self, user_id: UUID) -> int:
        return sum(1 for owner in self._owners.values() if owner == user_id)

    def start_fake(
        self,
        task: AiStudioTaskRow,
        repo: AiStudioRepository,
        user_id: UUID,
    ) -> None:
        self.start(task, repo, user_id, _fake_runner)

    async def cancel(
        self,
        task_id: UUID,
        repo: AiStudioRepository,
        user_id: UUID,
    ) -> bool:
        task = self._tasks.pop(task_id, None)
        if task is not None:
            self._owners.pop(task_id, None)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # A cancellation delivered before the coroutine starts never runs
            # its handler; settle the DB row here in that case.
            record = await repo.get_task(task_id, user_id)
            if record is not None and record.status not in TERMINAL_STATUSES:
                await repo.update_task_status(
                    task_id,
                    user_id,
                    status=AiStudioTaskStatus.CANCELLED.value,
                    error="Cancelled by the user.",
                )
                await repo.append_event(
                    task_id=task_id,
                    session_id=record.session_id,
                    user_id=user_id,
                    event_type="task.cancelled",
                    payload={"reason": "user"},
                )
            return True
        record = await repo.get_task(task_id, user_id)
        if record is None or record.status in TERMINAL_STATUSES:
            return False
        await repo.update_task_status(
            task_id,
            user_id,
            status=AiStudioTaskStatus.CANCELLED.value,
            error="Cancelled by the user.",
        )
        await repo.append_event(
            task_id=task_id,
            session_id=record.session_id,
            user_id=user_id,
            event_type="task.cancelled",
            payload={"reason": "user"},
        )
        return True

    async def _run(
        self,
        task: AiStudioTaskRow,
        repo: AiStudioRepository,
        user_id: UUID,
        runner: TaskRunner,
        timeout: float | None = None,
    ) -> None:
        stream = TaskStream(task, repo, user_id)
        try:
            await repo.update_task_status(
                task.id,
                user_id,
                status=AiStudioTaskStatus.RUNNING.value,
            )
            await repo.append_event(
                task_id=task.id,
                session_id=task.session_id,
                user_id=user_id,
                event_type="task.started",
                payload={"mode": task.task_type},
            )
            if timeout and timeout > 0:
                completion = await asyncio.wait_for(runner(stream), timeout=timeout)
            else:
                completion = await runner(stream)
            await repo.append_event(
                task_id=task.id,
                session_id=task.session_id,
                user_id=user_id,
                event_type="task.completed",
                payload=completion or {},
            )
            await repo.update_task_status(
                task.id,
                user_id,
                status=AiStudioTaskStatus.SUCCEEDED.value,
                progress=1.0,
            )
        except asyncio.CancelledError:
            await repo.update_task_status(
                task.id,
                user_id,
                status=AiStudioTaskStatus.CANCELLED.value,
                error="Cancelled by the user.",
            )
            await repo.append_event(
                task_id=task.id,
                session_id=task.session_id,
                user_id=user_id,
                event_type="task.cancelled",
                payload={"reason": "user"},
            )
        except TimeoutError:
            message = "The AI Studio task timed out."
            await repo.update_task_status(
                task.id,
                user_id,
                status=AiStudioTaskStatus.FAILED.value,
                error=message,
            )
            await repo.append_event(
                task_id=task.id,
                session_id=task.session_id,
                user_id=user_id,
                event_type="task.failed",
                payload={
                    "message": message,
                    "details": {"timeoutSeconds": timeout},
                },
            )
        except Exception as error:
            await repo.update_task_status(
                task.id,
                user_id,
                status=AiStudioTaskStatus.FAILED.value,
                error=str(error),
            )
            failure_payload: dict[str, Any] = {"message": str(error)}
            details = getattr(error, "details", None)
            if isinstance(details, dict):
                failure_payload["details"] = details
            await repo.append_event(
                task_id=task.id,
                session_id=task.session_id,
                user_id=user_id,
                event_type="task.failed",
                payload=failure_payload,
            )
        finally:
            self._tasks.pop(task.id, None)
            self._owners.pop(task.id, None)


async def _fake_runner(stream: TaskStream) -> RunnerResult:
    """Deterministic planner used until AIS-309 wires the real scenarios."""
    await stream.event(
        "plan.created",
        {
            "summary": "Fake planner: building a native visualizer preview.",
            "stages": [
                {"id": stage_id, "title": title}
                for stage_id, title in FAKE_STAGES
            ],
            "fake": True,
        },
    )

    for index, (stage_id, title) in enumerate(FAKE_STAGES):
        await stream.event(
            "stage.started",
            {"stageId": stage_id, "title": title},
        )
        await asyncio.sleep(0.18)
        await stream.event(
            "stage.completed",
            {"stageId": stage_id, "title": title},
        )
        await stream.progress((index + 1) / len(FAKE_STAGES))

    return {
        "summary": "Fake planner completed the streaming path.",
        "canUndo": False,
        "fake": True,
    }


_task_manager: AiStudioTaskManager | None = None


def get_ai_studio_task_manager() -> AiStudioTaskManager:
    global _task_manager
    if _task_manager is None:
        _task_manager = AiStudioTaskManager()
    return _task_manager
