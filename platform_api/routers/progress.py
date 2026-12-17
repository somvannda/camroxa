"""Progress/workflow aggregate endpoint for authenticated users."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from platform_api.dependencies import get_db_pool
from platform_api.middleware.auth import AuthContext, get_current_user
from platform_api.models.schemas import ProgressListResponse, ProgressRow, ProgressRowMeta
from platform_api.services.batch_service import BatchService
from platform_api.services.channel_asset_service import (
    compute_long_ready,
    compute_reel_ready,
    overlay_live_channel_asset_paths,
)
from platform_api.services.run_directory_planner import resolve_channel_run_dir
from platform_api.services.video_run_inspection import (
    build_video_run_presentation,
    inspect_video_run_directory,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["progress"])

# A row only refreshes its upload state when Progress is polled, so the
# expiry sweep has to run here too — otherwise a job whose upload link died
# keeps the row at "Uploading" indefinitely (12 such rows were live in
# production). At most once a minute per process.
_PUBLISH_EXPIRY_SWEEP_SECONDS = 60
_publish_expiry_sweep_at = 0.0


async def _sweep_expired_publish_uploads() -> None:
    global _publish_expiry_sweep_at
    now = time.time()
    if now - _publish_expiry_sweep_at < _PUBLISH_EXPIRY_SWEEP_SECONDS:
        return
    _publish_expiry_sweep_at = now
    try:
        from platform_api.dependencies import get_publish_repo

        expired = await get_publish_repo().expire_pending_uploads()
        if expired:
            logger.info("Marked %s publish job(s) failed after upload-URL expiry.", expired)
        try:
            from platform_api.dependencies import get_publish_service

            await get_publish_service().reconcile_refunds()
        except Exception:
            logger.warning("Publish refund reconciliation failed.", exc_info=True)
    except Exception:
        logger.warning("Progress publish expiry sweep failed.", exc_info=True)



async def _get_batch_service() -> BatchService:
    raise NotImplementedError(
        "BatchService dependency not configured. Wire via app.dependency_overrides."
    )


BatchServiceDep = Annotated[BatchService, Depends(_get_batch_service)]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(timezone.utc).strftime("%H:%M:%S UTC")


def _coerce_date_value(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date()
    return None


def _batch_run_from_date(batch: dict[str, Any]) -> date:
    planned = _coerce_date_value(batch.get("planned_from_date"))
    if planned is not None:
        return planned
    created = batch.get("created_at")
    if isinstance(created, datetime):
        return created.astimezone(timezone.utc).date()
    return _utc_now().date()


def _batch_run_to_date(batch: dict[str, Any]) -> date:
    planned = _coerce_date_value(batch.get("planned_to_date"))
    if planned is not None:
        return planned
    return _batch_run_from_date(batch)


def _format_batch_run_date(batch: dict[str, Any]) -> str:
    run_from = _batch_run_from_date(batch)
    run_to = _batch_run_to_date(batch)
    if run_from == run_to:
        return run_from.strftime("%Y-%m-%d")
    return f"{run_from.strftime('%Y-%m-%d')} → {run_to.strftime('%Y-%m-%d')}"


def _batch_run_end_expr(*, use_planned_dates: bool) -> str:
    if use_planned_dates:
        return (
            "COALESCE(b.planned_to_date, b.planned_from_date, "
            "(b.created_at AT TIME ZONE 'UTC')::date)"
        )
    return "(b.created_at AT TIME ZONE 'UTC')::date"


def _batch_run_start_expr(*, use_planned_dates: bool) -> str:
    if use_planned_dates:
        return "COALESCE(b.planned_from_date, (b.created_at AT TIME ZONE 'UTC')::date)"
    return "(b.created_at AT TIME ZONE 'UTC')::date"


def _is_schema_drift_error(error: Exception) -> bool:
    message = str(error).lower()
    return "does not exist" in message and (
        "planned_from_date" in message or "planned_to_date" in message
    )


def _coerce_uuid_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item]
    return [str(value)]


def _is_terminal_progress_stage(stage: str) -> bool:
    normalized = str(stage or "").strip().lower()
    return normalized in {"youtube", "done", "completed", "error"}


def _is_synthetic_asset_path(path: str | None) -> bool:
    """Admin board may inject server:// placeholders; those are not exportable files."""
    return str(path or "").strip().lower().startswith("server://")


def _image_jobs_complete(*, bg_ready: int, bg_total: int) -> bool:
    """True when every background image job has succeeded."""
    return int(bg_total or 0) > 0 and int(bg_ready or 0) >= int(bg_total or 0)


def _export_assets_verified(
    *,
    long_ready: bool,
    reel_ready: bool,
    paths: tuple[str | None, ...],
) -> bool:
    """True only when a real background file is known — never from job success alone."""
    if not (long_ready or reel_ready):
        return False
    return any(bool(path) and not _is_synthetic_asset_path(path) for path in paths)


