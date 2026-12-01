"""AI Studio model contract tests."""

from __future__ import annotations

from uuid import uuid4

from platform_api.ai.studio.models import (
    AiStudioMode,
    AiStudioPlan,
    AiStudioPlanStage,
    AiStudioStartRequest,
    AiStudioStartResponse,
    AiStudioTaskStatus,
)


def test_start_request_accepts_desktop_camel_case() -> None:
    request = AiStudioStartRequest.model_validate(
        {
            "mode": "generate",
            "prompt": "A neon spectrum",
            "options": {"style": "Neon"},
            "registryVersion": "editor:1:abcd",
            "referenceImage": "data:image/png;base64,abc",
            "composition": {"format": "studio-project"},
        }
    )
    assert request.mode is AiStudioMode.GENERATE
    assert request.registry_version == "editor:1:abcd"
    assert request.reference_image is not None
    assert request.options["style"] == "Neon"


def test_start_response_serialises_camel_case() -> None:
    session_id = uuid4()
    task_id = uuid4()
    payload = AiStudioStartResponse(
        session_id=session_id,
        task_id=task_id,
    ).model_dump(by_alias=True, mode="json")
    assert payload == {
        "sessionId": str(session_id),
        "taskId": str(task_id),
    }


def test_plan_stages_and_validation_defaults() -> None:
    plan = AiStudioPlan(
        plan_id="plan-1",
        session_id=uuid4(),
        registry_version="editor:1:abcd",
        intent=AiStudioMode.MODIFY,
        summary="Add a spectrum",
        stages=[
            AiStudioPlanStage(
                id="spectrum",
                title="Create spectrum",
                commands=[{"op": "node.create", "kind": "effects"}],
            )
        ],
    )
    assert plan.validation.ok is True
    assert plan.stages[0].commands[0]["op"] == "node.create"


def test_task_status_values() -> None:
    assert {status.value for status in AiStudioTaskStatus} == {
        "queued",
        "running",
        "applying",
        "validating",
        "succeeded",
        "failed",
        "cancelled",
    }
