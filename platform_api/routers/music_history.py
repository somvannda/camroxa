"""Read-only music history endpoint for authenticated users."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from platform_api.dependencies import get_db_pool
from platform_api.middleware.auth import AuthContext, get_current_user
from platform_api.services.batch_service import BatchService
from platform_api.models.schemas import (
    MusicHistoryBatchResponse,
    MusicHistoryListResponse,
    MusicHistorySongResponse,
)
from platform_api.services.run_directory_planner import resolve_history_output_dirs

router = APIRouter(prefix="/music", tags=["music"])

# One reconcile per user at a time; a poll storm must not spawn a task per load.
_RECONCILING_USERS: set[str] = set()


def schedule_history_reconcile(
    batch_service: BatchService, user_id: str, limit: int
) -> bool:
    """Poll in-flight Suno tasks for this user without blocking history.

    Awaiting the reconcile inside the request made every Music page load take
    ~11 s (it polls the provider, then falls back to cached rows). It only
    refreshes rows that the next poll will read, so it belongs in the background.
    """
    if user_id in _RECONCILING_USERS:
        return False
    _RECONCILING_USERS.add(user_id)

    async def run() -> None:
        try:
            await batch_service.reconcile_pending_suno_tasks(user_id=user_id, limit=limit)
        except Exception:
            pass
        finally:
            _RECONCILING_USERS.discard(user_id)

    asyncio.create_task(run(), name=f"history-reconcile:{user_id}")
    return True


def _parse_query_date(value: str | None) -> date | None:
    """Parse yyyy-MM-dd into a date for asyncpg ($n::date bindings)."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


async def _get_batch_service() -> BatchService:
    raise NotImplementedError(
        "BatchService dependency not configured. Wire via app.dependency_overrides."
    )