_YOUTUBE_PENDING_STATUSES = frozenset(
    {
        "pending",
        "pending_upload",
        "pending_payment",
        "uploading",
        "running",
        "queued",
        "processing",
    }
)
_YOUTUBE_FAILED_STATUSES = frozenset({"failed", "cancelled", "refunded", "error"})


def _empty_youtube_group() -> dict[str, Any]:
    return {
        "success": 0,
        "pending": 0,
        "failed": 0,
        "latest_status": "",
        "youtube_url": None,
        "created_at": None,
        "updated_at": None,
    }


def _finalize_youtube_group(group: dict[str, Any]) -> None:
    """Collapse one upload slot to its newest attempt.

    Each row owns a single merged upload, so the newest job decides the state.
    Counting every historical attempt made a late quota failure look published
    (the earlier success won) and a single success mark the whole batch done.
    """
    latest = str(group.get("latest_status") or "").strip().lower()
    group["success"] = 1 if latest == "success" else 0
    group["pending"] = 1 if latest in _YOUTUBE_PENDING_STATUSES else 0
    group["failed"] = 1 if latest in _YOUTUBE_FAILED_STATUSES else 0
    if latest != "success":
        # A stale URL from an older attempt must not read as "Published".
        group["youtube_url"] = None


def _progress_batch_fetch_limit(*, limit: int, active_only: bool) -> int:
    """How many batches to load before OK/ALT expansion and row slicing."""
    resolved = max(1, int(limit))
    if active_only:
        # Need headroom so active_only → limit can still fill N active rows.
        return 100
    return min(100, max(resolved * 2, resolved))


def _normalize_image_state(group: dict[str, Any]) -> str:
    total = int(group.get("total", 0) or 0)
    ready = int(group.get("ready", 0) or 0)
    failed = int(group.get("failed", 0) or 0)
    latest = str(group.get("latest_status", "") or "").upper()

    if total > 0 and ready >= total:
        return "READY"
    if failed > 0:
        return "FAILED"
    if latest in {"PENDING", "RUNNING", "PROCESSING"}:
        return "PENDING"
    return "PENDING"


def _batch_album_for_role(batch: dict[str, Any], role: str) -> str | None:
    role_key = str(role or "").strip().upper()
    if role_key == "ALT":
        # Never fall back to Primary album — empty Secondary must stay empty/distinct.
        album = batch.get("alt_album")
    else:
        album = batch.get("ok_album") or batch.get("album")
    text = str(album or "").strip()
    return text or None


