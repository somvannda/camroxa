"""AI Studio orchestrator: real agents stream native editor stages.

The flow is: understand the prompt -> design against the live capability digest
-> validate/repair -> stream each stage's native commands. The editor applies a
stage as soon as `stage.commands` arrives, which is what makes the preview live.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from platform_api.ai.studio.agents.prompt import (
    TextGatewayProtocol,
    understand_prompt,
)
from platform_api.ai.studio.agents.reference import (
    ReferenceAnalysis,
    analysis_to_context,
    analyze_reference,
    approximation_notes,
)
from platform_api.ai.studio.assets import (
    mime_for_reference,
    read_asset_bytes,
    save_asset_bytes,
    trim_transparent_asset,
)
from platform_api.ai.studio.billing import (
    IMAGE_OPERATION,
    VISION_OPERATION,
    BillingTextGateway,
    StudioBilling,
)
from platform_api.ai.studio.dedupe import build_dedupe_key, generate_with_retry
from platform_api.ai.studio.limits import StudioLimits, get_studio_limits
from platform_api.ai.studio.models import (
    AiStudioMode,
    AiStudioPlan,
    AiStudioTaskRow,
)
from platform_api.ai.studio.planner import ASSETS_STAGE, topological_order
from platform_api.ai.studio.qa import design_with_qa
from platform_api.ai.studio.templates import retrieve_template, template_context
from platform_api.ai.studio.tasks import TaskStream
from platform_api.ai.studio.transparency import (
    adjust_prompt_for_transparency,
    request_transparency,
)
from platform_api.ai.studio.routing import (
    RoutedTextGateway,
    RoutedVisionGateway,
    StudioRouting,
)
from platform_api.ai.studio.usage import UsageRecord, UsageTrackingGateway
from platform_api.ai.registry import resolve_vision_model
from platform_api.ai.types import (
    DEFAULT_PROVIDER,
    DEFAULT_SUB_MODEL,
    ServiceType,
)
from platform_api.exceptions import ExternalServiceError, QuotaExceededError
from platform_api.services.credit_units import units_to_credits
from platform_api.services.model_cost_estimates import estimate_cost_usd


def default_text_gateway() -> TextGatewayProtocol:
    """Resolve the shared provider gateway (kept lazy for import cost)."""
    from platform_api.dependencies import get_text_provider_gateway

    return get_text_provider_gateway()


def _plan_payload(
    plan: AiStudioPlan,
    *,
    order: list[str],
    recreation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stages_by_id = {stage.id: stage for stage in plan.stages}
    return {
        **({"recreation": recreation} if recreation else {}),
        "planId": plan.plan_id,
        "summary": plan.summary,
        "intent": plan.intent.value,
        "registryVersion": plan.registry_version,
        "version": plan.version,
        "assumptions": plan.assumptions,
        "assets": [asset.model_dump(by_alias=True) for asset in plan.assets],
        "affectedComponentIds": plan.affected_component_ids,
        "revertSupported": plan.revert_supported,
        "validation": plan.validation.model_dump(by_alias=True),
        "stages": [
            {
                "id": stage_id,
                "title": stages_by_id[stage_id].title,
                "dependsOn": stages_by_id[stage_id].depends_on,
                "commandCount": len(stages_by_id[stage_id].commands),
            }
            for stage_id in order
        ],
        "fake": False,
    }


def _short(value: Any, limit: int = 120) -> str:
    text = str(value or "")
    return text[:limit]


def _semantic_context(composition: dict[str, Any]) -> dict[str, Any]:
    project = composition.get("project")
    project = project if isinstance(project, dict) else {}
    layers = []
    for layer in list(composition.get("layers") or [])[:24]:
        if not isinstance(layer, dict):
            continue
        layers.append(
            {
                "id": _short(layer.get("id"), 80),
                "name": _short(layer.get("name")),
                "enabled": bool(layer.get("enabled", True)),
                "nodeCount": len(layer.get("nodeIds") or []),
            }
        )
    nodes = []
    for node in list(composition.get("nodes") or [])[:60]:
        if not isinstance(node, dict):
            continue
        nodes.append(
            {
                "id": _short(node.get("id"), 80),
                "kind": _short(node.get("kind"), 40),
                "name": _short(node.get("name")),
                "layerId": _short(node.get("layerId"), 80) or None,
                "start": node.get("start"),
                "duration": node.get("duration"),
            }
        )
    effects = []
    for effect in list(composition.get("effects") or [])[:32]:
        if not isinstance(effect, dict):
            continue
        effects.append(
            {
                "type": _short(effect.get("type"), 60),
                "name": _short(effect.get("name")),
                "enabled": bool(effect.get("enabled", True)),
            }
        )
    automations = []
    for automation in list(composition.get("automations") or [])[:24]:
        if not isinstance(automation, dict):
            continue
        target = automation.get("target")
        target = target if isinstance(target, dict) else {}
        automations.append(
            {
                "type": _short(automation.get("type"), 40),
                "name": _short(automation.get("name")),
                "nodeId": _short(target.get("nodeId"), 80) or None,
                "propertyId": _short(target.get("propertyId"), 80) or None,
            }
        )
    selection = composition.get("selection")
    selection = selection if isinstance(selection, dict) else {}
    audio = composition.get("audio")
    audio = audio if isinstance(audio, dict) else {}
    assets = []
    for asset in list(composition.get("assets") or [])[:12]:
        if not isinstance(asset, dict):
            continue
        assets.append(
            {
                "id": _short(asset.get("id"), 80),
                "name": _short(asset.get("name")),
                "kind": _short(asset.get("kind"), 40),
                "width": asset.get("width"),
                "height": asset.get("height"),
            }
        )
    return {
        "compositionId": _short(project.get("id"), 80) or None,
        "project": {
            key: project.get(key)
            for key in ("width", "height", "fps", "duration", "bpm", "background", "name")
            if project.get(key) is not None
        },
        "layers": layers,
        "nodes": nodes,
        "effects": effects,
        "automations": automations,
        "assets": assets,
        "selection": {
            "nodeId": _short(selection.get("nodeId"), 80) or None,
            "layerId": _short(selection.get("layerId"), 80) or None,
            "nodeName": _short(selection.get("nodeName")),
            "layerName": _short(selection.get("layerName")),
        },
        "audio": {
            "loaded": bool(audio.get("loaded")),
            "name": _short(audio.get("name")),
            "duration": audio.get("duration"),
            "impactMax": audio.get("impactMax"),
        },
        "registryVersion": _short(composition.get("registryVersion"), 120) or None,
    }


def _design_context(composition: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(composition, dict) or not composition:
        return None
    if composition.get("schemaVersion") == 1 and isinstance(
        composition.get("layers"), list
    ):
        return _semantic_context(composition)
    project = composition.get("project")
    if isinstance(project, dict):
        return {
            "compositionId": project.get("id"),
            "project": {
                key: project.get(key)
                for key in ("width", "height", "fps", "duration", "bpm", "background")
                if project.get(key) is not None
            },
        }
    return None


async def _generate_assets(
    stream: TaskStream,
    plan: AiStudioPlan,
    *,
    image_gateway: Any | None,
    storage_root: str | None,
    limits: StudioLimits,
    tracker: UsageTrackingGateway,
    billing: StudioBilling | None = None,
    routing: StudioRouting | None = None,
) -> None:
    """Generate every planned asset before any layer command streams."""
    if not plan.assets:
        return
    if image_gateway is None or not storage_root:
        raise ExternalServiceError(
            "Image generation is not configured for this deployment.",
            is_retryable=False,
        )

    total_bytes = 0
    finder = getattr(stream.repo, "find_reusable_asset", None)
    for asset in plan.assets:
        if routing is not None and not asset.provider:
            image_route = await routing.image()
            provider = image_route.provider
            model = image_route.model
        else:
            provider = asset.provider or DEFAULT_PROVIDER[ServiceType.IMAGE_GENERATION]
            model = asset.model or DEFAULT_SUB_MODEL.get(provider)
        width = asset.width or 1024
        height = asset.height or 1024
        transparency_params, actual_transparent, transparency_status = (
            request_transparency(
                provider=provider,
                model=model,
                requested=asset.transparent,
            )
        )
        generation_prompt = adjust_prompt_for_transparency(
            asset.prompt,
            supported=actual_transparent,
        )
        dedupe_key = build_dedupe_key(
            prompt=generation_prompt,
            negative_prompt=asset.negative_prompt or "",
            width=width,
            height=height,
            provider=provider,
            model=model,
            transparent=actual_transparent,
        )
        metadata = {
            "planAssetId": asset.id,
            "negativePrompt": asset.negative_prompt,
            "aspect": asset.aspect,
            "transparent": actual_transparent,
            "transparentRequested": asset.transparent,
            "transparency": transparency_status,
            "promptAdjusted": generation_prompt != asset.prompt,
            "category": asset.category,
        }

        reusable = (
            await finder(stream.user_id, dedupe_key) if finder is not None else None
        )
        if reusable is not None and reusable.storage_reference:
            row = await stream.repo.create_asset(
                session_id=plan.session_id,
                user_id=stream.user_id,
                asset_type="image",
                name=asset.name,
                prompt=generation_prompt,
                provider=provider,
                model=model,
                width=asset.width,
                height=asset.height,
                status="reused",
                storage_reference=reusable.storage_reference,
                cost=0.0,
                metadata={**metadata, "reusedFrom": str(reusable.id)},
                dedupe_key=dedupe_key,
            )
            asset_id = str(getattr(row, "id", row))
            reference = reusable.storage_reference
            asset_width, asset_height = asset.width, asset.height
            if actual_transparent:
                try:
                    raw = read_asset_bytes(storage_root, reference)
                    trimmed, trimmed_ext, trim_w, trim_h = trim_transparent_asset(
                        raw,
                        Path(reference).suffix or ".png",
                    )
                    if trim_w and trim_h:
                        reference = save_asset_bytes(
                            storage_root,
                            session_id=plan.session_id,
                            asset_id=asset_id,
                            extension=trimmed_ext,
                            data=trimmed,
                        )
                        asset_width, asset_height = trim_w, trim_h
                        await stream.repo.update_asset(
                            getattr(row, "id", None) or asset_id,
                            stream.user_id,
                            storage_reference=reference,
                            metadata={
                                **metadata,
                                "reusedFrom": str(reusable.id),
                                "trimmed": True,
                                "width": trim_w,
                                "height": trim_h,
                            },
                        )
                except Exception:
                    reference = reusable.storage_reference
                    asset_width, asset_height = asset.width, asset.height
            await stream.event(
                "asset.reused",
                {
                    "planAssetId": asset.id,
                    "assetId": asset_id,
                    "name": asset.name,
                    "reusedFrom": str(reusable.id),
                },
            )
            await stream.event(
                "asset.ready",
                {
                    "planAssetId": asset.id,
                    "assetId": asset_id,
                    "sessionId": str(plan.session_id),
                    "name": asset.name,
                    "mime": mime_for_reference(reference),
                    "extension": Path(reference).suffix or ".png",
                    "width": asset_width,
                    "height": asset_height,
                    "cost": 0.0,
                    "reused": True,
                    "transparent": actual_transparent,
                    "transparency": transparency_status,
                    "url": f"/ai/studio/assets/{asset_id}/content",
                },
            )
            continue

        row = await stream.repo.create_asset(
            session_id=plan.session_id,
            user_id=stream.user_id,
            asset_type="image",
            name=asset.name,
            prompt=generation_prompt,
            provider=provider,
            model=model,
            width=asset.width,
            height=asset.height,
            status="generating",
            metadata=metadata,
            dedupe_key=dedupe_key,
        )
        asset_id = str(getattr(row, "id", row))
        await stream.event(
            "asset.generating",
            {"planAssetId": asset.id, "assetId": asset_id, "name": asset.name},
        )
        image_charge = None
        try:
            if billing is not None:
                image_charge = await billing.charge(
                    operation=IMAGE_OPERATION,
                    provider=provider,
                    model=model,
                    reason="AI Studio image",
                )
            started = time.perf_counter()
            generated = await generate_with_retry(
                image_gateway,
                prompt=generation_prompt,
                width=width,
                height=height,
                provider=provider,
                model=model,
                retries=limits.max_asset_retries,
                extra_params=transparency_params,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            if len(generated.data) > limits.max_asset_bytes:
                raise ExternalServiceError(
                    "The generated image exceeded the asset size limit.",
                    is_retryable=False,
                    details={
                        "bytes": len(generated.data),
                        "limit": limits.max_asset_bytes,
                    },
                )
            total_bytes += len(generated.data)
            if total_bytes > limits.max_assets_total_bytes:
                raise ExternalServiceError(
                    "This build exceeded its total asset byte budget.",
                    is_retryable=False,
                    details={
                        "bytes": total_bytes,
                        "limit": limits.max_assets_total_bytes,
                    },
                )
            reference = save_asset_bytes(
                storage_root,
                session_id=plan.session_id,
                asset_id=asset_id,
                extension=generated.extension,
                data=generated.data,
            )
            asset_width, asset_height = asset.width, asset.height
            if actual_transparent:
                trimmed, trimmed_ext, trim_w, trim_h = trim_transparent_asset(
                    generated.data,
                    generated.extension,
                )
                if trim_w and trim_h:
                    reference = save_asset_bytes(
                        storage_root,
                        session_id=plan.session_id,
                        asset_id=asset_id,
                        extension=trimmed_ext,
                        data=trimmed,
                    )
                    asset_width, asset_height = trim_w, trim_h
                    metadata.update(
                        {
                            "trimmed": True,
                            "width": trim_w,
                            "height": trim_h,
                        }
                    )
            cost = (
                estimate_cost_usd(
                    ai_service=provider,
                    sub_model=model or "",
                    operation_type="visualizer_asset",
                )
                or 0.0
            )
            await stream.repo.update_asset(
                getattr(row, "id", None) or asset_id,
                stream.user_id,
                status="ready",
                storage_reference=reference,
                cost=cost,
                metadata=metadata,
            )
            image_usage = UsageRecord(
                provider=provider,
                model=model or "",
                cost=cost,
                latency_ms=latency_ms,
                kind="image",
                metadata={"planAssetId": asset.id},
            )
            tracker.record_external(image_usage)
            await stream.record_usage(image_usage, tracker.totals())
            if tracker.cost > limits.max_task_cost_usd:
                raise QuotaExceededError(
                    "This AI Studio task exceeded its provider cost cap.",
                    details={
                        "limit": limits.max_task_cost_usd,
                        "cost": round(tracker.cost, 6),
                    },
                )
        except Exception as error:
            if billing is not None and image_charge is not None:
                await billing.refund(
                    image_charge,
                    reason="ai_studio_image_failed",
                )
            await stream.repo.update_asset(
                getattr(row, "id", None) or asset_id,
                stream.user_id,
                status="failed",
            )
            await stream.event(
                "asset.failed",
                {
                    "planAssetId": asset.id,
                    "assetId": asset_id,
                    "name": asset.name,
                    "message": str(error),
                },
            )
            if isinstance(error, (ExternalServiceError, QuotaExceededError)):
                raise
            raise ExternalServiceError(
                f"Could not generate '{asset.name}'.",
                is_retryable=False,
                details={"planAssetId": asset.id},
            ) from error

        await stream.event(
            "asset.ready",
            {
                "planAssetId": asset.id,
                "assetId": asset_id,
                "sessionId": str(plan.session_id),
                "name": asset.name,
                "mime": mime_for_reference(reference),
                "extension": Path(reference).suffix or generated.extension,
                "width": asset_width,
                "height": asset_height,
                "cost": cost,
                "transparent": actual_transparent,
                "transparency": transparency_status,
                "url": f"/ai/studio/assets/{asset_id}/content",
            },
        )


def _audio_payload(audio: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(audio, dict):
        return None
    try:
        duration = float(audio.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        impact_max = float(audio.get("impactMax") or 0)
    except (TypeError, ValueError):
        impact_max = 0.0
    return {
        "loaded": bool(audio.get("loaded")),
        "name": str(audio.get("name") or ""),
        "duration": round(max(0.0, duration), 3),
        "impactMax": round(max(0.0, impact_max), 3),
    }


async def _record_change(
    stream: TaskStream,
    plan: AiStudioPlan,
    composition: dict[str, Any] | None,
) -> str | None:
    if not isinstance(composition, dict) or composition.get("schemaVersion") != 1:
        return None
    project = composition.get("project")
    project = project if isinstance(project, dict) else {}
    composition_id = project.get("id")
    if not isinstance(composition_id, str) or not composition_id:
        return None
    recorder = getattr(stream.repo, "record_change", None)
    if recorder is None:
        return None
    task = getattr(stream, "task", None)
    session_id = getattr(task, "session_id", None) or plan.session_id
    task_id = getattr(task, "id", None)
    commands = [
        command
        for stage in plan.stages
        for command in stage.commands
        if isinstance(command, dict)
    ]
    previous_state = (
        {"commands": plan.revert_commands}
        if plan.revert_supported
        else {
            "unsupported": (
                "This change created new components; use the editor's Undo AI "
                "build to remove it."
            )
        }
    )
    row = await recorder(
        session_id=session_id,
        user_id=stream.user_id,
        task_id=task_id,
        composition_id=composition_id,
        operation=plan.intent.value,
        affected_component_ids=plan.affected_component_ids,
        previous_state=previous_state,
        new_state={
            "summary": plan.summary,
            "commandCount": len(commands),
            "commands": commands[:200],
        },
        status="applied",
    )
    return str(getattr(row, "id", "") or "") or None


async def _run_generation_task(
    stream: TaskStream,
    *,
    task: AiStudioTaskRow,
    composition: dict[str, Any] | None,
    capabilities: dict[str, Any],
    gateway: TextGatewayProtocol,
    limits: StudioLimits | None = None,
    image_gateway: Any | None = None,
    asset_storage_root: str | None = None,
    audio: dict[str, Any] | None = None,
    reference_image: str | None = None,
    vision_gateway: Any | None = None,
    performance: dict[str, Any] | None = None,
    billing: StudioBilling | None = None,
    routing: StudioRouting | None = None,
) -> dict[str, Any]:
    """Understand, design and stream a native composition."""
    mode = AiStudioMode(task.task_type)
    options = task.options or {}
    context = _design_context(composition)
    effective_limits = limits or get_studio_limits()

    async def on_record(record: Any) -> None:
        await stream.record_usage(record, tracker.totals())

    tracker = UsageTrackingGateway(
        RoutedTextGateway(
            gateway=gateway,
            routing=routing,
            billing=billing,
        )
        if routing is not None
        else (BillingTextGateway(gateway, billing) if billing is not None else gateway),
        limits=effective_limits,
        on_record=on_record,
    )

    reference_analysis: ReferenceAnalysis | None = None
    reference_notes: list[str] = []
    template_match = None
    routed_vision = routing is not None and vision_gateway is not None
    if routed_vision:
        vision_gateway = RoutedVisionGateway(
            gateway=vision_gateway,
            routing=routing,
            billing=billing,
        )
    if reference_image:
        if vision_gateway is None:
            raise ExternalServiceError(
                "Reference-image recreation is not configured.",
                is_retryable=False,
            )
        await stream.event(
            "stage.started",
            {"stageId": "reference", "title": "Analysing reference"},
        )
        vision_charge = None
        if billing is not None and not routed_vision:
            vision_provider, vision_model = resolve_vision_model(None, None)
            vision_charge = await billing.charge(
                operation=VISION_OPERATION,
                provider=vision_provider,
                model=vision_model,
                reason="AI Studio vision",
            )
        try:
            reference_analysis = await analyze_reference(
                gateway=vision_gateway,
                image_data_url=reference_image,
                prompt=task.prompt,
            )
        except Exception:
            if billing is not None and vision_charge is not None:
                await billing.refund(
                    vision_charge,
                    reason="ai_studio_vision_failed",
                )
            raise
        reference_notes = approximation_notes(reference_analysis)
        context = dict(context or {})
        context["reference"] = analysis_to_context(reference_analysis)
        template_option = str(options.get("template") or "").strip().lower()
        if template_option not in {"none", "off", "disabled"}:
            template_match = retrieve_template(reference_analysis)
            if template_match is not None:
                context["template"] = template_context(template_match)
        await stream.event(
            "stage.completed",
            {
                "stageId": "reference",
                "title": "Analysing reference",
                "detail": f"{len(reference_analysis.layers)} visible layers",
            },
        )

    brief = await understand_prompt(
        prompt=task.prompt,
        options=options,
        gateway=tracker,
        context=context,
    )
    await stream.event(
        "stage.started",
        {"stageId": "understand", "title": "Understanding prompt"},
    )
    await stream.event(
        "stage.completed",
        {
            "stageId": "understand",
            "title": "Understanding prompt",
            "detail": brief.style or brief.subject,
        },
    )

    design, plan = await design_with_qa(
        session_id=task.session_id,
        intent=mode,
        brief=brief,
        capabilities=capabilities,
        gateway=tracker,
        options=options,
        context=context,
        limits=effective_limits,
        audio=audio,
        composition=composition,
        performance=performance,
    )
    if reference_notes:
        plan.assumptions = [*plan.assumptions, *reference_notes]
    if template_match is not None:
        plan.assumptions.append(
            f"Used '{template_match.template.name}' as a starting layout."
        )
    await stream.event(
        "stage.started",
        {"stageId": "design", "title": "Designing composition"},
    )
    await stream.event(
        "stage.completed",
        {
            "stageId": "design",
            "title": "Designing composition",
            "detail": f"{len(design.layers)} layers planned",
        },
    )

    order = topological_order(plan)
    stages_by_id = {stage.id: stage for stage in plan.stages}
    recreation = (
        {
            "approximate": True,
            "summary": reference_analysis.summary,
            "notes": reference_notes,
            "template": (
                template_context(template_match)
                if template_match is not None
                else None
            ),
        }
        if reference_analysis is not None
        else None
    )
    await stream.event(
        "plan.created",
        _plan_payload(plan, order=order, recreation=recreation),
    )

    total = max(1, len(order))
    for index, stage_id in enumerate(order):
        stage = stages_by_id[stage_id]
        await stream.event(
            "stage.started",
            {"stageId": stage.id, "title": stage.title},
        )
        if stage.id == ASSETS_STAGE:
            await _generate_assets(
                stream,
                plan,
                image_gateway=image_gateway,
                storage_root=asset_storage_root,
                limits=effective_limits,
                tracker=tracker,
                billing=billing,
                routing=routing,
            )
        if stage.commands:
            await stream.event(
                "stage.commands",
                {
                    "stageId": stage.id,
                    "title": stage.title,
                    "commands": stage.commands,
                },
            )
        await stream.event(
            "stage.completed",
            {
                "stageId": stage.id,
                "title": stage.title,
                "commandCount": len(stage.commands),
            },
        )
        await stream.progress((index + 1) / total)
        # Yield so a cancel request can interrupt between stages.
        await asyncio.sleep(0)

    errors = [issue for issue in plan.validation.issues if issue.severity == "error"]
    usage = tracker.totals()
    change_id = await _record_change(stream, plan, composition)
    return {
        "summary": f"{plan.summary} ({len(design.layers)} layers)",
        "canUndo": True,
        "planId": plan.plan_id,
        "changeId": change_id,
        "appliedStages": len(order),
        "validation": plan.validation.model_dump(by_alias=True),
        "errors": [issue.model_dump(by_alias=True) for issue in errors],
        "usage": {
            "calls": usage.calls,
            "inputTokens": usage.input_tokens,
            "outputTokens": usage.output_tokens,
            "cost": round(usage.cost, 6),
        },
        "credits": (
            {
                "total": billing.total_credits,
                "displayTotal": units_to_credits(billing.total_credits),
                "calls": billing.call_counts,
            }
            if billing is not None
            else None
        ),
        "audio": _audio_payload(audio),
        "reference": (
            {
                "analyzed": True,
                "summary": reference_analysis.summary,
                "layers": len(reference_analysis.layers),
                "limitations": reference_notes,
            }
            if reference_analysis is not None
            else None
        ),
        "template": (
            template_context(template_match) if template_match is not None else None
        ),
        "fake": False,
    }


async def run_generation_task(stream: TaskStream, **kwargs: Any) -> dict[str, Any]:
    """Run a build and refund every charge if it fails or is cancelled."""
    billing = kwargs.get("billing")
    try:
        return await _run_generation_task(stream, **kwargs)
    except asyncio.CancelledError:
        if isinstance(billing, StudioBilling):
            await billing.refund_all(reason="ai_studio_cancelled")
        raise
    except Exception:
        if isinstance(billing, StudioBilling):
            await billing.refund_all(reason="ai_studio_failed")
        raise
