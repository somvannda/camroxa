"""Authenticated AI Visualizer Studio endpoints."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Any, AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from platform_api.ai.studio.assets import mime_for_reference, read_asset_bytes
from platform_api.ai.studio.billing import VISION_OPERATION
from platform_api.ai.studio.critique import (
    CRITIQUE_SYSTEM_PROMPT,
    build_critique_prompt,
    parse_critique_content,
)
from platform_api.ai.studio.limits import (
    enforce_payload_limits,
    get_studio_limits,
)
from platform_api.ai.studio.models import (
    AiStudioAssetResponse,
    AiStudioAssetStatus,
    AiStudioCancelResponse,
    AiStudioChangeResponse,
    AiStudioChangeStatus,
    AiStudioCritiqueRequest,
    AiStudioCritiqueResponse,
    AiStudioMode,
    AiStudioRevertResponse,
    AiStudioSessionDetail,
    AiStudioSessionResponse,
    AiStudioSessionStatus,
    AiStudioStartRequest,
    AiStudioStartResponse,
    AiStudioTaskResponse,
    AiStudioTaskStatus,
    AiStudioUsageCallResponse,
    AiStudioUsageResponse,
    EditorCapabilityVersionResponse,
)
from platform_api.ai.studio.repository import (
    AiStudioAssetRow,
    AiStudioChangeRow,
    AiStudioRepository,
    AiStudioSessionRow,
    AiStudioTaskRow,
    AiStudioUsageRow,
)
from platform_api.ai.studio.tasks import (
    TERMINAL_STATUSES,
    get_ai_studio_task_manager,
)
from platform_api.ai.studio.usage import enforce_user_budget
from platform_api.exceptions import (
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    RateLimitedError,
)
from platform_api.middleware.auth import AuthContext, get_current_user


async def _get_ai_studio_repo() -> AiStudioRepository:
    raise NotImplementedError(
        "AiStudioRepository dependency not configured. Wire via app.dependency_overrides."
    )


RepoDep = Annotated[AiStudioRepository, Depends(_get_ai_studio_repo)]
CurrentUserDep = Annotated[AuthContext, Depends(get_current_user)]

router = APIRouter(prefix="/ai/studio", tags=["ai-studio"])
capabilities_router = APIRouter(prefix="/editor", tags=["editor"])


def _user_id(ctx: AuthContext) -> UUID:
    return UUID(str(ctx.user_id))


def _session(row: AiStudioSessionRow) -> AiStudioSessionResponse:
    return AiStudioSessionResponse(
        id=row.id,
        composition_id=row.composition_id,
        title=row.title,
        status=AiStudioSessionStatus(row.status),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _task(row: AiStudioTaskRow) -> AiStudioTaskResponse:
    return AiStudioTaskResponse(
        id=row.id,
        session_id=row.session_id,
        task_type=AiStudioMode(row.task_type),
        status=AiStudioTaskStatus(row.status),
        prompt=row.prompt,
        progress=row.progress,
        error=row.error,
        registry_version=row.registry_version,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
    )


def _asset(row: AiStudioAssetRow) -> AiStudioAssetResponse:
    return AiStudioAssetResponse(
        id=row.id,
        session_id=row.session_id,
        asset_type=row.asset_type,
        name=row.name,
        prompt=row.prompt,
        provider=row.provider,
        model=row.model,
        storage_reference=row.storage_reference,
        status=AiStudioAssetStatus(row.status),
        width=row.width,
        height=row.height,
        cost=row.cost,
        metadata=row.metadata,
        created_at=row.created_at,
    )


def _change(row: AiStudioChangeRow) -> AiStudioChangeResponse:
    return AiStudioChangeResponse(
        id=row.id,
        session_id=row.session_id,
        task_id=row.task_id,
        composition_id=row.composition_id,
        operation=row.operation,
        affected_component_ids=row.affected_component_ids,
        previous_state=row.previous_state,
        new_state=row.new_state,
        status=AiStudioChangeStatus(row.status),
        created_at=row.created_at,
    )


def _usage_call(row: AiStudioUsageRow) -> AiStudioUsageCallResponse:
    return AiStudioUsageCallResponse(
        id=row.id,
        kind=row.kind,
        provider=row.provider,
        model=row.model,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cost=row.cost,
        latency_ms=row.latency_ms,
        created_at=row.created_at,
    )


def _composition_id(request: AiStudioStartRequest) -> str | None:
    composition = request.composition
    if not isinstance(composition, dict):
        return None
    project = composition.get("project")
    if isinstance(project, dict) and isinstance(project.get("id"), str):
        return project["id"]
    return None


def _title(prompt: str) -> str:
    compact = " ".join(prompt.split())
    return compact[:80] or "AI Visualizer"


def _plan_capabilities(request: AiStudioStartRequest) -> dict[str, Any] | None:
    """Only plan against a real capability digest with native node kinds."""
    capabilities = request.capabilities
    if not isinstance(capabilities, dict):
        return None
    nodes = capabilities.get("nodeTypes")
    if not isinstance(nodes, list) or not nodes:
        return None
    return capabilities


def _text_gateway():
    from platform_api.ai.studio.orchestrator import default_text_gateway

    return default_text_gateway()


def _image_gateway():
    from platform_api.dependencies import get_image_provider_gateway

    return get_image_provider_gateway()


def _vision_gateway():
    from platform_api.dependencies import get_vision_provider_gateway

    return get_vision_provider_gateway()


def _studio_billing(user_id: UUID, task_id: UUID):
    from platform_api.ai.studio.billing import StudioBilling
    from platform_api.dependencies import get_credit_pricing_service, get_credit_service

    return StudioBilling(
        credit_service=get_credit_service(),
        pricing_service=get_credit_pricing_service(),
        user_id=user_id,
        task_id=task_id,
    )


def _studio_routing():
    from platform_api.ai.studio.routing import StudioRouting
    from platform_api.dependencies import get_ai_routing_service

    return StudioRouting(get_ai_routing_service())


def _asset_storage_root() -> str:
    from platform_api.config import get_settings

    return get_settings().ai_studio_asset_storage_path


async def _start(
    mode: AiStudioMode,
    request: AiStudioStartRequest,
    ctx: AuthContext,
    repo: AiStudioRepository,
) -> AiStudioStartResponse:
    user_id = _user_id(ctx)
    composition_id = _composition_id(request)
    limits = get_studio_limits()
    enforce_payload_limits(
        capabilities=request.capabilities,
        composition=request.composition,
        limits=limits,
    )

    if (
        request.capabilities
        and request.registry_version
        and isinstance(request.capabilities, dict)
    ):
        editor_version = request.capabilities.get("editorVersion")
        await repo.record_capability_version(
            registry_version=request.registry_version,
            editor_version=editor_version if isinstance(editor_version, str) else "unknown",
            registry_data=request.capabilities,
        )

    manager = get_ai_studio_task_manager()
    capabilities = _plan_capabilities(request)
    if capabilities is not None:
        active_count = getattr(manager, "active_count", None)
        if active_count is not None and active_count(user_id) >= limits.max_concurrent_tasks:
            raise RateLimitedError(
                "Wait for the current AI build to finish before starting another.",
                details={"limit": limits.max_concurrent_tasks},
            )
        usage_totals = getattr(repo, "usage_totals", None)
        if usage_totals is not None:
            enforce_user_budget(await usage_totals(user_id), limits)

    session = await repo.create_session(
        user_id=user_id,
        composition_id=composition_id,
        title=_title(request.prompt),
        prompt=request.prompt,
    )
    task = await repo.create_task(
        session_id=session.id,
        user_id=user_id,
        task_type=mode.value,
        prompt=request.prompt,
        options=request.options,
        registry_version=request.registry_version,
        status=AiStudioTaskStatus.QUEUED.value,
    )
    await repo.append_event(
        task_id=task.id,
        session_id=session.id,
        user_id=user_id,
        event_type="task.queued",
        payload={"mode": mode.value, "prompt": request.prompt[:500]},
    )
    if capabilities is None:
        manager.start_fake(task, repo, user_id)
    else:
        from platform_api.ai.studio.orchestrator import run_generation_task

        gateway = _text_gateway()
        try:
            image_gateway = _image_gateway()
        except Exception:
            image_gateway = None
        vision_gateway = None
        if request.reference_image:
            try:
                vision_gateway = _vision_gateway()
            except Exception:
                vision_gateway = None
        async def runner(stream):
            billing = _studio_billing(user_id, task.id)
            routing = _studio_routing()
            return await run_generation_task(
                stream,
                task=task,
                composition=request.composition,
                capabilities=capabilities,
                gateway=gateway,
                limits=limits,
                image_gateway=image_gateway,
                asset_storage_root=_asset_storage_root(),
                audio=request.audio,
                reference_image=request.reference_image,
                vision_gateway=vision_gateway,
                performance=request.performance,
                billing=billing,
                routing=routing,
            )

        manager.start(
            task,
            repo,
            user_id,
            runner,
            timeout=limits.task_timeout_seconds,
        )
    return AiStudioStartResponse(session_id=session.id, task_id=task.id)


@router.post("/generate", response_model=AiStudioStartResponse, status_code=202)
async def generate(
    request: AiStudioStartRequest,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioStartResponse:
    return await _start(AiStudioMode.GENERATE, request, ctx, repo)


@router.post("/modify", response_model=AiStudioStartResponse, status_code=202)
async def modify(
    request: AiStudioStartRequest,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioStartResponse:
    return await _start(AiStudioMode.MODIFY, request, ctx, repo)


@router.post("/recreate", response_model=AiStudioStartResponse, status_code=202)
async def recreate(
    request: AiStudioStartRequest,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioStartResponse:
    return await _start(AiStudioMode.RECREATE, request, ctx, repo)


@router.post("/critique", response_model=AiStudioCritiqueResponse)
async def critique(
    request: AiStudioCritiqueRequest,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioCritiqueResponse:
    """Review a rendered frame and return bounded, safe repair suggestions."""
    user_id = _user_id(ctx)
    task = await repo.get_task(request.task_id, user_id)
    if task is None:
        raise NotFoundError(f"AI Studio task '{request.task_id}' was not found.")
    if task.status != AiStudioTaskStatus.SUCCEEDED.value:
        # `task.completed` is emitted just before the status flips to succeeded;
        # accept the event as the source of truth so the client can start the
        # quality review immediately without racing the status update.
        events = await repo.list_events(request.task_id, user_id, limit=500)
        if not any(event.event_type == "task.completed" for event in events):
            raise ConflictError("Only a completed AI Studio build can be reviewed.")

    route = await _studio_routing().vision()
    gateway = _vision_gateway()
    billing = _studio_billing(user_id, request.task_id)
    charge = await billing.charge(
        operation=VISION_OPERATION,
        provider=route.provider,
        model=route.model,
        reason="AI Studio quality review",
    )
    try:
        described = await gateway.describe(
            image_data_url=request.image,
            prompt=build_critique_prompt(request),
            system_prompt=CRITIQUE_SYSTEM_PROMPT,
            provider=route.provider,
            model=route.model,
            temperature=0.1,
            max_tokens=1_200,
            detail="high",
        )
        report = parse_critique_content(described.content, request)
    except Exception:
        if charge is not None:
            await billing.refund(charge, reason="ai_studio_critique_failed")
        raise

    return report.model_copy(
        update={"provider": described.provider, "model": described.model}
    )


@router.get("/tasks/{task_id}", response_model=AiStudioTaskResponse)
async def get_task(
    task_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioTaskResponse:
    task = await repo.get_task(task_id, _user_id(ctx))
    if task is None:
        raise NotFoundError(f"AI Studio task '{task_id}' was not found.")
    return _task(task)


@router.get("/tasks/{task_id}/events")
async def stream_task_events(
    request: Request,
    task_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> StreamingResponse:
    user_id = _user_id(ctx)
    task = await repo.get_task(task_id, user_id)
    if task is None:
        raise NotFoundError(f"AI Studio task '{task_id}' was not found.")

    async def events() -> AsyncIterator[str]:
        last_sequence = 0
        last_heartbeat = time.monotonic()
        while True:
            if await request.is_disconnected():
                break
            rows = await repo.list_events(
                task_id,
                user_id,
                after_sequence=last_sequence,
            )
            for event in rows:
                last_sequence = event.sequence
                payload = json.dumps(
                    event.payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                yield (
                    f"id: {event.sequence}\n"
                    f"event: {event.event_type}\n"
                    f"data: {payload}\n\n"
                )
            current = await repo.get_task(task_id, user_id)
            if current is None:
                break
            if current.status in TERMINAL_STATUSES and not rows:
                break
            now = time.monotonic()
            if now - last_heartbeat >= 10:
                last_heartbeat = now
                yield ": keepalive\n\n"
            await asyncio.sleep(0.2)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/tasks/{task_id}/cancel", response_model=AiStudioCancelResponse)
async def cancel_task(
    task_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioCancelResponse:
    user_id = _user_id(ctx)
    task = await repo.get_task(task_id, user_id)
    if task is None:
        raise NotFoundError(f"AI Studio task '{task_id}' was not found.")
    cancelled = await get_ai_studio_task_manager().cancel(task_id, repo, user_id)
    return AiStudioCancelResponse(cancelled=cancelled)


@router.get("/sessions/{session_id}", response_model=AiStudioSessionDetail)
async def get_session(
    session_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioSessionDetail:
    user_id = _user_id(ctx)
    session = await repo.get_session(session_id, user_id)
    if session is None:
        raise NotFoundError(f"AI Studio session '{session_id}' was not found.")
    tasks = await repo.list_tasks(session_id, user_id)
    base = _session(session)
    return AiStudioSessionDetail(**base.model_dump(), tasks=[_task(row) for row in tasks])


@router.get("/sessions/{session_id}/usage", response_model=AiStudioUsageResponse)
async def get_session_usage(
    session_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioUsageResponse:
    user_id = _user_id(ctx)
    session = await repo.get_session(session_id, user_id)
    if session is None:
        raise NotFoundError(f"AI Studio session '{session_id}' was not found.")
    totals = await repo.usage_totals(user_id, session_id)
    recent = await repo.list_usage(session_id, user_id)
    return AiStudioUsageResponse(
        session_id=session_id,
        calls=totals.calls,
        input_tokens=totals.input_tokens,
        output_tokens=totals.output_tokens,
        cost=round(totals.cost, 6),
        recent=[_usage_call(row) for row in recent],
    )


@router.get("/history/{composition_id}", response_model=list[AiStudioChangeResponse])
async def get_history(
    composition_id: str,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> list[AiStudioChangeResponse]:
    changes = await repo.list_changes(
        user_id=_user_id(ctx),
        composition_id=composition_id,
    )
    return [_change(row) for row in changes]


@router.post(
    "/history/{change_id}/revert",
    response_model=AiStudioRevertResponse,
)
async def revert_change(
    change_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioRevertResponse:
    user_id = _user_id(ctx)
    change = await repo.get_change(change_id, user_id)
    if change is None:
        raise NotFoundError(f"AI Studio change '{change_id}' was not found.")
    if change.status == AiStudioChangeStatus.REVERTED.value:
        raise ConflictError("This AI change was already reverted.")
    previous = change.previous_state
    previous = previous if isinstance(previous, dict) else {}
    commands = previous.get("commands")
    if not isinstance(commands, list) or not commands:
        reason = previous.get("unsupported")
        raise ConflictError(
            reason
            if isinstance(reason, str) and reason
            else "This AI change cannot be reverted as a compensating edit."
        )
    await repo.mark_change_reverted(change_id, user_id)
    return AiStudioRevertResponse(
        change_id=change_id,
        composition_id=change.composition_id,
        label=f"Revert {change.operation}",
        commands=[command for command in commands if isinstance(command, dict)],
    )


@router.get("/assets/{asset_id}", response_model=AiStudioAssetResponse)
async def get_asset(
    asset_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> AiStudioAssetResponse:
    asset = await repo.get_asset(asset_id, _user_id(ctx))
    if asset is None:
        raise NotFoundError(f"AI Studio asset '{asset_id}' was not found.")
    return _asset(asset)


@router.get("/assets/{asset_id}/content")
async def get_asset_content(
    asset_id: UUID,
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> Response:
    asset = await repo.get_asset(asset_id, _user_id(ctx))
    if asset is None:
        raise NotFoundError(f"AI Studio asset '{asset_id}' was not found.")
    if not asset.storage_reference:
        raise NotFoundError(
            f"AI Studio asset '{asset_id}' has no stored bytes."
        )
    try:
        data = read_asset_bytes(_asset_storage_root(), asset.storage_reference)
    except ExternalServiceError as error:
        raise NotFoundError(
            f"AI Studio asset '{asset_id}' is no longer available."
        ) from error
    return Response(
        content=data,
        media_type=mime_for_reference(asset.storage_reference),
        headers={
            "Cache-Control": "private, max-age=3600",
            "Content-Length": str(len(data)),
            "X-Content-Type-Options": "nosniff",
        },
    )


@capabilities_router.get(
    "/capabilities",
    response_model=EditorCapabilityVersionResponse,
)
async def get_editor_capabilities(
    ctx: CurrentUserDep,
    repo: RepoDep,
) -> EditorCapabilityVersionResponse:
    _ = ctx
    version = await repo.get_latest_capability_version()
    if version is None:
        raise NotFoundError("No editor capability registry has been published yet.")
    return EditorCapabilityVersionResponse(
        registry_version=version.registry_version,
        editor_version=version.editor_version,
        registry_data=version.registry_data,
        created_at=version.created_at,
    )