def _build_row(
    *,
    batch: dict[str, Any],
    role: str,
    profile_id: str,
    profile_name: str,
    song_stats: dict[str, Any],
    suno_stats: dict[str, Any],
    image_groups: dict[tuple[str, str, str], dict[str, Any]],
    channel_assets: dict[tuple[str, str, str], dict[str, Any]],
    youtube_groups: dict[tuple[str, str, str], dict[str, Any]],
    youtube_batch_groups: dict[str, dict[str, Any]],
    youtube_legacy_batches: frozenset[str] = frozenset(),
) -> ProgressRow:
    batch_id = str(batch["id"])
    key = (batch_id, profile_id, role)
    image_group = image_groups.get(key, {})
    bg_group = image_group.get("background", {})
    th_group = image_group.get("thumbnail", {})
    bg_ready = int(bg_group.get("ready", 0) or 0)
    bg_total = int(bg_group.get("total", 0) or 0)
    th_ready = int(th_group.get("ready", 0) or 0)
    th_total = int(th_group.get("total", 0) or 0)
    bg_status = _normalize_image_state(bg_group)
    th_status = _normalize_image_state(th_group)
    asset_group = channel_assets.get(key, {})
    background_16x9_path = asset_group.get("background_16x9_path")
    background_9x16_path = asset_group.get("background_9x16_path")
    thumbnail_16x9_path = asset_group.get("thumbnail_16x9_path")
    thumbnail_9x16_path = asset_group.get("thumbnail_9x16_path")
    long_ready = bool(asset_group.get("long_ready", False))
    reel_ready = bool(asset_group.get("reel_ready", False))
    source_mode = asset_group.get("source_mode")
    resolved_run_dir = resolve_channel_run_dir(
        role=role,
        ok_run_dir=str(batch.get("ok_run_dir") or ""),
        alt_run_dir=str(batch.get("alt_run_dir") or ""),
        alt_profile_folder=str(batch.get("alt_profile_folder") or ""),
        alt_profile_name=str(batch.get("alt_profile_name") or ""),
    )
    persisted_run_dir = str(asset_group.get("run_dir") or "").strip() or None
    row_run_dir = persisted_run_dir or resolved_run_dir

    expected = int(batch.get("song_count", 0) or 0)
    # A terminal channel must NOT make the album look complete: keep `expected`
    # at the full song count so the video pipeline waits for a real resolution
    # (recovery or regeneration) instead of exporting at 14/15.
    # Retries can add extra suno_tasks rows per song; the stats query already
    # counts DISTINCT songs, but clamp here too so Music can never render e.g.
    # 16/15 if a stray task points at a song outside this batch.
    cap = max(1, expected)
    unavailable = min(
        int(suno_stats.get("unavailable_ok" if role == "OK" else "unavailable_alt", 0) or 0),
        cap,
    )
    saved = min(
        int(suno_stats.get("downloaded_ok" if role == "OK" else "downloaded_alt", 0) or 0),
        cap,
    )
    download_ready = min(
        int(suno_stats.get("ready_ok" if role == "OK" else "ready_alt", 0) or 0),
        cap,
    )
    download_pending = max(0, download_ready - saved)
    song_failed = int(song_stats.get("draft_failed", 0) or 0) + int(song_stats.get("suno_failed", 0) or 0)
    music_pending = min(int(suno_stats.get("pending", 0) or 0), cap)
    youtube = youtube_groups.get(key)
    if youtube is None and batch_id in youtube_legacy_batches:
        # Only pre-slot upload rows (no profile/role) may fall back to the batch
        # aggregate. A sibling channel's upload must never publish this row.
        youtube = youtube_batch_groups.get(batch_id)
    youtube = youtube or {}
    youtube_success = int(youtube.get("success", 0) or 0)
    youtube_pending = int(youtube.get("pending", 0) or 0)
    youtube_failed = int(youtube.get("failed", 0) or 0)
    youtube_status = str(youtube.get("latest_status", "") or "").upper()
    youtube_url = youtube.get("youtube_url")

    # Generation complete: jobs succeeded (API host cannot see desktop PNGs).
    # Export-ready: a real background file is verified on this host. Do not mix
    # the two — fake/unverified paths must not start desktop export.
    image_generation_complete = _image_jobs_complete(
        bg_ready=bg_ready,
        bg_total=bg_total,
    ) or bool(long_ready or reel_ready)
    export_assets_ready = _export_assets_verified(
        long_ready=long_ready,
        reel_ready=reel_ready,
        paths=(
            background_16x9_path,
            background_9x16_path,
            thumbnail_16x9_path,
            thumbnail_9x16_path,
        ),
    )

    stage = "Music"
    status = "Waiting"
    notes = "Waiting for music generation."
    pipeline_complete = bool(asset_group.get("pipeline_complete"))

    if str(batch.get("status", "")).lower() == "failed" or song_failed > 0 or bg_status == "FAILED" or th_status == "FAILED":
        stage = "Error"
        status = "Failed"
        notes = "One or more generation steps failed. Right-click this row for recovery actions."
    elif youtube_success > 0 or youtube_url:
        # Publishing is the delivery step, not a second pipeline stage: keep
        # the row at Completed and let the YouTube column say Published.
        stage = "Completed"
        status = "Completed"
        notes = "Published to YouTube."
    elif pipeline_complete:
        stage = "Completed"
        status = "Completed"
        if youtube_failed > 0 or youtube_status.lower() in _YOUTUBE_FAILED_STATUSES:
            notes = (
                "Media pipeline completed. The YouTube upload failed — "
                "right-click → Upload to YouTube to retry (the hosted copy is reused)."
            )
        else:
            notes = (
                "Desktop pipeline completed. Local run-folder files may have been moved or archived."
            )
    elif youtube_pending > 0 or youtube_status in {"PENDING", "RUNNING", "PROCESSING"}:
        stage = "YouTube"
        if youtube_status == "PENDING":
            status = "Queued"
            notes = "YouTube upload is queued and waiting for the upload worker."
        else:
            status = "Uploading"
            notes = "YouTube upload is in progress."
    elif youtube_status == "BLOCKED":
        stage = "YouTube"
        status = "Blocked"
        notes = "YouTube upload is blocked until this profile is connected and credentials are valid."
    elif youtube_failed > 0 or youtube_status.lower() in _YOUTUBE_FAILED_STATUSES:
        stage = "YouTube"
        status = "Failed"
        notes = (
            "YouTube upload failed — retry it from Progress "
            "(daily quota failures clear at midnight Pacific)."
        )
    elif saved < max(1, expected):
        stage = "Music"
        if download_pending > 0:
            status = "Downloading"
            notes = "Suno finished and the desktop app is downloading channel MP3 files."
        elif download_ready > saved:
            status = "Preparing"
            notes = "Suno audio is available and waiting for desktop download."
        elif music_pending > 0:
            status = "Generating"
            notes = "Music generation is still in progress."
        else:
            status = "Waiting"
            notes = "Waiting for music generation."
    elif not image_generation_complete:
        stage = "Image"
        status = "Rendering" if (bg_total > 0 or th_total > 0) else "Queued"
        notes = "Background generation is still in progress (needed before video export)."
    else:
        stage = "Converter"
        status = "Queued"
        notes = (
            "Waiting for desktop video export and merge."
            if export_assets_ready
            else "Background generation succeeded. Waiting for desktop image files before video export."
        )

    assets_ready = export_assets_ready
    if stage in {"Completed", "Done", "YouTube"}:
        # A published video (Done) or an upload in flight (YouTube) can only
        # exist after a merged file, so export and merge are complete even
        # though the API host cannot list the desktop run folder. Reporting
        # "Waiting for image assets" here made finished rows read "Not started".
        converter_text = "Completed"
        merge_text = "Completed"
    elif image_generation_complete and not _is_terminal_progress_stage(stage):
        inspection = inspect_video_run_directory(row_run_dir) if row_run_dir else None
        video_presentation = build_video_run_presentation(
            inspection=inspection,
            expected=expected,
            assets_ready=assets_ready,
        )
        converter_text = video_presentation.converter
        merge_text = video_presentation.merge
        # Only promote Converter → Merger/Completed when this host actually saw MP4s.
        if (
            video_presentation.stage
            and stage.lower() == "converter"
            and inspection is not None
        ):
            stage = video_presentation.stage
            status = video_presentation.status or status
            notes = video_presentation.notes or notes
    elif assets_ready:
        converter_text = (
            f"Long {'Ready' if long_ready else 'Missing'} · "
            f"Reel {'Ready' if reel_ready else 'Missing'}"
        )
        merge_text = "Waiting for branch exports"
    else:
        converter_text = "Waiting for image assets"
        merge_text = "—"
    if youtube_success > 0:
        youtube_text = "Ready"
    elif youtube_status == "BLOCKED":
        youtube_text = "Blocked"
    elif youtube_status == "PENDING":
        youtube_text = "Queued"
    elif youtube_pending > 0 or youtube_status in {"RUNNING", "PROCESSING"}:
        youtube_text = "Uploading"
    elif youtube_failed > 0 or youtube_status.lower() in _YOUTUBE_FAILED_STATUSES:
        youtube_text = "Failed"
    else:
        youtube_text = "—"

    latest_image_started = min(
        [value for value in [bg_group.get("first_created_at"), th_group.get("first_created_at")] if value is not None],
        default=None,
    )
    latest_image_updated = max(
        [value for value in [bg_group.get("latest_updated_at"), th_group.get("latest_updated_at")] if value is not None],
        default=None,
    )
    activity_candidates = [
        value
        for value in [
            song_stats.get("music_updated_at"),
            suno_stats.get("music_updated_at"),
            latest_image_updated,
            youtube.get("updated_at"),
        ]
        if value is not None
    ]
    # Exclude batch.updated_at for terminal stages so desktop sync heartbeats
    # do not keep moving the Update column after the pipeline finished.
    if stage == "Done" and youtube.get("updated_at") is not None:
        updated_at = youtube.get("updated_at")
    elif stage in {"Done", "Completed", "Error"}:
        if stage == "Completed" and asset_group.get("pipeline_completed_at") is not None:
            updated_at = asset_group.get("pipeline_completed_at")
        else:
            updated_at = max(
                activity_candidates,
                default=batch.get("updated_at") or _utc_now(),
            )
    else:
        updated_at = max(
            [value for value in [*activity_candidates, batch.get("updated_at")] if value is not None],
            default=batch.get("updated_at") or _utc_now(),
        )

    if unavailable > 0:
        notes = (
            f"{notes} {unavailable} track(s) unavailable "
            "(Suno audio expired with no backup)."
        ).strip()

    return ProgressRow(
        batch=batch_id[-24:] if len(batch_id) > 24 else batch_id,
        run_date=_format_batch_run_date(batch),
        channel=profile_name,
        album=_batch_album_for_role(batch, role),
        status=status,
        music=f"{saved}/{max(1, expected)}",
        image=f"BG {bg_ready}/{max(bg_total, 1)} {bg_status} · TH {th_ready}/{max(th_total, 1)} {th_status}",
        converter=converter_text,
        merge=merge_text,
        youtube=youtube_text,
        stage=stage,
        notes=notes,
        updated=_iso_time(updated_at),
        meta=ProgressRowMeta(
            batch_id=batch_id,
            profile_id=profile_id,
            role=role,
            run_dir=row_run_dir,
            source_mode=str(source_mode) if source_mode else None,
            background_16x9_path=str(background_16x9_path) if background_16x9_path else None,
            background_9x16_path=str(background_9x16_path) if background_9x16_path else None,
            thumbnail_16x9_path=str(thumbnail_16x9_path) if thumbnail_16x9_path else None,
            thumbnail_9x16_path=str(thumbnail_9x16_path) if thumbnail_9x16_path else None,
            long_ready=long_ready,
            reel_ready=reel_ready,
            pipeline_complete=pipeline_complete,
            auto_upload_youtube=(
                None
                if batch.get("auto_upload_youtube") is None
                else bool(batch.get("auto_upload_youtube"))
            ),
            expected=expected,
            saved=saved,
            download_ready=download_ready,
            download_pending=download_pending,
            bg_ready=bg_ready,
            bg_total=bg_total,
            th_ready=th_ready,
            th_total=th_total,
            bg_status=bg_status,
            th_status=th_status,
            youtube_status=youtube_status,
            youtube_url=str(youtube_url) if youtube_url else None,
            youtube_success=youtube_success,
            youtube_pending=youtube_pending,
            youtube_failed=youtube_failed,
            music_started_at=song_stats.get("music_started_at"),
            music_updated_at=suno_stats.get("music_updated_at") or song_stats.get("music_updated_at"),
            image_started_at=latest_image_started,
            image_updated_at=latest_image_updated,
            youtube_created_at=youtube.get("created_at"),
            youtube_updated_at=youtube.get("updated_at"),
            updated_at=updated_at,
            draft_failed_song_ids=_coerce_uuid_list(song_stats.get("draft_failed_song_ids")),
            suno_failed_song_ids=_coerce_uuid_list(song_stats.get("suno_failed_song_ids")),
            lost_song_ids=_coerce_uuid_list(song_stats.get("lost_song_ids")),
        ),
    )


