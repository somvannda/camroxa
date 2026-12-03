"""AI Studio logical models and API schemas.

The backend keeps the editor's composition as opaque native data; these models
describe the orchestration records around it (sessions, tasks, events, assets
and change history), not a second composition format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class AiStudioMode(StrEnum):
    GENERATE = "generate"
    MODIFY = "modify"
    RECREATE = "recreate"


class AiStudioSessionStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    FAILED = "failed"


class AiStudioTaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    APPLYING = "applying"
    VALIDATING = "validating"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AiStudioAssetStatus(StrEnum):
    PLANNED = "planned"
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"
    REUSED = "reused"


class AiStudioChangeStatus(StrEnum):
    APPLIED = "applied"
    REVERTED = "reverted"
    FAILED = "failed"


class AiStudioBaseModel(BaseModel):
    """Camel-case API contract used by the desktop client."""

    model_config = ConfigDict(
        populate_by_name=True,
        alias_generator=to_camel,
        extra="forbid",
    )


class AiStudioStartRequest(AiStudioBaseModel):
    mode: AiStudioMode = AiStudioMode.MODIFY
    prompt: str = Field(min_length=1, max_length=8_000)
    options: dict[str, Any] = Field(default_factory=dict)
    composition: dict[str, Any] | None = None
    revision: str | None = Field(default=None, max_length=240)
    registry_version: str | None = Field(default=None, max_length=240)
    capabilities: dict[str, Any] | None = None
    reference_image: str | None = Field(default=None, max_length=16_500_000)
    audio: dict[str, Any] | None = None
    performance: dict[str, Any] | None = None


class AiStudioStartResponse(AiStudioBaseModel):
    session_id: UUID
    task_id: UUID


class AiStudioSessionResponse(AiStudioBaseModel):
    id: UUID
    composition_id: str | None = None
    title: str
    status: AiStudioSessionStatus
    created_at: datetime
    updated_at: datetime


class AiStudioTaskResponse(AiStudioBaseModel):
    id: UUID
    session_id: UUID
    task_type: AiStudioMode
    status: AiStudioTaskStatus
    prompt: str
    progress: float = 0.0
    error: str | None = None
    registry_version: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class AiStudioSessionDetail(AiStudioSessionResponse):
    tasks: list[AiStudioTaskResponse] = Field(default_factory=list)


class AiStudioCancelResponse(AiStudioBaseModel):
    cancelled: bool


class EditorCapabilityVersionResponse(AiStudioBaseModel):
    registry_version: str
    editor_version: str
    registry_data: dict[str, Any]
    created_at: datetime


class AiStudioCritiqueNode(AiStudioBaseModel):
    id: str = Field(max_length=120)
    name: str = Field(max_length=200)
    kind: str | None = Field(default=None, max_length=80)
    paths: list[str] = Field(default_factory=list, max_length=80)


class AiStudioCritiqueEffect(AiStudioBaseModel):
    id: str = Field(max_length=120)
    name: str = Field(max_length=200)
    type: str | None = Field(default=None, max_length=80)


class AiStudioCritiqueRequest(AiStudioBaseModel):
    task_id: UUID
    prompt: str = Field(min_length=1, max_length=8_000)
    summary: str | None = Field(default=None, max_length=4_000)
    image: str = Field(min_length=32, max_length=16_500_000)
    nodes: list[AiStudioCritiqueNode] = Field(default_factory=list, max_length=200)
    effects: list[AiStudioCritiqueEffect] = Field(default_factory=list, max_length=100)


class AiStudioCritiqueIssue(AiStudioBaseModel):
    code: str = Field(max_length=80)
    severity: str = Field(default="warning", max_length=20)
    message: str = Field(max_length=600)


class AiStudioCritiqueRepair(AiStudioBaseModel):
    kind: str = Field(max_length=40)
    target: str = Field(max_length=200)
    property: str | None = Field(default=None, max_length=120)
    param: str | None = Field(default=None, max_length=120)
    value: bool | int | float | str | None = None
    reason: str | None = Field(default=None, max_length=300)


class AiStudioCritiqueResponse(AiStudioBaseModel):
    score: float = Field(ge=0.0, le=10.0)
    verdict: str = Field(max_length=600)
    issues: list[AiStudioCritiqueIssue] = Field(default_factory=list)
    repairs: list[AiStudioCritiqueRepair] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None


class AiStudioEventResponse(AiStudioBaseModel):
    sequence: int
    task_id: UUID
    event_type: str
    payload: dict[str, Any]
    created_at: datetime


class AiStudioAssetResponse(AiStudioBaseModel):
    id: UUID
    session_id: UUID
    asset_type: str
    name: str
    prompt: str
    provider: str | None = None
    model: str | None = None
    storage_reference: str | None = None
    status: AiStudioAssetStatus
    width: int | None = None
    height: int | None = None
    cost: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AiStudioChangeResponse(AiStudioBaseModel):
    id: UUID
    session_id: UUID
    task_id: UUID | None = None
    composition_id: str | None = None
    operation: str
    affected_component_ids: list[str] = Field(default_factory=list)
    previous_state: dict[str, Any] | None = None
    new_state: dict[str, Any] | None = None
    status: AiStudioChangeStatus
    created_at: datetime


class AiStudioRevertResponse(AiStudioBaseModel):
    change_id: UUID
    composition_id: str | None = None
    label: str
    commands: list[dict[str, Any]] = Field(default_factory=list)


class AiStudioUsageCallResponse(AiStudioBaseModel):
    id: UUID
    kind: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    latency_ms: int | None = None
    created_at: datetime


class AiStudioUsageResponse(AiStudioBaseModel):
    session_id: UUID
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    recent: list[AiStudioUsageCallResponse] = Field(default_factory=list)


class AiStudioAssetTask(AiStudioBaseModel):
    id: str
    name: str
    category: str
    prompt: str
    negative_prompt: str | None = None
    aspect: str | None = None
    width: int | None = None
    height: int | None = None
    transparent: bool = False
    provider: str | None = None
    model: str | None = None


class AiStudioPlanStage(AiStudioBaseModel):
    id: str
    title: str
    depends_on: list[str] = Field(default_factory=list)
    commands: list[dict[str, Any]] = Field(default_factory=list)


class AiStudioValidationIssue(AiStudioBaseModel):
    code: str
    severity: str
    message: str
    path: str | None = None
    component_id: str | None = None


class AiStudioValidation(AiStudioBaseModel):
    ok: bool = True
    issues: list[AiStudioValidationIssue] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)
    performance: dict[str, Any] = Field(default_factory=dict)


class AiStudioPlan(AiStudioBaseModel):
    plan_id: str
    session_id: UUID
    version: int = 1
    registry_version: str
    intent: AiStudioMode
    summary: str
    assumptions: list[str] = Field(default_factory=list)
    assets: list[AiStudioAssetTask] = Field(default_factory=list)
    stages: list[AiStudioPlanStage] = Field(default_factory=list)
    affected_component_ids: list[str] = Field(default_factory=list)
    revert_commands: list[dict[str, Any]] = Field(default_factory=list)
    revert_supported: bool = False
    validation: AiStudioValidation = Field(default_factory=AiStudioValidation)


# ---------------------------------------------------------------------------
# Repository rows (not API schemas)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AiStudioSessionRow:
    id: UUID
    user_id: UUID
    composition_id: str | None
    title: str
    prompt: str
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(slots=True)
class AiStudioTaskRow:
    id: UUID
    session_id: UUID
    user_id: UUID
    task_type: str
    status: str
    prompt: str
    options: dict[str, Any]
    progress: float
    error: str | None
    registry_version: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(slots=True)
class AiStudioEventRow:
    sequence: int
    session_id: UUID
    task_id: UUID
    user_id: UUID
    event_type: str
    payload: dict[str, Any]
    created_at: datetime


@dataclass(slots=True)
class AiStudioAssetRow:
    id: UUID
    session_id: UUID
    user_id: UUID
    asset_type: str
    name: str
    prompt: str
    provider: str | None
    model: str | None
    storage_reference: str | None
    status: str
    width: int | None
    height: int | None
    cost: float | None
    metadata: dict[str, Any]
    created_at: datetime
    dedupe_key: str | None = None


@dataclass(slots=True)
class AiStudioChangeRow:
    id: UUID
    session_id: UUID
    user_id: UUID
    task_id: UUID | None
    composition_id: str | None
    operation: str
    affected_component_ids: list[str]
    previous_state: dict[str, Any] | None
    new_state: dict[str, Any] | None
    status: str
    created_at: datetime


@dataclass(slots=True)
class AiStudioCapabilityVersionRow:
    id: UUID
    registry_version: str
    editor_version: str
    registry_data: dict[str, Any]
    created_at: datetime


@dataclass(slots=True)
class AiStudioUsageRow:
    id: UUID
    session_id: UUID
    task_id: UUID
    user_id: UUID
    kind: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost: float
    latency_ms: int | None
    metadata: dict[str, Any]
    created_at: datetime


@dataclass(slots=True)
class AiStudioUsageTotals:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0


@dataclass(slots=True)
class AiStudioTaskSummary:
    task_id: UUID
    session_id: UUID
    status: str
    progress: float
    error: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