BatchServiceDep = Annotated[BatchService, Depends(_get_batch_service)]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _row_value(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    return row[key] if key in row else None


def _is_schema_drift_error(error: Exception) -> bool:
    message = str(error).lower()
    return (
        "does not exist" in message
        and (
            "planned_from_date" in message
            or "planned_to_date" in message
            or "output_dir_ok" in message
            or "output_dir_alt" in message
            or "ok_run_dir" in message
            or "alt_run_dir" in message
            or "folder_name" in message
            or "youtube_upload_jobs" in message
            or "error_message" in message
            or "suno_last_sanitize" in message
        )
    )


@router.get("/history", response_model=MusicHistoryListResponse)
async def list_music_history(
    batch_service: BatchServiceDep,
    ctx: AuthContext = Depends(get_current_user),
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    from_date: Annotated[
        str | None,
        Query(description="Inclusive yyyy-MM-dd filter"),
    ] = None,
    to_date: Annotated[
        str | None,
        Query(description="Inclusive yyyy-MM-dd filter"),
    ] = None,
) -> MusicHistoryListResponse:
    """Return recent batch/song history for the authenticated user."""
    user_id = UUID(ctx.user_id)
    pool = get_db_pool()
    filter_from = _parse_query_date(from_date)
    filter_to = _parse_query_date(to_date)

    # Reconcile in-flight Suno tasks so history reflects provider success even when
    # webhooks were rejected or delayed. This runs in the background: awaiting it
    # made every load wait for provider polls (measured 11 s p50).
    schedule_history_reconcile(batch_service, ctx.user_id, max(limit, 25))

    try:
        batch_rows = await pool.fetch(
            """
            SELECT
                b.id,
                b.status,
                b.song_count,
                b.structure_mode,
                b.planned_from_date,
                b.planned_to_date,
                b.created_at,
                b.updated_at,
                b.ok_profile_id,
                b.alt_profile_id,
                b.ok_run_dir,
                b.alt_run_dir,
                b.ok_album,
                b.alt_album,
                b.auto_upload_youtube,
                okp.name AS ok_profile_name,
                okp.folder_name AS ok_profile_folder,
                altp.name AS alt_profile_name,
                altp.folder_name AS alt_profile_folder
            FROM batches b
            LEFT JOIN channel_profiles okp ON okp.id = b.ok_profile_id
            LEFT JOIN channel_profiles altp ON altp.id = b.alt_profile_id
            WHERE b.user_id = $1
              AND (
                -- No date filter → include everything
                ($3::date IS NULL AND $4::date IS NULL)
                OR (
                  -- Strict planned-run window overlaps [from, to]
                  COALESCE(
                    b.planned_to_date,
                    b.planned_from_date,
                    (b.created_at AT TIME ZONE 'UTC')::date
                  ) >= COALESCE($3::date, '0001-01-01'::date)
                  AND COALESCE(
                    b.planned_from_date,
                    (b.created_at AT TIME ZONE 'UTC')::date
                  ) <= COALESCE($4::date, '9999-12-31'::date)
                )
                OR (
                  -- Or batch was created on a day inside the filter
                  (b.created_at AT TIME ZONE 'UTC')::date
                    >= COALESCE($3::date, '0001-01-01'::date)
                  AND (b.created_at AT TIME ZONE 'UTC')::date
                    <= COALESCE($4::date, '9999-12-31'::date)
                )
              )
            ORDER BY b.created_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
            filter_from,
            filter_to,
        )
    except Exception as error:
        if not _is_schema_drift_error(error):
            raise
        batch_rows = await pool.fetch(
            """
            SELECT
                b.id,
                b.status,
                b.song_count,
                b.structure_mode,
                DATE(b.created_at) AS planned_from_date,
                DATE(b.created_at) AS planned_to_date,
                b.created_at,
                b.updated_at,
                b.ok_profile_id,
                b.alt_profile_id,
                NULL::text AS ok_run_dir,
                NULL::text AS alt_run_dir,
                okp.name AS ok_profile_name,
                NULL::text AS ok_profile_folder,
                altp.name AS alt_profile_name,
                NULL::text AS alt_profile_folder
            FROM batches b
            LEFT JOIN channel_profiles okp ON okp.id = b.ok_profile_id
            LEFT JOIN channel_profiles altp ON altp.id = b.alt_profile_id
            WHERE b.user_id = $1
              AND (
                ($3::date IS NULL AND $4::date IS NULL)
                OR (
                  (b.created_at AT TIME ZONE 'UTC')::date
                    >= COALESCE($3::date, '0001-01-01'::date)
                  AND (b.created_at AT TIME ZONE 'UTC')::date
                    <= COALESCE($4::date, '9999-12-31'::date)
                )
              )
            ORDER BY b.created_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
            filter_from,
            filter_to,
        )

    if not batch_rows:
        now = _utc_now()
        return MusicHistoryListResponse(
            batches=[],
            summary="No music history found yet.",
            updated_at=now,
        )

    batch_ids = [row["id"] for row in batch_rows]

    try:
        song_rows = await pool.fetch(
            """
            SELECT
                s.id AS song_id,
                s.batch_id,
                s.batch_index,
                s.title,
                s.album,
                s.lyrics,
                s.description_id,
                d.name AS description_name,
                s.structure_id,
                CASE
                    WHEN b.structure_mode = 'ai_free' THEN 'AI Structure'
                    WHEN b.structure_mode = 'suno' THEN 'Suno Structure'
                    ELSE ms.name
                END AS structure_name,
                s.mood_id,
                mm.name AS mood_name,
                st.output_dir_ok,
                st.output_dir_alt,
                s.status,
                s.created_at,
                s.updated_at,
                s.suno_last_sanitize,
                st.status AS suno_status,
                st.error_message AS suno_error_message,
                COALESCE(st.downloaded_ok, false) AS downloaded_ok,
                COALESCE(st.downloaded_alt, false) AS downloaded_alt,
                y.status AS youtube_status
            FROM songs s
            LEFT JOIN batches b ON b.id = s.batch_id
            LEFT JOIN music_descriptions d ON d.id = s.description_id
            LEFT JOIN music_structures ms ON ms.id = s.structure_id
            LEFT JOIN music_moods mm ON mm.id = s.mood_id
            LEFT JOIN LATERAL (
                SELECT status, output_dir_ok, output_dir_alt, downloaded_ok, downloaded_alt, error_message
                FROM suno_tasks st
                WHERE st.song_id = s.id
                ORDER BY st.updated_at DESC, st.created_at DESC
                LIMIT 1
            ) st ON TRUE
            LEFT JOIN LATERAL (
                SELECT status
                FROM youtube_upload_jobs y
                WHERE y.song_id = s.id
                ORDER BY y.updated_at DESC, y.created_at DESC
                LIMIT 1
            ) y ON TRUE
            WHERE s.user_id = $1
              AND s.batch_id = ANY($2::uuid[])
            ORDER BY s.batch_id DESC, s.batch_index ASC
            """,
            user_id,
            batch_ids,
        )
    except Exception as error:
        if not _is_schema_drift_error(error):
            raise
        song_rows = await pool.fetch(
            """
            SELECT
                s.id AS song_id,
                s.batch_id,
                s.batch_index,
                s.title,
                s.album,
                s.lyrics,
                s.description_id,
                d.name AS description_name,
                s.structure_id,
                CASE
                    WHEN b.structure_mode = 'ai_free' THEN 'AI Structure'
                    WHEN b.structure_mode = 'suno' THEN 'Suno Structure'
                    ELSE ms.name
                END AS structure_name,
                s.mood_id,
                mm.name AS mood_name,
                NULL::text AS output_dir_ok,
                NULL::text AS output_dir_alt,
                s.status,
                s.created_at,
                s.updated_at,
                s.suno_last_sanitize,
                st.status AS suno_status,
                st.error_message AS suno_error_message,
                COALESCE(st.downloaded_ok, false) AS downloaded_ok,
                COALESCE(st.downloaded_alt, false) AS downloaded_alt,
                NULL::text AS youtube_status
            FROM songs s
            LEFT JOIN batches b ON b.id = s.batch_id
            LEFT JOIN music_descriptions d ON d.id = s.description_id
            LEFT JOIN music_structures ms ON ms.id = s.structure_id
            LEFT JOIN music_moods mm ON mm.id = s.mood_id
            LEFT JOIN LATERAL (
                SELECT status, downloaded_ok, downloaded_alt, error_message
                FROM suno_tasks st
                WHERE st.song_id = s.id
                ORDER BY st.updated_at DESC, st.created_at DESC
                LIMIT 1
            ) st ON TRUE
            WHERE s.user_id = $1
              AND s.batch_id = ANY($2::uuid[])
            ORDER BY s.batch_id DESC, s.batch_index ASC
            """,
            user_id,
            batch_ids,
        )

    image_rows = await pool.fetch(
        """
        SELECT
            song_id,
            COUNT(*)::int AS total,
            COUNT(*) FILTER (WHERE status = 'success')::int AS completed
        FROM image_jobs
        WHERE user_id = $1
          AND batch_id = ANY($2::uuid[])
          AND song_id IS NOT NULL
        GROUP BY song_id
        """,
        user_id,
        batch_ids,
    )
    image_counts = {
        str(row["song_id"]): {
            "total": int(row["total"] or 0),
            "completed": int(row["completed"] or 0),
        }
        for row in image_rows
    }

    songs_by_batch: dict[str, list[MusicHistorySongResponse]] = defaultdict(list)
    batch_meta_by_id: dict[str, dict[str, Any]] = {
        str(row["id"]): {
            "ok_run_dir": str(row.get("ok_run_dir") or "").strip() or None,
            "alt_run_dir": str(row.get("alt_run_dir") or "").strip() or None,
            "alt_profile_folder": str(row.get("alt_profile_folder") or "").strip() or None,
            "alt_profile_name": str(row.get("alt_profile_name") or "").strip() or None,
        }
        for row in batch_rows
    }
    for row in song_rows:
        song_id = str(row["song_id"])
        image_meta = image_counts.get(song_id, {})
        batch_meta = batch_meta_by_id.get(str(row["batch_id"]), {})
        output_dir_ok, output_dir_alt = resolve_history_output_dirs(
            song_output_dir_ok=str(_row_value(row, "output_dir_ok")) if _row_value(row, "output_dir_ok") else None,
            song_output_dir_alt=str(_row_value(row, "output_dir_alt")) if _row_value(row, "output_dir_alt") else None,
            batch_ok_run_dir=batch_meta.get("ok_run_dir"),
            batch_alt_run_dir=batch_meta.get("alt_run_dir"),
            alt_profile_folder=batch_meta.get("alt_profile_folder"),
            alt_profile_name=batch_meta.get("alt_profile_name"),
        )
        suno_last_raw = _row_value(row, "suno_last_sanitize")
        suno_last_sanitize = None
        if isinstance(suno_last_raw, dict):
            suno_last_sanitize = suno_last_raw
        elif suno_last_raw is not None:
            import json

            try:
                parsed = json.loads(str(suno_last_raw))
                if isinstance(parsed, dict):
                    suno_last_sanitize = parsed
            except json.JSONDecodeError:
                suno_last_sanitize = None
        songs_by_batch[str(row["batch_id"])].append(
            MusicHistorySongResponse(
                song_id=song_id,
                batch_index=int(row["batch_index"] or 0),
                title=row["title"],
                album=row["album"],
                lyrics=_row_value(row, "lyrics"),
                description_id=str(_row_value(row, "description_id")) if _row_value(row, "description_id") else None,
                description_name=str(_row_value(row, "description_name")) if _row_value(row, "description_name") else None,
                structure_id=str(_row_value(row, "structure_id")) if _row_value(row, "structure_id") else None,
                structure_name=str(_row_value(row, "structure_name")) if _row_value(row, "structure_name") else None,
                mood_id=str(_row_value(row, "mood_id")) if _row_value(row, "mood_id") else None,
                mood_name=str(_row_value(row, "mood_name")) if _row_value(row, "mood_name") else None,
                output_dir_ok=output_dir_ok,
                output_dir_alt=output_dir_alt,
                status=str(row["status"] or "pending"),
                suno_status=str(row["suno_status"]) if row["suno_status"] else None,
                suno_error_message=str(_row_value(row, "suno_error_message")).strip()
                if _row_value(row, "suno_error_message")
                else None,
                youtube_status=str(row["youtube_status"]) if row["youtube_status"] else None,
                downloaded_ok=bool(row["downloaded_ok"]),
                downloaded_alt=bool(row["downloaded_alt"]),
                image_jobs_completed=int(image_meta.get("completed", 0)),
                image_jobs_total=int(image_meta.get("total", 0)),
                suno_last_sanitize=suno_last_sanitize,
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        )

    batches: list[MusicHistoryBatchResponse] = []
    total_songs = 0
    for row in batch_rows:
        batch_id = str(row["id"])
        songs = songs_by_batch.get(batch_id, [])
        total_songs += len(songs)
        from_date = row["planned_from_date"] or row["created_at"].date()
        to_date = row["planned_to_date"] or from_date
        planned_days = max((to_date - from_date).days + 1, 1)

        batches.append(
            MusicHistoryBatchResponse(
                batch_id=batch_id,
                status=str(row["status"] or "pending"),
                song_count=int(row["song_count"] or len(songs)),
                from_date=from_date,
                to_date=to_date,
                planned_days=planned_days,
                structure_mode=str(_row_value(row, "structure_mode") or "template"),
                ok_profile_id=str(row["ok_profile_id"]) if row["ok_profile_id"] else None,
                ok_profile_name=str(row["ok_profile_name"]) if row["ok_profile_name"] else None,
                alt_profile_id=str(row["alt_profile_id"]) if row["alt_profile_id"] else None,
                alt_profile_name=str(row["alt_profile_name"]) if row["alt_profile_name"] else None,
                ok_album=str(row["ok_album"]).strip() if _row_value(row, "ok_album") else None,
                alt_album=str(row["alt_album"]).strip() if _row_value(row, "alt_album") else None,
                auto_upload_youtube=(
                    None
                    if _row_value(row, "auto_upload_youtube") is None
                    else bool(_row_value(row, "auto_upload_youtube"))
                ),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                songs=songs,
            )
        )

    now = _utc_now()
    return MusicHistoryListResponse(
        batches=batches,
        summary=f"{len(batches)} recent batches · {total_songs} songs loaded",
        updated_at=now,
    )