@router.get("/progress", response_model=ProgressListResponse)
async def list_progress_rows(
    ctx: AuthContext = Depends(get_current_user),
    limit: int = Query(default=25, ge=1, le=100),
    active_only: bool = Query(default=False),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
) -> ProgressListResponse:
    """Return aggregated progress rows for the authenticated user."""
    user_id = UUID(ctx.user_id)
    pool = get_db_pool()
    await _sweep_expired_publish_uploads()

    if from_date and to_date and from_date > to_date:
        from_date, to_date = to_date, from_date

    # Over-fetch batches so OK+ALT expansion (and active_only) can still fill `limit` rows.
    # Active-only filters before the row slice — use the full batch cap so "limit=10
    # active" means up to 10 active rows, not 10 mixed rows with Done dropped afterward.
    batch_fetch_limit = _progress_batch_fetch_limit(limit=limit, active_only=active_only)

    async def _fetch_batches(*, planned_dates: bool) -> list[Any]:
        end_expr = _batch_run_end_expr(use_planned_dates=planned_dates)
        start_expr = _batch_run_start_expr(use_planned_dates=planned_dates)
        local_where = ["b.user_id = $1"]
        local_params: list[Any] = [user_id]
        if from_date:
            local_params.append(from_date)
            local_where.append(f"{end_expr} >= ${len(local_params)}")
        if to_date:
            local_params.append(to_date)
            local_where.append(f"{start_expr} <= ${len(local_params)}")
        local_params.append(batch_fetch_limit)
        planned_select = (
            "b.planned_from_date,\n                b.planned_to_date,"
            if planned_dates
            else "NULL::date AS planned_from_date,\n                NULL::date AS planned_to_date,"
        )
        order_by = (
            "COALESCE(b.planned_from_date, (b.created_at AT TIME ZONE 'UTC')::date) DESC, b.created_at DESC"
            if planned_dates
            else "(b.created_at AT TIME ZONE 'UTC')::date DESC, b.created_at DESC"
        )
        return await pool.fetch(
            f"""
        SELECT
            b.id,
            b.song_count,
            b.status,
            {planned_select}
            b.created_at,
            b.updated_at,
            b.ok_run_dir,
            b.alt_run_dir,
            b.ok_album,
            b.alt_album,
            b.auto_upload_youtube,
            b.ok_profile_id,
            b.alt_profile_id,
            okp.name AS ok_profile_name,
            okp.folder_name AS ok_profile_folder,
            altp.name AS alt_profile_name,
            altp.folder_name AS alt_profile_folder
        FROM batches b
        LEFT JOIN channel_profiles okp ON okp.id = b.ok_profile_id
        LEFT JOIN channel_profiles altp ON altp.id = b.alt_profile_id
        WHERE {' AND '.join(local_where)}
        ORDER BY {order_by}
        LIMIT ${len(local_params)}
        """,
            *local_params,
        )

    try:
        batch_rows = await _fetch_batches(planned_dates=True)
    except Exception as error:
        if not _is_schema_drift_error(error):
            raise
        batch_rows = await _fetch_batches(planned_dates=False)

    if not batch_rows:
        now = _utc_now()
        return ProgressListResponse(rows=[], summary="No runs found for the selected range.", updated_at=now)

    batch_ids = [row["id"] for row in batch_rows]

    # Only heal missing image-job rows — do not re-run ensure on every poll.
    # Previously this looped ensure_batch_image_jobs for every returned batch and
    # pegged uvicorn workers under desktop/coordinator polling.
    missing_image_job_batches = await pool.fetch(
        """
        SELECT b.id
        FROM UNNEST($1::uuid[]) AS b(id)
        WHERE NOT EXISTS (
            SELECT 1 FROM image_jobs ij WHERE ij.batch_id = b.id LIMIT 1
        )
        """,
        batch_ids,
    )
    if missing_image_job_batches:
        from platform_api.dependencies import get_batch_service

        batch_service = get_batch_service()
        for row in missing_image_job_batches:
            try:
                await batch_service.ensure_batch_image_jobs(
                    user_id=ctx.user_id,
                    batch_id=row["id"],
                )
            except Exception:
                logger.exception(
                    "Failed to ensure image jobs while loading progress for batch %s",
                    row["id"],
                )

    song_stats_rows = await pool.fetch(
        """
        SELECT
            batch_id,
            SUM(CASE WHEN status = 'draft_failed' THEN 1 ELSE 0 END)::int AS draft_failed,
            SUM(CASE WHEN status = 'suno_failed' THEN 1 ELSE 0 END)::int AS suno_failed,
            COALESCE(
                ARRAY_AGG(id) FILTER (WHERE status = 'draft_failed'),
                ARRAY[]::uuid[]
            ) AS draft_failed_song_ids,
            COALESCE(
                ARRAY_AGG(id) FILTER (WHERE status = 'suno_failed'),
                ARRAY[]::uuid[]
            ) AS suno_failed_song_ids,
            MIN(created_at) AS music_started_at,
            MAX(updated_at) AS music_updated_at
        FROM songs
        WHERE user_id = $1 AND batch_id = ANY($2::uuid[])
        GROUP BY batch_id
        """,
        user_id,
        batch_ids,
    )
    song_stats_map = {
        str(row["batch_id"]): {
            "draft_failed": int(row["draft_failed"] or 0),
            "suno_failed": int(row["suno_failed"] or 0),
            "draft_failed_song_ids": row["draft_failed_song_ids"],
            "suno_failed_song_ids": row["suno_failed_song_ids"],
            "music_started_at": row["music_started_at"],
            "music_updated_at": row["music_updated_at"],
        }
        for row in song_stats_rows
    }

    lost_rows = await pool.fetch(
        """
        SELECT batch_id, COALESCE(ARRAY_AGG(song_id), ARRAY[]::uuid[]) AS lost_song_ids
        FROM (
            SELECT s.batch_id, s.id AS song_id,
                   ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY st.created_at DESC) AS rn,
                   (COALESCE(st.download_unavailable_ok, false)
                    OR COALESCE(st.download_unavailable_alt, false)) AS lost
            FROM songs s
            JOIN suno_tasks st ON st.song_id = s.id
            WHERE s.user_id = $1 AND s.batch_id = ANY($2::uuid[])
              AND st.status = 'success'
        ) t
        WHERE rn = 1 AND lost
        GROUP BY batch_id
        """,
        user_id,
        batch_ids,
    )
    for row in lost_rows:
        song_stats_map.setdefault(str(row["batch_id"]), {})["lost_song_ids"] = row[
            "lost_song_ids"
        ]

    album_rows = await pool.fetch(
        """
        SELECT DISTINCT ON (batch_id)
            batch_id,
            album
        FROM songs
        WHERE user_id = $1
          AND batch_id = ANY($2::uuid[])
          AND COALESCE(TRIM(album), '') <> ''
        ORDER BY batch_id, batch_index ASC
        """,
        user_id,
        batch_ids,
    )
    album_map = {str(row["batch_id"]): str(row["album"]).strip() for row in album_rows}

    suno_stats_rows = await pool.fetch(
        """
        SELECT
            batch_id,
            COUNT(*)::int AS total,
            (COUNT(DISTINCT song_id) FILTER (WHERE status = 'success'))::int AS success,
            (COUNT(DISTINCT song_id) FILTER (WHERE status IN ('pending', 'running', 'processing')))::int AS pending,
            (COUNT(DISTINCT song_id) FILTER (WHERE audio_url_ok IS NOT NULL AND NOT COALESCE(download_unavailable_ok, false)))::int AS ready_ok,
            (COUNT(DISTINCT song_id) FILTER (WHERE audio_url_alt IS NOT NULL AND NOT COALESCE(download_unavailable_alt, false)))::int AS ready_alt,
            (COUNT(DISTINCT song_id) FILTER (WHERE COALESCE(download_unavailable_ok, false)))::int AS unavailable_ok,
            (COUNT(DISTINCT song_id) FILTER (WHERE COALESCE(download_unavailable_alt, false)))::int AS unavailable_alt,
            (COUNT(DISTINCT song_id) FILTER (WHERE downloaded_ok))::int AS downloaded_ok,
            (COUNT(DISTINCT song_id) FILTER (WHERE downloaded_alt))::int AS downloaded_alt,
            MAX(updated_at) AS music_updated_at
        FROM suno_tasks
        WHERE user_id = $1 AND batch_id = ANY($2::uuid[])
        GROUP BY batch_id
        """,
        user_id,
        batch_ids,
    )
    suno_stats_map = {
        str(row["batch_id"]): {
            "total": int(row["total"] or 0),
            "success": int(row["success"] or 0),
            "pending": int(row["pending"] or 0),
            "ready_ok": int(row["ready_ok"] or 0),
            "ready_alt": int(row["ready_alt"] or 0),
            "unavailable_ok": int(row["unavailable_ok"] or 0),
            "unavailable_alt": int(row["unavailable_alt"] or 0),
            "downloaded_ok": int(row["downloaded_ok"] or 0),
            "downloaded_alt": int(row["downloaded_alt"] or 0),
            "music_updated_at": row["music_updated_at"],
        }
        for row in suno_stats_rows
    }

    image_rows = await pool.fetch(
        """
        SELECT
            batch_id,
            profile_id,
            channel_role,
            kind,
            status,
            created_at,
            updated_at
        FROM image_jobs
        WHERE user_id = $1
          AND batch_id = ANY($2::uuid[])
          AND profile_id IS NOT NULL
        """,
        user_id,
        batch_ids,
    )
    image_groups: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(dict)
    for row in image_rows:
        batch_id = str(row["batch_id"])
        profile_id = str(row["profile_id"])
        role = str(row["channel_role"] or "").upper() or "OK"
        kind = str(row["kind"] or "").lower()
        group = image_groups[(batch_id, profile_id, role)].setdefault(
            kind,
            {
                "ready": 0,
                "failed": 0,
                "total": 0,
                "latest_status": "",
                "latest_updated_at": None,
                "first_created_at": None,
            },
        )
        group["total"] += 1
        status = str(row["status"] or "").lower()
        if status == "success":
            group["ready"] += 1
        if status == "failed":
            group["failed"] += 1
        if group["first_created_at"] is None or row["created_at"] < group["first_created_at"]:
            group["first_created_at"] = row["created_at"]
        if group["latest_updated_at"] is None or row["updated_at"] >= group["latest_updated_at"]:
            group["latest_updated_at"] = row["updated_at"]
            group["latest_status"] = status

    persisted_asset_groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    try:
        asset_rows = await pool.fetch(
            """
            SELECT
                batch_id,
                profile_id,
                role,
                run_dir,
                source_mode,
                background_16x9_path,
                background_9x16_path,
                thumbnail_16x9_path,
                thumbnail_9x16_path,
                pipeline_complete,
                pipeline_completed_at
            FROM batch_channel_assets
            WHERE user_id = $1
              AND batch_id = ANY($2::uuid[])
            """,
            user_id,
            batch_ids,
        )
        persisted_asset_groups = {
            (
                str(row["batch_id"]),
                str(row["profile_id"]),
                str(row["role"] or "").upper() or "OK",
            ): {
                "run_dir": str(row["run_dir"] or "").strip() or None,
                "source_mode": str(row["source_mode"] or "").strip() or None,
                "background_16x9_path": row["background_16x9_path"],
                "background_9x16_path": row["background_9x16_path"],
                "thumbnail_16x9_path": row["thumbnail_16x9_path"],
                "thumbnail_9x16_path": row["thumbnail_9x16_path"],
                "pipeline_complete": bool(row.get("pipeline_complete", False)),
                "pipeline_completed_at": row.get("pipeline_completed_at"),
            }
            for row in asset_rows
        }
    except Exception:
        persisted_asset_groups = {}
    channel_assets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for batch in batch_rows:
        for role, profile_id in (
            ("OK", batch["ok_profile_id"]),
            ("ALT", batch["alt_profile_id"]),
        ):
            if not profile_id:
                continue
            key = (str(batch["id"]), str(profile_id), role)
            run_dir = resolve_channel_run_dir(
                role=role,
                ok_run_dir=str(batch.get("ok_run_dir") or ""),
                alt_run_dir=str(batch.get("alt_run_dir") or ""),
                alt_profile_folder=str(batch.get("alt_profile_folder") or ""),
                alt_profile_name=str(batch.get("alt_profile_name") or ""),
            ) or ""
            persisted = dict(persisted_asset_groups.get(key, {}))
            # Desktop sync persists verified run-folder asset names; the API host
            # cannot see the desktop disk, so trust those persisted paths while
            # still overlaying live local files when this host can see them.
            merged = overlay_live_channel_asset_paths(run_dir, persisted)
            merged = {
                "run_dir": persisted.get("run_dir") or run_dir or None,
                "source_mode": persisted.get("source_mode"),
                **merged,
            }
            merged["long_ready"] = compute_long_ready(merged)
            merged["reel_ready"] = compute_reel_ready(merged)
            merged["pipeline_complete"] = bool(persisted.get("pipeline_complete", False))
            merged["pipeline_completed_at"] = persisted.get("pipeline_completed_at")
            channel_assets[key] = merged

    youtube_groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    youtube_batch_groups: dict[str, dict[str, Any]] = {}
    try:
        youtube_rows = await pool.fetch(
            """
            SELECT
                COALESCE(y.batch_id, s.batch_id) AS batch_id,
                y.profile_id,
                y.role,
                y.status,
                y.youtube_video_id,
                y.youtube_url,
                y.created_at,
                y.updated_at
            FROM youtube_upload_jobs y
            LEFT JOIN songs s ON s.id = y.song_id
            WHERE y.user_id = $1
              AND COALESCE(y.batch_id, s.batch_id) = ANY($2::uuid[])
            ORDER BY y.created_at ASC
            """,
            user_id,
            batch_ids,
        )
        for row in youtube_rows:
            batch_id = str(row["batch_id"])
            profile_id = str(row["profile_id"] or "").strip()
            role = str(row["role"] or "").strip().upper()
            exact_key = (batch_id, profile_id, role) if profile_id and role else None
            target = (
                youtube_groups.setdefault(exact_key, _empty_youtube_group())
                if exact_key is not None
                else youtube_batch_groups.setdefault(batch_id, _empty_youtube_group())
            )
            status = str(row["status"] or "").lower()
            updated_at = row["updated_at"]
            created_at = row["created_at"]
            # Newest attempt wins for this slot; counts are derived afterwards.
            if target["updated_at"] is None or (
                updated_at is not None and updated_at >= target["updated_at"]
            ):
                target["updated_at"] = updated_at
                target["latest_status"] = status.upper()
                if row["youtube_video_id"]:
                    target["youtube_url"] = (
                        f"https://www.youtube.com/watch?v={row['youtube_video_id']}"
                    )
                elif row["youtube_url"]:
                    target["youtube_url"] = str(row["youtube_url"])
                else:
                    target["youtube_url"] = None
            if created_at is not None and (
                target["created_at"] is None or created_at > target["created_at"]
            ):
                target["created_at"] = created_at
        for group in (*youtube_groups.values(), *youtube_batch_groups.values()):
            _finalize_youtube_group(group)
    except Exception:
        youtube_groups = {}
        youtube_batch_groups = {}

    # Slot-less (legacy) upload rows are a fallback only for batches that have
    # no per-slot rows at all; otherwise a sibling channel's upload could still
    # leak into this row.
    youtube_legacy_batches = frozenset(youtube_batch_groups) - {
        key[0] for key in youtube_groups
    }

    rows: list[ProgressRow] = []
    for batch in batch_rows:
        batch_payload = dict(batch)
        batch_key = str(batch["id"])
        fallback_album = album_map.get(batch_key)
        batch_payload["album"] = fallback_album
        if not batch_payload.get("ok_album"):
            batch_payload["ok_album"] = fallback_album
        # Do not copy Primary/song album onto alt_album — that caused Album 2 duplicates in UI.
        song_stats = song_stats_map.get(batch_key, {})
        suno_stats = suno_stats_map.get(batch_key, {})

        if batch["ok_profile_id"]:
            rows.append(
                _build_row(
                    batch=batch_payload,
                    role="OK",
                    profile_id=str(batch["ok_profile_id"]),
                    profile_name=str(batch["ok_profile_name"] or "Primary Channel"),
                    song_stats=song_stats,
                    suno_stats=suno_stats,
                    image_groups=image_groups,
                    channel_assets=channel_assets,
                    youtube_groups=youtube_groups,
                    youtube_batch_groups=youtube_batch_groups,
                    youtube_legacy_batches=youtube_legacy_batches,
                )
            )

        if batch["alt_profile_id"]:
            rows.append(
                _build_row(
                    batch=batch_payload,
                    role="ALT",
                    profile_id=str(batch["alt_profile_id"]),
                    profile_name=str(batch["alt_profile_name"] or "Secondary Channel"),
                    song_stats=song_stats,
                    suno_stats=suno_stats,
                    image_groups=image_groups,
                    channel_assets=channel_assets,
                    youtube_groups=youtube_groups,
                    youtube_batch_groups=youtube_batch_groups,
                    youtube_legacy_batches=youtube_legacy_batches,
                )
            )

    if active_only:
        rows = [
            row
            for row in rows
            if str(row.stage or "").strip().lower() not in {"done", "completed"}
        ]

    rows.sort(key=lambda row: (row.run_date, row.batch), reverse=True)
    # `limit` is a row count after OK/ALT expansion (and active_only), not batch count.
    rows = rows[:limit]
    now = _utc_now()
    summary = f"{len(rows)} rows loaded · refreshed at {_iso_time(now)}"
    return ProgressListResponse(rows=rows, summary=summary, updated_at=now)


class ProgressLocalSyncItemRequest(BaseModel):
    batch_id: str
    profile_id: str
    role: str = "OK"
    run_dir: str | None = None
    # When true (Change Run Folder), rewrite batches.ok_run_dir / alt_run_dir.
    # Background Progress sync must leave legacy absolute batch paths untouched.
    persist_batch_run_dir: bool = False
    long_ready: bool | None = None
    reel_ready: bool | None = None
    local_mp3_count: int | None = None
    expected: int | None = None
    background_16x9_path: str | None = None
    background_9x16_path: str | None = None
    thumbnail_16x9_path: str | None = None
    thumbnail_9x16_path: str | None = None
    pipeline_complete: bool | None = None


class ProgressLocalSyncRequest(BaseModel):
    items: list[ProgressLocalSyncItemRequest] = Field(default_factory=list)


class ProgressLocalSyncResponse(BaseModel):
    updated: int = 0


@router.post("/progress/sync-local", response_model=ProgressLocalSyncResponse, status_code=200)
async def sync_local_progress(
    request: ProgressLocalSyncRequest,
    service: BatchServiceDep,
    ctx: AuthContext = Depends(get_current_user),
) -> ProgressLocalSyncResponse:
    payload = [item.model_dump(exclude_none=True) for item in request.items]
    updated = await service.sync_local_progress_from_desktop(user_id=ctx.user_id, items=payload)
    return ProgressLocalSyncResponse(updated=updated)
