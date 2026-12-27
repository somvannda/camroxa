"""Batch orchestration service.

Manages batch creation with pre-cost checks, orchestrates draft generation
for each song, tracks per-song status through the pipeline, handles partial
failures, and creates image jobs when Suno tasks complete.

Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8
"""

from __future__ import annotations

import logging
import ntpath
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from platform_api.services.billing_calendar import billing_today
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from platform_api.exceptions import (
    InsufficientCreditsError,
    NotFoundError,
    NoAvailableKeysError,
    QuotaExceededError,
    ValidationError,
)
from platform_api.exceptions import ExternalServiceError
from platform_api.models.billing_context import DraftBillingContext
from platform_api.models.domain import Batch, BatchChannelAssets, ImageJob, Song, SunoTask
from platform_api.models.enums import ChannelRole, ImageKind, TaskStatus
from platform_api.ports.generation_port import DraftRequest, SongDraft, SunoRequest
from platform_api.services.channel_asset_service import (
    build_batch_channel_assets,
    compute_long_ready,
    compute_reel_ready,
    resolve_channel_asset_paths,
)
from platform_api.services.content_pool_service import (
    ClaimedPoolItem,
    build_forced_opening_text,
    claim_pool_item,
    finalize_pool_item,
    release_claimed_items,
)
from platform_api.services.credit_units import format_credit_log_amount
from platform_api.services import draft_progress_log as draft_log
from platform_api.services import credit_progress_log as credit_log
from platform_api.services.image_sample_rotation import ImageSampleRotationService
from platform_api.services.image_prompt_library import ImagePromptLibraryService
from platform_api.services.image_source_mode import (
    is_admin_prompt_source,
    normalize_image_kind_source_mode,
)
from platform_api.services.run_directory_planner import (
    build_run_folder_label,
    list_run_folder_entries,
    normalize_run_key,
    plan_relative_run_directories,
    resolve_channel_run_dir,
)
from platform_api.services.suno_status_messages import (
    classify_suno_failure_type,
    is_suno_failure_status,
    is_suno_pending_status,
)
from platform_api.services.image_prompt_resolution import adapt_prompt_for_resolution
from platform_api.services.thumbnail_composite import (
    enrich_background_prompt,
    enrich_thumbnail_prompt,
    normalize_thumbnail_reference_mode,
)

if TYPE_CHECKING:
    from platform_api.services.image_job_service import ImageJobService

logger = logging.getLogger(__name__)

# Simple mode submits one description to Suno per song. Identical briefs make
# Suno converge on the same titles and lyrics, so each track gets a distinct
# angle appended to the brief (same style, different song).
_SIMPLE_SONG_ANGLES: tuple[str, ...] = (
    "Focus this track on the late-night city drive atmosphere.",
    "Focus this track on the gym push and physical energy.",
    "Focus this track on a hypnotic, repetitive club hook.",
    "Focus this track on the build-up and the drop.",
    "Focus this track on a confident, anthemic chorus.",
    "Focus this track on tension and release in the bassline.",
    "Focus this track on pushing through a hard week.",
    "Focus this track on neon lights and forward movement.",
    "Focus this track on a call-and-response chant.",
    "Focus this track on a minimal, stripped-back groove.",
    "Focus this track on sunrise after a long night.",
    "Focus this track on a slow-burn intro before the impact.",
)


# ---------------------------------------------------------------------------
# Song status constants (matching DB schema)
# ---------------------------------------------------------------------------

SONG_STATUS_PENDING = "pending"
SONG_STATUS_DRAFT_READY = "draft_ready"
SONG_STATUS_DRAFT_FAILED = "draft_failed"
SONG_STATUS_SUNO_PENDING = "suno_pending"
SONG_STATUS_SUNO_SUCCESS = "suno_success"
SONG_STATUS_SUNO_FAILED = "suno_failed"

BATCH_STATUS_PENDING = "pending"
BATCH_STATUS_PROCESSING = "processing"
BATCH_STATUS_COMPLETED = "completed"
BATCH_STATUS_PARTIAL = "partial"
BATCH_STATUS_FAILED = "failed"

# User may delete a batch only when no Suno audio succeeded or is still pending.
USER_DELETABLE_SONG_STATUSES = frozenset(
    {
        SONG_STATUS_PENDING,
        SONG_STATUS_DRAFT_FAILED,
        SONG_STATUS_DRAFT_READY,
        SONG_STATUS_SUNO_FAILED,
    }
)

# Pre-fix draft fails billed lyric+title+album (3) but refunded count=1.
# Delete releases the leftover 2 draft-meter slots per draft_failed song.
LEGACY_DRAFT_FAIL_LEAK_SLOTS = 2


def batch_songs_are_user_deletable(songs: list[Song]) -> tuple[bool, str | None]:
    """Return (ok, reason) for whether every song allows user delete."""
    for song in songs:
        status = str(song.status or "").strip().lower()
        if status not in USER_DELETABLE_SONG_STATUSES:
            return (
                False,
                (
                    "Batch cannot be deleted while any song has Suno in progress "
                    "or completed audio. Only pending/draft-failed/draft-ready/"
                    "suno-failed batches can be deleted."
                ),
            )
    return True, None


@dataclass(frozen=True)
class SunoSanitizedPayload:
    title: str
    lyrics: str
    style: str
    replacements: tuple[Any, ...]
    blocked_terms: tuple[str, ...]
    is_retry: bool


def _read_bool_setting(settings: dict[str, Any], key: str, *, default: bool = False) -> bool:
    value = settings.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    return default


# Image-generation preferences (Preferences -> Images per video format).
# Defaults preserve the pre-2.6 behaviour: 16:9 background + thumbnail, 9:16
# background, and no 9:16 thumbnail until the user opts in.
def _image_generation_preferences(settings: dict[str, Any] | None) -> dict[str, bool]:
    values = settings or {}
    return {
        "long_background": _read_bool_setting(values, "imageLongBackground", default=True),
        "long_thumbnail": _read_bool_setting(values, "imageLongThumbnail", default=True),
        "reel_background": _read_bool_setting(values, "imageReelBackground", default=True),
        "reel_thumbnail": _read_bool_setting(values, "imageReelThumbnail", default=False),
    }


def _profile_image_plan(
    image_config: dict[str, Any] | None,
    settings: dict[str, Any] | None,
    *,
    auto_reel: bool,
) -> dict[str, bool]:
    """Which image jobs one channel should generate, including dependencies.

    The per-profile Image mode remains the channel capability (BG + TH, BG Only,
    TH Only); the Preferences checkboxes turn the four generated image slots on
    or off. A thumbnail renders from its own orientation's background, so the
    background job is included when a thumbnail is requested but its background
    checkbox is off.
    """
    config = image_config or {}
    mode = str(config.get("mode", "bg_thumb") or "bg_thumb").strip().lower()
    allow_background = mode != "thumb_only"
    allow_thumbnail = mode != "bg_only"
    prefs = _image_generation_preferences(settings)

    long_thumbnail = allow_thumbnail and prefs["long_thumbnail"]
    long_background_requested = allow_background and prefs["long_background"]
    long_background = long_background_requested or (long_thumbnail and allow_background)

    reel_thumbnail = (
        auto_reel
        and allow_background
        and allow_thumbnail
        and prefs["reel_thumbnail"]
    )
    reel_background_requested = auto_reel and allow_background and prefs["reel_background"]
    reel_background = reel_background_requested or reel_thumbnail

    return {
        "long_background": long_background,
        "long_thumbnail": long_thumbnail,
        "reel_background": reel_background,
        "reel_thumbnail": reel_thumbnail,
    }


# ---------------------------------------------------------------------------
# Dependency Protocols
# ---------------------------------------------------------------------------


class BatchRepositoryProtocol(Protocol):
    """Protocol for the batch repository dependency."""

    async def create_batch(self, batch: Batch) -> Batch: ...
    async def get_batch_by_id(self, batch_id: UUID) -> Batch | None: ...
    async def get_batch_for_user(self, batch_id: UUID, user_id: UUID) -> Batch | None: ...
    async def update_batch_status(self, batch_id: UUID, status: str) -> None: ...
    async def create_songs(self, songs: list[Song]) -> list[Song]: ...
    async def get_songs_by_batch(self, batch_id: UUID) -> list[Song]: ...
    async def update_song_status(self, song_id: UUID, status: str) -> None: ...
    async def update_song_draft(
        self, song_id: UUID, title: str, album: str, lyrics: str
    ) -> None: ...
    async def create_suno_task(self, task: SunoTask) -> SunoTask: ...
    async def link_suno_task(self, task_id: UUID, song_id: UUID, batch_id: UUID) -> None: ...
    async def create_image_jobs(self, jobs: list[ImageJob]) -> list[ImageJob]: ...
    async def get_image_jobs_by_batch(self, batch_id: UUID) -> list[ImageJob]: ...
    async def upsert_batch_channel_assets(self, asset: BatchChannelAssets) -> BatchChannelAssets: ...
    async def update_image_job_status(
        self,
        job_id: UUID,
        user_id: UUID,
        *,
        status: TaskStatus,
        output_image_path: str | None = None,
        error: str | None = None,
        provider: str | None = None,
        attempt_count: int | None = None,
    ) -> None: ...
    async def get_batch_status_counters(self, batch_id: UUID) -> dict[str, int]: ...
    async def list_pending_suno_downloads(
        self, *, user_id: UUID, limit: int = 20
    ) -> list[dict[str, Any]]: ...
    async def update_suno_download_state(
        self,
        *,
        task_id: UUID,
        user_id: UUID,
        downloaded_ok: bool | None = None,
        downloaded_alt: bool | None = None,
        output_dir_ok: str | None = None,
        output_dir_alt: str | None = None,
    ) -> bool: ...
    async def get_latest_suno_task_for_song(self, song_id: UUID) -> SunoTask | None: ...


class CreditServiceProtocol(Protocol):
    """Protocol for the credit service dependency."""

    async def get_balance(self, user_id: str) -> int: ...
    async def deduct(self, user_id: str, amount: int, reason: str, ref_id: str) -> bool: ...
    async def refund(self, user_id: str, amount: int, reason: str, ref_id: str) -> None: ...


class CreditPricingProtocol(Protocol):
    """Protocol for credit pricing lookups."""

    async def get_price(
        self,
        ai_service: str,
        operation_type: str,
        sub_model: str | None = None,
    ) -> int: ...


class GenerationServiceProtocol(Protocol):
    """Protocol for the generation service dependency."""

    async def submit_draft(self, user_id: str, request: Any, *, provider: str, model: str) -> Any: ...
    async def submit_suno(self, user_id: str, request: Any) -> str: ...

class AIRoutingServiceProtocol(Protocol):
    async def resolve(self, operation: str) -> Any: ...
    async def resolve_image_chain(self, operation: str) -> list[Any]: ...


class ProfileRepositoryProtocol(Protocol):
    """Protocol for profile repository to look up image config."""

    async def get_by_id(self, profile_id: UUID) -> Any | None: ...
    async def get_by_id_for_user(self, profile_id: UUID, user_id: UUID) -> Any | None: ...
    async def list_for_user(self, user_id: UUID) -> list[Any]: ...


class PromptServiceProtocol(Protocol):
    """Protocol for resolving hidden admin-managed prompt content."""

    async def get_description(self, desc_id: UUID) -> Any: ...
    async def get_description_for_access(self, desc_id: UUID, user_id: UUID) -> Any: ...
    async def get_structure(self, struct_id: UUID) -> Any: ...
    async def get_structure_for_access(self, struct_id: UUID, user_id: UUID) -> Any: ...
    async def list_structures_workspace(self, user_id: UUID) -> list[Any]: ...


class SettingsServiceProtocol(Protocol):
    """Protocol for reading merged user settings during batch execution."""

    async def get_merged_settings(
        self, user_id: UUID, *, include_sensitive: bool = False
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Batch Service
# ---------------------------------------------------------------------------


def charge_stash_keys(song_id: UUID, task_id: "UUID | str | None") -> list[str]:
    """Stash keys for the amount an attempt actually charged.

    The task key is first and is per attempt, so retrying a song cannot clobber
    the amount a previous failure still needs to refund. The song key remains as
    a fallback for an attempt that never produced a task id.
    """
    keys: list[str] = []
    if task_id:
        keys.append(f"suno:task:{task_id}")
    keys.append(f"suno:{song_id}")
    return keys


class BatchService:
    """Batch orchestration service.

    Manages the lifecycle of batch generation runs:
    1. Pre-check total cost (LLM + Suno credits × song_count) before starting.
    2. Create batch and song records.
    3. Orchestrate draft generation for each song.
    4. Track per-song status through the pipeline.
    5. Handle partial failures (mark failed drafts, continue with successful ones).
    6. Create image jobs when Suno tasks complete based on profile image config.

    Args:
        batch_repo: Repository for batch and song persistence.
        credit_service: Service for balance queries and deductions.
        pricing_service: Service for looking up per-model credit pricing.
        generation_service: Service for draft and Suno generation.
        profile_repo: Repository for profile lookups (image config).
        enforcement_service: Optional quota-first preflight for batch affordability.
    """

    def __init__(
        self,
        batch_repo: BatchRepositoryProtocol,
        credit_service: CreditServiceProtocol,
        pricing_service: CreditPricingProtocol,
        generation_service: GenerationServiceProtocol,
        profile_repo: ProfileRepositoryProtocol,
        ai_routing_service: AIRoutingServiceProtocol | None,
        prompt_service: PromptServiceProtocol | None = None,
        settings_service: SettingsServiceProtocol | None = None,
        enforcement_service: Any | None = None,
        image_job_service: ImageJobService | None = None,
        image_sample_rotation: ImageSampleRotationService | None = None,
        image_prompt_library: ImagePromptLibraryService | None = None,
        thumbnail_text_library: Any | None = None,
    ) -> None:
        self._batch_repo = batch_repo
        self._credit_service = credit_service
        self._pricing_service = pricing_service
        self._generation_service = generation_service
        self._profile_repo = profile_repo
        self._ai_routing_service = ai_routing_service
        self._prompt_service = prompt_service
        self._settings_service = settings_service
        self._enforcement_service = enforcement_service
        self._image_job_service = image_job_service
        self._image_sample_rotation = image_sample_rotation
        self._image_prompt_library = image_prompt_library
        self._thumbnail_text_library = thumbnail_text_library
        # Background Suno-download health probe (per-user debounce/inflight).
        self._dead_download_probe_last: dict[str, float] = {}
        self._dead_download_probe_inflight: set[str] = set()
        # Background reconciliation + image-job healing for the pending-download
        # poll. Both are debounced off the request path so frequent desktop polls
        # can never stampede Suno/DB or blow the client's 30s timeout.
        self._background_tasks: set[Any] = set()
        self._pending_reconcile_last: dict[str, float] = {}
        self._pending_reconcile_inflight: set[str] = set()
        self._pending_image_ensure_last: dict[str, float] = {}
        self._pending_image_ensure_inflight: set[str] = set()

    # ------------------------------------------------------------------
    # Create Batch (Requirements 13.1, 13.6)
    # ------------------------------------------------------------------

    async def preflight_music_plan(
        self,
        user_id: str,
        *,
        ok_profile_ids: list[str],
        alt_profile_ids: list[str],
        from_date: date,
        to_date: date,
        song_count: int,
        structure_mode: str | None = None,
        auto_gen_image: bool,
        auto_gsuno: bool,
        auto_video_after_suno: bool = False,
        auto_merge_after_video: bool = False,
        auto_merge_reel_after_video: bool = False,
        auto_reel_after_video: bool = False,
        auto_upload_youtube: bool = False,
    ) -> dict[str, Any]:
        """Validate whether an entire automation plan can run before creating batches.

        The estimate covers the full pipeline: drafts + Suno + images, the local
        video-export + merge operations that run after them, and the YouTube
        uploads that publishing will bill. Video/merge/upload are otherwise
        charged per stage later, which let plans start and then stall when the
        wallet ran dry.
        """
        from collections import defaultdict

        from platform_api.services.billing_mode_service import TRACKS_PER_SONG_PACKAGE
        from platform_api.services.credit_units import units_to_credits

        if len(ok_profile_ids) != len(alt_profile_ids):
            return {
                "can_generate": False,
                "reason": "Primary and Secondary channel counts must match.",
            }
        if from_date > to_date:
            return {
                "can_generate": False,
                "reason": "Choose a valid inclusive date range.",
            }
        if song_count < 1 or song_count > 50:
            return {
                "can_generate": False,
                "reason": "Song count must be between 1 and 50.",
            }

        user_uuid = UUID(user_id)
        profile_pairs: list[tuple[UUID, UUID]] = []
        for ok_profile_id, alt_profile_id in zip(ok_profile_ids, alt_profile_ids):
            if ok_profile_id == alt_profile_id:
                return {
                    "can_generate": False,
                    "reason": "Primary and Secondary channels must be different.",
                }
            ok_profile = await self._profile_repo.get_by_id_for_user(
                UUID(ok_profile_id), user_uuid
            )
            alt_profile = await self._profile_repo.get_by_id_for_user(
                UUID(alt_profile_id), user_uuid
            )
            if ok_profile is None or alt_profile is None:
                return {
                    "can_generate": False,
                    "reason": "All selected channels must belong to your account.",
                }
            profile_pairs.append((UUID(ok_profile_id), UUID(alt_profile_id)))

        run_dates: list[date] = []
        cursor = from_date
        while cursor <= to_date:
            run_dates.append(cursor)
            cursor += timedelta(days=1)
        if not run_dates:
            return {
                "can_generate": False,
                "reason": "Choose a valid inclusive date range.",
            }

        settings: dict[str, Any] = {}
        if self._settings_service is not None:
            settings = await self._settings_service.get_merged_settings(
                user_id=user_uuid,
                include_sensitive=False,
            )
        billable_auto_gen_image = auto_gen_image and self._normalize_image_source_mode(settings) != "manual"

        if billable_auto_gen_image:
            profile_ids = [
                profile_id
                for pair in profile_pairs
                for profile_id in pair
            ]
            if await self._profiles_request_any_image(
                profile_ids,
                settings,
                auto_reel=auto_reel_after_video,
            ):
                prompt_issue = await self._image_prompt_preflight_reason(
                    settings=settings,
                    profile_ids=profile_ids,
                )
                if prompt_issue:
                    return {"can_generate": False, "reason": prompt_issue}

        batch_count = len(run_dates) * len(profile_pairs)
        total_songs = batch_count * song_count
        # The request is the source of truth when the client states the mode;
        # saved settings are only the fallback for older clients. Two sources
        # disagreed during the Simple-mode rollout and priced drafts for a batch
        # that would never run them.
        simple_mode = (
            structure_mode == "suno"
            if structure_mode is not None
            else _read_bool_setting(settings, "simpleMode")
        )
        # Lyric + title per song + one album ≈ 2N+1 draft ops per batch. Simple
        # mode has no draft at all; only the album is named.
        draft_ops_per_batch = 0 if simple_mode else song_count * 2 + 1
        total_draft_ops = batch_count * draft_ops_per_batch
        # Song packages are only burned when Auto-GSuno is enabled.
        billable_song_count = total_songs if auto_gsuno else 0
        total_wallet_cost = 0
        total_image_jobs = 0
        for run_date in run_dates:
            for ok_profile_id, alt_profile_id in profile_pairs:
                batch_cost = await self._calculate_batch_cost(
                    user_id=user_uuid,
                    song_count=song_count,
                    ok_profile_id=ok_profile_id,
                    alt_profile_id=alt_profile_id,
                    auto_gen_image=billable_auto_gen_image,
                    auto_gsuno=auto_gsuno,
                    structure_mode="suno" if simple_mode else "template",
                    auto_reel_after_video=auto_reel_after_video,
                    settings=settings,
                )
                total_wallet_cost += batch_cost
                if billable_auto_gen_image:
                    # One BG/TH set per album/channel — not per song.
                    total_image_jobs += (
                        await self._estimate_profile_image_job_count(
                            ok_profile_id, settings=settings
                        )
                        + await self._estimate_profile_image_job_count(
                            alt_profile_id, settings=settings
                        )
                    )
                    if auto_reel_after_video:
                        total_image_jobs += (
                            await self._estimate_profile_reel_background_job_count(
                                ok_profile_id, settings=settings
                            )
                            + await self._estimate_profile_reel_background_job_count(
                                alt_profile_id, settings=settings
                            )
                        )

        # Local video export + merge run after music/images. Each song package
        # yields one track per channel (Primary + Secondary). Long albums merge
        # when Auto-merge 16:9 is on; reels add a second export branch and merge
        # only when both Auto-Reel and Merge Video (9:16) are enabled.
        auto_video = bool(auto_video_after_suno) and auto_gsuno
        merge_long = auto_video and bool(auto_merge_after_video)
        merge_reel = (
            auto_video
            and bool(auto_reel_after_video)
            and bool(auto_merge_reel_after_video)
        )
        merge_branch_count = int(merge_long) + int(merge_reel)
        branch_multiplier = 2 if auto_reel_after_video else 1
        video_ops = total_songs * TRACKS_PER_SONG_PACKAGE * branch_multiplier if auto_video else 0
        merge_ops = batch_count * TRACKS_PER_SONG_PACKAGE * merge_branch_count
        video_wallet_cost = 0
        merge_wallet_cost = 0
        if video_ops > 0:
            video_wallet_cost = (await self._local_operation_price("video")) * video_ops
        if merge_ops > 0:
            merge_wallet_cost = (await self._local_operation_price("video_merge")) * merge_ops
        # Post for Me bills one upload per published video. A merge yields one
        # video; Auto-Reel adds a second. Same rule as the desktop estimate
        # (shared/lib/music_costs.py) so the panel and this check agree.
        publish_ops = merge_ops if (auto_upload_youtube and merge_ops > 0) else 0
        publish_wallet_cost = 0
        if publish_ops > 0:
            publish_wallet_cost = (await self._publish_operation_price()) * publish_ops
        total_wallet_cost += video_wallet_cost + merge_wallet_cost + publish_wallet_cost

        video_merge_note = ""
        if video_ops > 0 or merge_ops > 0 or publish_ops > 0:
            note_parts: list[str] = []
            if video_ops > 0:
                note_parts.append(
                    f"video export {units_to_credits(video_wallet_cost)} "
                    f"({video_ops} export{'s' if video_ops != 1 else ''})"
                )
            if merge_ops > 0:
                note_parts.append(
                    f"merge {units_to_credits(merge_wallet_cost)} "
                    f"({merge_ops} merge{'s' if merge_ops != 1 else ''})"
                )
            if publish_ops > 0:
                note_parts.append(
                    f"YouTube upload {units_to_credits(publish_wallet_cost)} "
                    f"({publish_ops} upload{'s' if publish_ops != 1 else ''})"
                )
            video_merge_note = " Includes " + " and ".join(note_parts) + "."

        wallet_balance = await self._credit_service.get_balance(user_id)
        songs_remaining: int | None = None
        images_remaining: int | None = None
        drafts_remaining: int | None = None
        covered_by_subscription = False

        if self._enforcement_service is not None:
            daily_songs: dict[tuple[UUID, date], int] = defaultdict(int)
            daily_images: dict[tuple[UUID, date], int] = defaultdict(int)
            daily_drafts: dict[tuple[UUID, date], int] = defaultdict(int)
            # Video/merge daily caps are account-wide, so a single scalar is enough.
            daily_video_ops = 0
            daily_merge_ops = 0
            today = billing_today()
            for run_date in run_dates:
                for ok_profile_id, alt_profile_id in profile_pairs:
                    if run_date == today:
                        # Draft slots bill Primary (monthly+daily); Secondary gets
                        # the same daily draft amount attributed (like songs).
                        daily_drafts[(ok_profile_id, run_date)] += draft_ops_per_batch
                        daily_drafts[(alt_profile_id, run_date)] += draft_ops_per_batch
                        if auto_gsuno:
                            daily_songs[(ok_profile_id, run_date)] += song_count
                            daily_songs[(alt_profile_id, run_date)] += song_count
                        if auto_video:
                            daily_video_ops += (
                                song_count * TRACKS_PER_SONG_PACKAGE * branch_multiplier
                            )
                        if merge_branch_count:
                            daily_merge_ops += (
                                TRACKS_PER_SONG_PACKAGE * merge_branch_count
                            )
                    if billable_auto_gen_image and run_date == today:
                        ok_jobs = await self._estimate_profile_image_job_count(
                            ok_profile_id, settings=settings
                        )
                        alt_jobs = await self._estimate_profile_image_job_count(
                            alt_profile_id, settings=settings
                        )
                        if auto_reel_after_video:
                            ok_jobs += await self._estimate_profile_reel_background_job_count(
                                ok_profile_id, settings=settings
                            )
                            alt_jobs += await self._estimate_profile_reel_background_job_count(
                                alt_profile_id, settings=settings
                            )
                        daily_images[(ok_profile_id, run_date)] += ok_jobs
                        daily_images[(alt_profile_id, run_date)] += alt_jobs

            try:
                await self._enforcement_service.enforce_fail_absorb_budget(user_uuid)
                ctx = await self._enforcement_service._resolve_subscription_context(user_uuid)
                for (profile_id, _run_date), count in daily_drafts.items():
                    if count <= 0:
                        continue
                    await self._enforcement_service._enforce_plan_quotas(
                        user_id=user_uuid,
                        channel_profile_id=profile_id,
                        operation_type="draft",
                        subscription_context=ctx,
                        additional_count=count,
                    )
                for (profile_id, _run_date), count in daily_songs.items():
                    if count <= 0:
                        continue
                    await self._enforcement_service._enforce_plan_quotas(
                        user_id=user_uuid,
                        channel_profile_id=profile_id,
                        operation_type="music",
                        subscription_context=ctx,
                        additional_count=count,
                    )
                for (profile_id, _run_date), count in daily_images.items():
                    if count <= 0:
                        continue
                    await self._enforcement_service._enforce_plan_quotas(
                        user_id=user_uuid,
                        channel_profile_id=profile_id,
                        operation_type="background_image",
                        subscription_context=ctx,
                        additional_count=count,
                    )
                if daily_video_ops > 0:
                    await self._enforcement_service._enforce_plan_quotas(
                        user_id=user_uuid,
                        channel_profile_id=None,
                        operation_type="video",
                        subscription_context=ctx,
                        additional_count=daily_video_ops,
                    )
                if daily_merge_ops > 0:
                    await self._enforcement_service._enforce_plan_quotas(
                        user_id=user_uuid,
                        channel_profile_id=None,
                        operation_type="video_merge",
                        subscription_context=ctx,
                        additional_count=daily_merge_ops,
                    )

                from platform_api.services.billing_mode_service import subscription_covers_batch

                period_start = self._enforcement_service._period_start(ctx, billing_today())
                if ctx and ctx.plan is not None:
                    extras = await self._enforcement_service.period_quota_topup_extras(
                        user_uuid, period_start
                    )
                    covered_by_subscription = await subscription_covers_batch(
                        plan=ctx.plan,
                        user_id=user_uuid,
                        song_count=billable_song_count,
                        usage_repo=self._enforcement_service._usage_repo,
                        period_start=period_start,
                        image_jobs=total_image_jobs,
                        draft_ops=total_draft_ops,
                        video_ops=video_ops,
                        merge_ops=merge_ops,
                        addon_slots=int(getattr(ctx, "profile_addon_slots", 0) or 0),
                        topup_extras=extras,
                    )
                if not covered_by_subscription and wallet_balance < total_wallet_cost:
                    required_credits = units_to_credits(total_wallet_cost)
                    available_credits = units_to_credits(wallet_balance)
                    return {
                        "can_generate": False,
                        "reason": (
                            f"Insufficient credits for this plan. "
                            f"Required {required_credits}, available {available_credits}."
                            f"{video_merge_note}"
                        ),
                        "batch_count": batch_count,
                        "total_songs": total_songs,
                        "total_wallet_cost": total_wallet_cost,
                        "wallet_balance": available_credits,
                        "covered_by_subscription": False,
                        "credit_shortfall": total_wallet_cost - wallet_balance,
                        "video_ops": video_ops,
                        "merge_ops": merge_ops,
                        "video_wallet_cost": video_wallet_cost,
                        "merge_wallet_cost": merge_wallet_cost,
                        "publish_ops": publish_ops,
                        "publish_wallet_cost": publish_wallet_cost,
                    }
            except QuotaExceededError as exc:
                quota_reason = exc.message
                quota_op = str((exc.details or {}).get("operation_type") or "").strip().lower()
                if quota_op in ("video", "video_export", "video_generation", "video_manual"):
                    quota_reason = (
                        f"{quota_reason} Today's plan needs {daily_video_ops} "
                        f"video export{'s' if daily_video_ops != 1 else ''}."
                    )
                elif quota_op in ("video_merge", "merge", "auto_merge"):
                    quota_reason = (
                        f"{quota_reason} Today's plan needs {daily_merge_ops} "
                        f"merge{'s' if daily_merge_ops != 1 else ''}."
                    )
                return {
                    "can_generate": False,
                    "reason": quota_reason,
                    "batch_count": batch_count,
                    "total_songs": total_songs,
                    "total_wallet_cost": total_wallet_cost,
                    "wallet_balance": units_to_credits(wallet_balance),
                    "video_ops": video_ops,
                    "merge_ops": merge_ops,
                    "video_wallet_cost": video_wallet_cost,
                    "merge_wallet_cost": merge_wallet_cost,
                    "publish_ops": publish_ops,
                    "publish_wallet_cost": publish_wallet_cost,
                }
            except InsufficientCreditsError as exc:
                details = exc.details or {}
                return {
                    "can_generate": False,
                    "reason": exc.message,
                    "batch_count": batch_count,
                    "total_songs": total_songs,
                    "total_wallet_cost": int(details.get("required", total_wallet_cost)),
                    "wallet_balance": int(details.get("available", wallet_balance)),
                    "credit_shortfall": max(
                        0,
                        int(details.get("required", total_wallet_cost))
                        - int(details.get("available", wallet_balance)),
                    ),
                    "video_ops": video_ops,
                    "merge_ops": merge_ops,
                    "video_wallet_cost": video_wallet_cost,
                    "merge_wallet_cost": merge_wallet_cost,
                    "publish_ops": publish_ops,
                    "publish_wallet_cost": publish_wallet_cost,
                }
        elif wallet_balance < total_wallet_cost:
            required_credits = units_to_credits(total_wallet_cost)
            available_credits = units_to_credits(wallet_balance)
            return {
                "can_generate": False,
                "reason": (
                    f"Insufficient credits for this plan. "
                    f"Required {required_credits}, available {available_credits}."
                    f"{video_merge_note}"
                ),
                "batch_count": batch_count,
                "total_songs": total_songs,
                "total_wallet_cost": total_wallet_cost,
                "wallet_balance": available_credits,
                "credit_shortfall": total_wallet_cost - wallet_balance,
                "video_ops": video_ops,
                "merge_ops": merge_ops,
                "video_wallet_cost": video_wallet_cost,
                "merge_wallet_cost": merge_wallet_cost,
            }

        # Plans and quotas are retired; preflight is credits-only.
        songs_remaining = None
        images_remaining = None
        drafts_remaining = None

        return {
            "can_generate": True,
            "reason": None,
            "batch_count": batch_count,
            "total_songs": total_songs,
            "total_wallet_cost": total_wallet_cost,
            "wallet_balance": units_to_credits(wallet_balance),
            "covered_by_subscription": covered_by_subscription,
            "songs_remaining": songs_remaining,
            "images_remaining": images_remaining,
            "drafts_remaining": drafts_remaining,
            "credit_shortfall": None,
            "video_ops": video_ops,
            "merge_ops": merge_ops,
            "video_wallet_cost": video_wallet_cost,
            "merge_wallet_cost": merge_wallet_cost,
            "publish_ops": publish_ops,
            "publish_wallet_cost": publish_wallet_cost,
        }

    async def _image_prompt_preflight_reason(
        self,
        *,
        settings: dict[str, Any],
        profile_ids: list[UUID],
    ) -> str | None:
        """Return a user-facing reason when the prompt library/mode cannot run."""
        from platform_api.services.image_source_mode import (
            empty_prompt_library_message,
            is_admin_prompt_source,
        )

        if self._normalize_image_source_mode(settings) == "manual":
            return None

        thumbnail_mode = normalize_thumbnail_reference_mode(
            str(settings.get("thumbnailReferenceMode", "background_text") or "background_text")
        )
        kinds: set[ImageKind] = set()
        for profile_id in profile_ids:
            profile = await self._profile_repo.get_by_id(profile_id)
            if profile is None:
                continue
            image_config = getattr(profile, "image_config", None) or {}
            profile_kinds = set(self._resolve_profile_image_kinds(image_config))
            if (
                ImageKind.THUMBNAIL in profile_kinds
                and ImageKind.BACKGROUND not in profile_kinds
                and thumbnail_mode == "background_text"
            ):
                return (
                    "Thumbnail: AI text on background needs a generated background. "
                    "Switch this channel to Background + Thumbnail, or set Thumbnail "
                    "generation to Composite / User Provided."
                )
            kinds.update(profile_kinds)
        if not kinds:
            return None

        if self._image_prompt_library is not None:
            counts = await self._image_prompt_library.active_counts()
            for kind in sorted(kinds, key=lambda item: item.value):
                if (
                    is_admin_prompt_source(settings, kind)
                    and int(counts.get(kind.value, 0)) <= 0
                ):
                    return empty_prompt_library_message(kind)

        if (
            ImageKind.THUMBNAIL in kinds
            and thumbnail_mode == "background_text"
            and self._ai_routing_service is not None
        ):
            try:
                chain = await self._ai_routing_service.resolve_image_chain("thumbnail_image")
            except Exception:
                chain = []
            if isinstance(chain, (list, tuple)) and chain:
                from platform_api.ai.registry import (
                    image_model_supports_reference,
                    image_model_supports_text_render,
                )

                capable = [
                    item
                    for item in chain
                    if image_model_supports_reference(
                        str(getattr(item, "provider", "") or ""),
                        getattr(item, "sub_model", None),
                    )
                    and image_model_supports_text_render(
                        str(getattr(item, "provider", "") or ""),
                        getattr(item, "sub_model", None),
                    )
                ]
                if not capable:
                    return (
                        "Thumbnail: AI text on background needs an image model that accepts "
                        "a reference image and reliably renders text. Set thumbnail_image AI "
                        "Routing to SLAI, Pro AI (gpt-image-2.6-flare), or fal/flux-2/edit, "
                        "or switch Thumbnail generation to Composite."
                    )
        return None

    async def create_batch(
        self,
        user_id: str,
        ok_profile_id: str,
        alt_profile_id: str,
        song_count: int,
        description_id: str | None = None,
        structure_id: str | None = None,
        mood_id: str | None = None,
        structure_mode: str = "template",
        use_original_custom_mode: bool = False,
        shuffle_structure: bool = False,
        shuffle_mood: bool = False,
        auto_gen_image: bool = False,
        auto_gsuno: bool = False,
        auto_video_after_suno: bool = False,
        auto_merge_after_video: bool = False,
        auto_merge_reel_after_video: bool = False,
        auto_reel_after_video: bool = False,
        auto_upload_youtube: bool = False,
        language: str = "en",
        secondary_language: str | None = None,
        creativity_level: int = 50,
        pairing_mode: str = "match_key",
        from_date: date | None = None,
        to_date: date | None = None,
        ok_run_dir: str | None = None,
        alt_run_dir: str | None = None,
        album: str | None = None,
    ) -> Batch:
        """Create a new batch run after pre-checking total cost.

        Validates song_count (1-50), calculates total cost for the enabled
        draft/Suno/image automation path, checks user balance, and creates
        batch + song records.

        Args:
            user_id: The string UUID of the requesting user.
            ok_profile_id: UUID of the Primary channel profile.
            alt_profile_id: UUID of the Secondary channel profile.
            song_count: Number of songs to generate (1-50).
            language: Language code for generation (default "en").
            creativity_level: Creativity level 0-100 (default 50).
            pairing_mode: Description/structure pairing mode (default "match_key").
            from_date: Inclusive planned start date for the batch window.
            to_date: Inclusive planned end date for the batch window.

        Returns:
            The created Batch domain object.

        Raises:
            ValidationError: If song_count is outside [1, 50].
            InsufficientCreditsError: If user balance is insufficient for
                the total batch cost.
        """
        # Validate song_count
        if song_count < 1 or song_count > 50:
            raise ValidationError(
                "song_count must be between 1 and 50.",
                details={"song_count": song_count, "min": 1, "max": 50},
            )
        if from_date is None or to_date is None:
            raise ValidationError(
                "from_date and to_date are required.",
                details={"from_date": from_date, "to_date": to_date},
            )
        if to_date < from_date:
            raise ValidationError(
                "to_date must be on or after from_date.",
                details={"from_date": from_date.isoformat(), "to_date": to_date.isoformat()},
            )

        from platform_api.services.generation_service import (
            FREE_STRUCTURE_MODES,
            STRUCTURE_MODE_SUNO,
            STRUCTURE_MODE_TEMPLATE,
            is_free_structure_mode,
        )

        normalized_mode = str(structure_mode or STRUCTURE_MODE_TEMPLATE).strip()
        if normalized_mode not in {STRUCTURE_MODE_TEMPLATE, *FREE_STRUCTURE_MODES}:
            raise ValidationError(
                "structure_mode must be 'template', 'ai_free', or 'suno'.",
                details={"structure_mode": structure_mode},
            )
        if is_free_structure_mode(normalized_mode):
            if structure_id:
                raise ValidationError(
                    f"structure_id must be null when structure_mode is {normalized_mode}.",
                    details={"structure_id": structure_id},
                )
            if shuffle_structure:
                raise ValidationError(
                    f"shuffle_structure cannot be enabled when structure_mode is {normalized_mode}.",
                    details={"shuffle_structure": shuffle_structure},
                )
            structure_id = None
            # Do not resurrect shuffle from user settings after the request was rejected/cleared.
            shuffle_structure = False

        user_uuid = UUID(user_id)
        ok_profile = await self._profile_repo.get_by_id_for_user(
            UUID(ok_profile_id), user_uuid
        )
        alt_profile = await self._profile_repo.get_by_id_for_user(
            UUID(alt_profile_id), user_uuid
        )
        if ok_profile is None or alt_profile is None:
            raise ValidationError(
                "Both channel profiles must exist and belong to your account.",
                details={
                    "ok_profile_id": ok_profile_id,
                    "alt_profile_id": alt_profile_id,
                },
            )

        if normalized_mode == STRUCTURE_MODE_SUNO and await self._description_recipe(
            description_id, user_uuid
        ):
            # Simple mode sends one description only, so the layout, exclusions and
            # sliders would be dropped without anyone noticing.
            raise ValidationError(
                "This song description is a full recipe and needs Custom mode. "
                "Switch off Simple mode, or choose another description.",
                details={"field": "description_id"},
            )

        resolved_language, resolved_secondary = await self._resolve_batch_languages(
            user_id=user_id,
            description_id=description_id,
            language=language,
            secondary_language=secondary_language,
        )

        settings: dict[str, Any] = {}
        if self._settings_service is not None:
            settings = await self._settings_service.get_merged_settings(
                user_id=UUID(user_id),
                include_sensitive=False,
            )
        billable_auto_gen_image = auto_gen_image and self._normalize_image_source_mode(settings) != "manual"

        if billable_auto_gen_image:
            image_profile_ids = [UUID(ok_profile_id), UUID(alt_profile_id)]
            if await self._profiles_request_any_image(
                image_profile_ids,
                settings,
                auto_reel=auto_reel_after_video,
            ):
                prompt_issue = await self._image_prompt_preflight_reason(
                    settings=settings,
                    profile_ids=image_profile_ids,
                )
                if prompt_issue:
                    raise ValidationError(prompt_issue)

        # Run folders are planned after the first successful draft album exists.
        # Store portable relative keys only (channel\date_album) — never a PC path.
        resolved_ok = normalize_run_key(ok_run_dir)
        resolved_alt = normalize_run_key(alt_run_dir)

        # Pre-check total cost (Requirement 13.6)
        total_cost = await self._calculate_batch_cost(
            user_id=UUID(user_id),
            song_count=song_count,
            ok_profile_id=UUID(ok_profile_id),
            alt_profile_id=UUID(alt_profile_id),
            auto_gen_image=billable_auto_gen_image,
            auto_gsuno=auto_gsuno,
            structure_mode=normalized_mode,
            auto_reel_after_video=auto_reel_after_video,
            settings=settings,
        )

        # Local video export + merge for this batch (charged per stage later).
        # Reels add export operations and can merge only when Auto-Reel and
        # Merge Video (9:16) are both enabled; each merged branch costs one merge
        # per channel.
        from platform_api.services.billing_mode_service import TRACKS_PER_SONG_PACKAGE

        auto_video = bool(auto_video_after_suno) and auto_gsuno
        merge_long = auto_video and bool(auto_merge_after_video)
        merge_reel = (
            auto_video
            and bool(auto_reel_after_video)
            and bool(auto_merge_reel_after_video)
        )
        merge_branch_count = int(merge_long) + int(merge_reel)
        branch_multiplier = 2 if auto_reel_after_video else 1
        video_ops = song_count * TRACKS_PER_SONG_PACKAGE * branch_multiplier if auto_video else 0
        merge_ops = TRACKS_PER_SONG_PACKAGE * merge_branch_count
        if video_ops > 0:
            total_cost += (await self._local_operation_price("video")) * video_ops
        if merge_ops > 0:
            total_cost += (await self._local_operation_price("video_merge")) * merge_ops
        publish_ops = merge_ops if (auto_upload_youtube and merge_ops > 0) else 0
        if publish_ops > 0:
            total_cost += (await self._publish_operation_price()) * publish_ops

        image_jobs = 0
        if billable_auto_gen_image:
            image_jobs = (
                await self._estimate_profile_image_job_count(
                    UUID(ok_profile_id), settings=settings
                )
                + await self._estimate_profile_image_job_count(
                    UUID(alt_profile_id), settings=settings
                )
            )
            if auto_reel_after_video:
                image_jobs += await self._estimate_profile_reel_background_job_count(
                    UUID(ok_profile_id), settings=settings
                )
                image_jobs += await self._estimate_profile_reel_background_job_count(
                    UUID(alt_profile_id), settings=settings
                )

        if self._enforcement_service is not None:
            await self._enforcement_service.preflight_batch_cost(
                UUID(user_id),
                song_count=song_count if auto_gsuno else 0,
                total_wallet_cost=total_cost,
                image_jobs=image_jobs,
                draft_ops=song_count * 2 + 1 if normalized_mode != STRUCTURE_MODE_SUNO else 0,
                video_ops=video_ops,
                merge_ops=merge_ops,
                ok_profile_id=UUID(ok_profile_id),
                alt_profile_id=UUID(alt_profile_id),
            )
        else:
            current_balance = await self._credit_service.get_balance(user_id)
            if current_balance < total_cost:
                raise InsufficientCreditsError(
                    f"Insufficient credits for batch of {song_count} songs. "
                    f"Required: {total_cost}, available: {current_balance}.",
                    details={
                        "required": total_cost,
                        "available": current_balance,
                        "song_count": song_count,
                    },
                )

        # Create batch record
        batch = Batch(
            id=uuid4(),
            user_id=UUID(user_id),
            ok_profile_id=UUID(ok_profile_id),
            alt_profile_id=UUID(alt_profile_id),
            song_count=song_count,
            language=resolved_language,
            secondary_language=resolved_secondary,
            creativity_level=creativity_level,
            pairing_mode=pairing_mode,
            status=BATCH_STATUS_PENDING,
            auto_gen_image=auto_gen_image,
            auto_gsuno=auto_gsuno,
            auto_reel_after_video=bool(auto_reel_after_video),
            auto_upload_youtube=bool(auto_upload_youtube),
            planned_from_date=from_date,
            planned_to_date=to_date,
            ok_run_dir=resolved_ok,
            alt_run_dir=resolved_alt,
            ok_album=str(album or "").strip() or None,
            structure_mode=normalized_mode,
            use_original_custom_mode=(
                bool(use_original_custom_mode)
                and normalized_mode != STRUCTURE_MODE_SUNO
            ),
        )
        batch = await self._batch_repo.create_batch(batch)

        current_balance = await self._credit_service.get_balance(user_id)
        credit_log.log_batch_preflight(
            user_id=user_id,
            batch_id=batch.id,
            song_count=song_count,
            total_cost_units=total_cost,
            current_balance_units=current_balance,
        )

        # Create song records (all start as 'pending')
        effective_shuffle_structure = False
        if not is_free_structure_mode(normalized_mode):
            effective_shuffle_structure = shuffle_structure or _read_bool_setting(
                settings, "shuffleStructure"
            )
        structure_ids = await self._resolve_song_structure_ids(
            user_id=UUID(user_id),
            batch_id=batch.id,
            song_count=song_count,
            structure_id=structure_id,
            shuffle_structure=effective_shuffle_structure,
            structure_mode=normalized_mode,
        )
        mood_ids = (
            [None] * song_count
            if normalized_mode == STRUCTURE_MODE_SUNO
            else await self._resolve_song_mood_ids(
                user_id=UUID(user_id),
                batch_id=batch.id,
                song_count=song_count,
                mood_id=mood_id,
                shuffle_mood=shuffle_mood
                or _read_bool_setting(settings, "shuffleMood"),
            )
        )
        songs = [
            Song(
                id=uuid4(),
                batch_id=batch.id,
                batch_index=i,
                user_id=UUID(user_id),
                description_id=UUID(description_id) if description_id else None,
                structure_id=structure_ids[i],
                mood_id=mood_ids[i],
                status=SONG_STATUS_PENDING,
            )
            for i in range(song_count)
        ]
        await self._batch_repo.create_songs(songs)

        draft_log.log_batch_created(
            batch_id=str(batch.id),
            user_id=user_id,
            song_count=song_count,
            total_cost=format_credit_log_amount(total_cost),
        )
        return batch

    async def execute_batch(self, batch_id: UUID | str, user_id: str) -> Batch | None:
        """Run the created batch through draft generation and optional Suno submission.

        This is intended for background execution after the public `POST /batches`
        route persists the batch and song rows.
        """
        batch_uuid = UUID(str(batch_id))
        batch = await self._batch_repo.get_batch_for_user(batch_uuid, UUID(user_id))
        if batch is None:
            logger.warning(
                "Skipping batch execution because batch %s was not found for user %s.",
                batch_uuid,
                user_id,
            )
            return None

        try:
            from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

            if str(getattr(batch, "structure_mode", "") or "") == STRUCTURE_MODE_SUNO:
                return await self._execute_description_batch(batch, user_id)

            recent_albums = await self._recent_album_names(user_id)
            draft_requests = self._build_draft_requests(
                batch, avoid_albums=recent_albums
            )
            use_content_pools, unique_opening = await self._load_music_pool_settings(user_id)
            songs = await self._batch_repo.get_songs_by_batch(batch.id)
            draft_log.log_batch_execution_started(
                batch_id=str(batch.id),
                song_count=len(songs),
            )
            songs = await self.orchestrate_drafts(
                batch_id=batch.id,
                user_id=user_id,
                draft_requests=draft_requests,
                channel_profile_id=batch.ok_profile_id,
                use_content_pools=use_content_pools,
                unique_opening=unique_opening,
            )
            successful_songs = [song for song in songs if song.status == SONG_STATUS_DRAFT_READY]

            if successful_songs:
                batch = await self._batch_repo.get_batch_by_id(batch.id) or batch
                ok_album = str(batch.ok_album or successful_songs[0].album or "").strip()
                alt_album = str(batch.alt_album or "").strip() or None
                batch = await self._assign_batch_run_directories_if_needed(
                    batch,
                    ok_album=ok_album,
                    alt_album=alt_album,
                )

            if not successful_songs:
                await self.refresh_batch_status(batch.id)
                return batch

            if not batch.auto_gsuno:
                await self.refresh_batch_status(batch.id)
                return batch

            suno_model = await self._resolve_suno_model(batch.user_id)
            draft_log.log_suno_batch_started(
                batch_id=str(batch.id),
                song_count=len(successful_songs),
                model=suno_model,
            )
            submitted_count = 0
            failed_count = 0
            for song in successful_songs:
                title = str(song.title or "").strip() or "Untitled"
                try:
                    draft_log.log_suno_submit_started(
                        batch_id=str(batch.id),
                        song_number=song.batch_index + 1,
                        title=title,
                        model=suno_model,
                    )
                    task_id = await self._submit_song_to_suno(
                        song=song,
                        batch=batch,
                        user_id=user_id,
                        model=suno_model,
                    )
                    draft_log.log_suno_submitted(
                        batch_id=str(batch.id),
                        song_number=song.batch_index + 1,
                        title=title,
                        task_id=task_id,
                    )
                    submitted_count += 1
                except Exception as exc:
                    await self.update_song_to_suno_failed(song.id)
                    reason = str(exc) or exc.__class__.__name__
                    draft_log.log_suno_submit_failed(
                        batch_id=str(batch.id),
                        song_number=song.batch_index + 1,
                        title=title,
                        reason=reason,
                        song_id=str(song.id),
                    )
                    self._log_suno_failure_metric(
                        batch_id=batch.id,
                        song_id=song.id,
                        error_message=reason,
                        is_retry=False,
                    )
                    logger.warning(
                        "Suno submission failed for song %s in batch %s: %s",
                        song.id,
                        batch.id,
                        reason,
                    )
                    failed_count += 1
            draft_log.log_suno_batch_submit_summary(
                batch_id=str(batch.id),
                submitted=submitted_count,
                failed=failed_count,
                total=len(successful_songs),
            )

            await self.refresh_batch_status(batch.id)
            return batch
        except Exception:
            await self._batch_repo.update_batch_status(batch.id, BATCH_STATUS_FAILED)
            logger.exception(
                "Batch execution failed unexpectedly for batch %s and user %s.",
                batch.id,
                user_id,
            )
            return batch

    async def execute_description_batch(
        self, batch_id: UUID | str, user_id: str
    ) -> Batch | None:
        """Run a Simple batch (used by the Suno worker)."""
        batch = await self._batch_repo.get_batch_for_user(UUID(str(batch_id)), UUID(user_id))
        if batch is None:
            return None
        return await self._execute_description_batch(batch, user_id)

    async def _execute_description_batch(
        self, batch: Batch, user_id: str
    ) -> Batch:
        """Run a Simple (structure_mode='suno') batch.

        Simple means no local draft pipeline at all: no content pools, moods,
        structures, title or lyric generation. Camxora only names the album (the
        run folders need one); the selected description prompt is handed to Suno
        in Description mode, and Suno writes the title and lyrics.
        """
        await self._batch_repo.update_batch_status(batch.id, BATCH_STATUS_PROCESSING)
        songs = await self._batch_repo.get_songs_by_batch(batch.id)
        if not songs:
            await self.refresh_batch_status(batch.id)
            return batch
        if not batch.auto_gsuno:
            await self.refresh_batch_status(batch.id)
            return batch

        draft_request = self._build_draft_requests(batch)[0]
        prompts: list[str] = []
        for song in songs:
            prepared = await self._resolve_song_prompt_content(song, draft_request)
            prompts.append(str(getattr(prepared, "description", "") or "").strip())
        first_prompt = next((value for value in prompts if value), "")

        async with self._album_naming_lock(user_id):
            fresh = await self._batch_repo.get_batch_by_id(batch.id)
            if fresh is not None:
                batch = fresh
            ok_album = str(batch.ok_album or "").strip() or await self._generate_simple_album(
                user_id=user_id,
                profile_id=batch.ok_profile_id,
                prompt=first_prompt,
                avoid=await self._recent_album_names(user_id),
                language=batch.language,
                secondary_language=batch.secondary_language,
            )
            alt_album = str(batch.alt_album or "").strip()
            if batch.alt_profile_id and (
                not alt_album or self._album_names_equal(alt_album, ok_album)
            ):
                recent_albums = await self._recent_album_names(user_id)
                alt_album = await self._generate_simple_album(
                    user_id=user_id,
                    profile_id=batch.alt_profile_id,
                    prompt=first_prompt,
                    avoid=[*recent_albums, ok_album],
                    language=batch.language,
                    secondary_language=batch.secondary_language,
                )
            if alt_album and self._album_names_equal(alt_album, ok_album):
                alt_album = self._fallback_distinct_album(ok_album)

            locked_ok, locked_alt = await self._batch_repo.claim_batch_channel_albums(
                batch.id,
                ok_album=ok_album,
                alt_album=alt_album or None,
            )
            ok_album = str(locked_ok or ok_album).strip()
            alt_album = str(locked_alt or alt_album or "").strip()
            batch.ok_album = ok_album or None
            batch.alt_album = alt_album or None
            batch = await self._assign_batch_run_directories_if_needed(
                batch,
                ok_album=ok_album,
                alt_album=alt_album or None,
            )
        if ok_album:
            await self._batch_repo.update_batch_songs_album(batch.id, ok_album)

        from platform_api.services.music_brief import build_brief_song_description

        brief = await self._channel_music_brief(batch)
        brief_theme = (
            await self._batch_music_theme(batch, brief) if brief is not None else None
        )
        suno_model = await self._resolve_suno_model(batch.user_id)
        submitted_count = 0
        failed_count = 0
        for index, song in enumerate(songs):
            base_description = prompts[index] or first_prompt
            description = (
                build_brief_song_description(
                    base_description,
                    theme=brief_theme,
                    negative_tags=brief.negative_tags,
                    song_index=index,
                )
                if brief is not None
                else self._varied_simple_description(base_description, index)
            )
            title = "Untitled"
            try:
                draft_log.log_suno_submit_started(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    model=suno_model,
                )
                task_id = await self._submit_song_to_suno(
                    song=song,
                    batch=batch,
                    user_id=user_id,
                    model=suno_model,
                    description=description,
                )
                draft_log.log_suno_submitted(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    task_id=task_id,
                )
                submitted_count += 1
            except Exception as exc:
                await self.update_song_to_suno_failed(song.id)
                reason = str(exc) or exc.__class__.__name__
                draft_log.log_suno_submit_failed(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    reason=reason,
                    song_id=str(song.id),
                )
                self._log_suno_failure_metric(
                    batch_id=batch.id,
                    song_id=song.id,
                    error_message=reason,
                    is_retry=False,
                )
                logger.warning(
                    "Simple Suno submission failed for song %s in batch %s: %s",
                    song.id,
                    batch.id,
                    reason,
                )
                failed_count += 1

        draft_log.log_suno_batch_submit_summary(
            batch_id=str(batch.id),
            submitted=submitted_count,
            failed=failed_count,
            total=len(songs),
        )
        await self.refresh_batch_status(batch.id)
        return batch

    async def _generate_simple_album(
        self,
        *,
        user_id: str,
        profile_id: UUID | None,
        prompt: str,
        avoid: list[str],
        language: str,
        secondary_language: str | None,
    ) -> str:
        """Name the album for a Simple batch; never generate lyrics or a title."""
        # Re-read recent names here: batch creation can queue several runs in the
        # same submission, so the avoid list captured by the caller may be stale.
        recent = await self._recent_album_names(user_id)
        avoid = list(dict.fromkeys([*avoid, *recent]))
        fallback = self._distinct_fallback_album(
            self._fallback_simple_album(prompt), avoid
        )
        if self._ai_routing_service is None or self._generation_service is None:
            return fallback
        try:
            from platform_api.ai.parsing.response_parser import parse_string_field
            from platform_api.ai.purposes.metadata_text import (
                is_valid_metadata_name,
                sanitize_metadata_name,
            )
            from platform_api.services.generation_service import (
                MAX_ALBUM_ATTEMPTS,
                build_album_slot_prompts,
            )

            routing = await self._resolve_draft_routing()
            provider = str(getattr(routing.album, "provider", "") or "").strip() or "deepseek"
            sub_model = str(getattr(routing.album, "sub_model", "") or "").strip() or None
            chain = await self._text_slot_provider_chain(
                "album", provider=provider, model=sub_model
            )
            if self._enforcement_service is not None and profile_id is not None:
                try:
                    await self._enforcement_service.check_and_deduct(
                        UUID(user_id),
                        profile_id,
                        "album",
                        provider,
                        sub_model=sub_model,
                    )
                except Exception:
                    # Naming must not block a paid Suno batch; use the fallback.
                    return fallback

            system, user = build_album_slot_prompts(
                user_context=prompt or "Instrumental electronic music.",
                avoid_albums=avoid,
                language=language,
                secondary_language=secondary_language,
            )
            if avoid:
                user = (
                    f"{user}\n\nAvoid these album names: {', '.join(avoid)}. "
                    "Create a distinct name with different wording."
                )
            for attempt in range(1, MAX_ALBUM_ATTEMPTS + 1):
                try:
                    raw = await self._generation_service.generate_text(
                        system_prompt=system,
                        user_prompt=user,
                        provider=provider,
                        model=sub_model or "",
                        temperature=0.85,
                        max_tokens=256,
                        prefer_json=True,
                        provider_chain=chain,
                    )
                except Exception:
                    continue
                candidate = sanitize_metadata_name(
                    parse_string_field(raw, "album"), field="album"
                )
                if not candidate or not is_valid_metadata_name(candidate, field="album"):
                    continue
                if any(self._album_names_equal(candidate, name) for name in avoid):
                    continue
                return candidate.strip()
        except Exception:
            logger.debug("Simple album generation failed; using fallback", exc_info=True)
        return fallback

    @staticmethod
    def _fallback_simple_album(prompt: str, variant: int = 0) -> str:
        # A description prompt often carries JSON punctuation or literal
        # booleans; those became album names like "Neon Pulse JSON".
        stop_words = {"json", "true", "false", "null", "undefined"}
        words = [
            word
            for word in re.findall(r"[A-Za-z0-9']+", str(prompt or ""))
            if word.lower() not in stop_words
        ][:3]
        base = " ".join(word.capitalize() for word in words).strip() or "Untitled Album"
        if variant:
            base = f"{base} Vol. {variant + 1}"
        return base[:80]

    async def _recent_album_names(
        self, user_id: str, *, days: int = 60, limit: int = 40
    ) -> list[str]:
        """Album names this user already has, so Simple naming can avoid repeats.

        Before this the OK album was generated with an empty avoid list, so the
        same description kept producing the same name (for example "Neon
        Afterglow" nine times in two weeks).
        """
        try:
            pool = self._db_pool()
            if pool is None:
                raise RuntimeError("batch repository has no pool")
            rows = await pool.fetch(
                """
                SELECT ok_album, alt_album
                FROM batches
                WHERE user_id = $1
                  AND created_at > now() - make_interval(days => $2)
                ORDER BY created_at DESC
                LIMIT $3
                """,
                UUID(user_id),
                days,
                limit,
            )
        except Exception:
            logger.debug("Could not read recent album names for %s", user_id, exc_info=True)
            return []
        names: list[str] = []
        for row in rows:
            for key in ("ok_album", "alt_album"):
                try:
                    value = str(row[key] or "").strip()
                except Exception:
                    continue
                if value and not any(self._album_names_equal(value, seen) for seen in names):
                    names.append(value)
        return names

    @staticmethod
    def _varied_simple_description(description: str, index: int) -> str:
        """Give each Simple track its own angle so Suno cannot converge."""
        base = str(description or "").strip()
        if not base:
            return base
        angle = _SIMPLE_SONG_ANGLES[index % len(_SIMPLE_SONG_ANGLES)]
        return f"{base}\n\nSong angle (unique to this track): {angle}"

    def _distinct_fallback_album(self, base: str, avoid: list[str]) -> str:
        """Keep the offline fallback distinct instead of repeating the same name."""
        candidate = base
        for index in range(2, 51):
            if not any(self._album_names_equal(candidate, name) for name in avoid):
                return candidate[:80]
            candidate = f"{base} Vol. {index}"
        return f"{base} {uuid4().hex[:4]}"[:80]

    # ------------------------------------------------------------------
    # Get Batch Status (Requirement 13.5)
    # ------------------------------------------------------------------

    async def get_batch_status(
        self, batch_id: str, user_id: str
    ) -> dict[str, Any]:
        """Get batch status with all counters.

        Args:
            batch_id: The string UUID of the batch.
            user_id: The string UUID of the requesting user.

        Returns:
            Dict with batch_id and all status counters.

        Raises:
            NotFoundError: If batch doesn't exist or doesn't belong to user.
        """
        batch = await self._batch_repo.get_batch_for_user(
            UUID(batch_id), UUID(user_id)
        )
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": batch_id},
            )

        counters = await self._batch_repo.get_batch_status_counters(batch.id)

        return {
            "batch_id": str(batch.id),
            "status": batch.status,
            "ok_run_dir": batch.ok_run_dir,
            "alt_run_dir": batch.alt_run_dir,
            **counters,
        }

    async def get_batch_for_user(self, *, batch_id: UUID, user_id: UUID) -> Batch | None:
        return await self._batch_repo.get_batch_for_user(batch_id, user_id)

    # ------------------------------------------------------------------
    # Orchestrate Draft Generation (Requirements 13.2, 13.3, 13.4)
    # ------------------------------------------------------------------

    async def _generate_song_draft(
        self,
        *,
        batch_id: UUID,
        user_id: str,
        song: Song,
        draft_request: DraftRequest,
        draft_routing: Any,
        channel_profile_id: UUID | None,
        use_content_pools: bool,
        unique_opening: bool,
        batch_album: str | None,
        batch_titles: list[str],
        batch_structures: list[str] | None = None,
        secondary_channel_profile_id: UUID | None = None,
    ) -> tuple[Song, str | None, list[str], list[str]]:
        """Generate a draft for one song and return updated batch album/title/structure context."""
        from platform_api.services.ai_structure_diversity import (
            choose_ai_structure_seed,
            structure_fingerprint_from_lyrics,
        )
        from platform_api.services.generation_service import STRUCTURE_MODE_AI_FREE

        claimed_items: list[ClaimedPoolItem] = []
        draft_charged = 0
        draft_list_units = 0
        draft_billed_slots = 0
        draft_billing_applied = False
        secondary_draft_attributed = False
        structures = list(batch_structures or [])
        try:
            prepared_request = await self._resolve_song_prompt_content(song, draft_request)
            if batch_album:
                prepared_request = replace(prepared_request, forced_album=batch_album)
            if batch_titles:
                prepared_request = replace(
                    prepared_request,
                    avoid_titles=[*prepared_request.avoid_titles, *batch_titles],
                )
            if prepared_request.structure_mode == STRUCTURE_MODE_AI_FREE:
                seed = choose_ai_structure_seed(
                    genres=getattr(prepared_request, "description_genres", None) or [],
                    batch_index=int(song.batch_index or 0),
                    avoid_fingerprints=structures,
                )
                prepared_request = replace(
                    prepared_request,
                    preferred_structure_layout=seed.layout_block,
                    avoid_structures=[*structures],
                )

            if use_content_pools:
                reservation_token = str(uuid4())
                reservation_owner = f"{user_id}:{batch_id}:{song.batch_index}"
                title_item = await claim_pool_item(
                    kind="titles",
                    reservation_owner=reservation_owner,
                    reservation_token=reservation_token,
                )
                claimed_items.append(title_item)
                album_item: ClaimedPoolItem | None = None
                if not batch_album:
                    album_item = await claim_pool_item(
                        kind="albums",
                        reservation_owner=reservation_owner,
                        reservation_token=reservation_token,
                    )
                    claimed_items.append(album_item)
                opening_item: ClaimedPoolItem | None = None
                if unique_opening:
                    opening_item = await claim_pool_item(
                        kind="openings",
                        reservation_owner=reservation_owner,
                        reservation_token=reservation_token,
                    )
                    claimed_items.append(opening_item)

                forced_opening = (
                    build_forced_opening_text(
                        line1=opening_item.text,
                        line2=opening_item.secondary_text,
                    )
                    if opening_item is not None
                    else prepared_request.forced_opening
                )
                prepared_request = replace(
                    prepared_request,
                    title_seed=title_item.text,
                    album_seed=album_item.text if album_item is not None else None,
                    forced_opening=forced_opening or None,
                )

            prepared_request = replace(
                prepared_request,
                batch_id=str(batch_id),
                song_number=song.batch_index + 1,
                song_id=str(song.id),
            )

            draft_billed_slots = 0
            draft_slot_charges: list[tuple[str, int]] = []
            if self._enforcement_service is not None:
                (
                    draft_charged,
                    draft_list_units,
                    draft_billed_slots,
                    draft_slot_charges,
                ) = await self._deduct_split_draft_billing(
                    user_id=user_id,
                    channel_profile_id=channel_profile_id,
                    draft_routing=draft_routing,
                    draft_request=prepared_request,
                )
                draft_billing_applied = True
                if (
                    draft_billed_slots > 0
                    and secondary_channel_profile_id is not None
                    and secondary_channel_profile_id != channel_profile_id
                ):
                    attribute = getattr(
                        self._enforcement_service,
                        "attribute_secondary_daily_usage",
                        None,
                    )
                    if attribute is not None:
                        await attribute(
                            UUID(user_id),
                            secondary_channel_profile_id,
                            "draft",
                            count=int(draft_billed_slots),
                        )
                        secondary_draft_attributed = True

            executed_slots: dict[str, tuple[str, str]] = {}
            draft = await self._generation_service.submit_draft(
                user_id,
                prepared_request,
                provider=draft_routing.lyric.provider,
                model=draft_routing.lyric.sub_model or "",
                draft_routing=draft_routing,
                billing_context=DraftBillingContext(
                    source="batch",
                    batch_id=str(batch_id),
                    song_id=str(song.id),
                    batch_index=song.batch_index,
                ),
                skip_pricing=self._enforcement_service is not None,
                executed_out=executed_slots,
            )

            if draft_slot_charges and self._enforcement_service is not None:
                routed_by_slot = {
                    "lyric": (
                        str(draft_routing.lyric.provider),
                        draft_routing.lyric.sub_model,
                    ),
                    "title": (
                        str(draft_routing.title.provider),
                        draft_routing.title.sub_model,
                    ),
                    "album": (
                        str(draft_routing.album.provider),
                        draft_routing.album.sub_model,
                    ),
                }
                for operation, charged_slot in draft_slot_charges:
                    executed = executed_slots.get(operation)
                    if charged_slot <= 0 or not executed:
                        continue
                    routed_provider, routed_model = routed_by_slot.get(
                        operation, (None, None)
                    )
                    try:
                        await self._enforcement_service.settle_text_charge(
                            user_id=UUID(user_id),
                            operation_type=operation,
                            charged_units=int(charged_slot),
                            routed_provider=routed_provider,
                            routed_model=routed_model,
                            executed_provider=executed[0],
                            executed_model=executed[1],
                        )
                    except Exception:
                        logger.debug(
                            "Batch draft settle failed for %s", operation,
                            exc_info=True,
                        )

            if use_content_pools and claimed_items:
                for item in claimed_items:
                    await finalize_pool_item(item=item)
                claimed_items = []

            album = str(draft.album or "").strip()
            if not batch_album and album:
                batch_album = album
            elif batch_album:
                album = batch_album
                draft = SongDraft(title=draft.title, album=album, lyrics=draft.lyrics)

            title = str(draft.title or "").strip()
            if title:
                batch_titles = [*batch_titles, title]
            fingerprint = structure_fingerprint_from_lyrics(str(draft.lyrics or ""))
            if fingerprint and fingerprint not in structures:
                structures = [*structures, fingerprint]

            await self._batch_repo.update_song_draft(
                song.id, draft.title, album, draft.lyrics
            )
            song.title = draft.title
            song.album = album
            song.lyrics = draft.lyrics
            song.status = SONG_STATUS_DRAFT_READY

            logger.info(
                "Draft generated for song %s (batch %s, index %d): '%s'",
                song.id,
                batch_id,
                song.batch_index,
                draft.title,
            )
            return song, batch_album, batch_titles, structures
        except Exception as exc:
            if claimed_items:
                await release_claimed_items(claimed_items)
            if draft_billing_applied and self._enforcement_service is not None:
                # Drafts never burn song units; still refund wallet and mark
                # plan_allowance failures as platform-absorbed COGS.
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        channel_profile_id,
                        "lyric",
                        str(draft_routing.lyric.provider),
                        charged_credit_units=draft_charged,
                        sub_model=draft_routing.lyric.sub_model,
                        reason="draft_generation_failed",
                        ref_id=str(song.id),
                        list_credit_units=draft_list_units or None,
                        prior_ledger_recorded=True,
                        count=max(1, int(draft_billed_slots or 1)),
                    )
                    if secondary_draft_attributed and secondary_channel_profile_id is not None:
                        release = getattr(
                            self._enforcement_service,
                            "release_operation_quota",
                            None,
                        )
                        if release is not None:
                            await release(
                                user_id=UUID(user_id),
                                channel_profile_id=secondary_channel_profile_id,
                                operation_type="draft",
                                count=max(1, int(draft_billed_slots or 1)),
                            )
                except Exception:
                    logger.exception(
                        "Failed to refund draft billing for song %s after draft failure.",
                        song.id,
                    )
            await self._batch_repo.update_song_status(song.id, SONG_STATUS_DRAFT_FAILED)
            song.status = SONG_STATUS_DRAFT_FAILED
            logger.warning(
                "Draft generation failed for song %s (batch %s, index %d): %s",
                song.id,
                batch_id,
                song.batch_index,
                str(exc),
            )
            draft_log.log_song_draft_failed(
                batch_id=str(batch_id),
                song_number=song.batch_index + 1,
                reason=str(exc),
                song_id=str(song.id),
            )
            raise

    async def _resolve_draft_routing(self) -> Any:
        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})
        routing = await self._ai_routing_service.resolve("lyric")
        title_routing = await self._ai_routing_service.resolve("title")
        album_routing = await self._ai_routing_service.resolve("album")
        from platform_api.ai.purposes.draft_routing import build_draft_routing

        return build_draft_routing(routing, title_routing, album_routing)

    async def _text_slot_provider_chain(
        self,
        operation: str,
        *,
        provider: str,
        model: str | None,
    ) -> list[tuple[str, str]]:
        """Resolve title/album text fallback chain (same as draft generation)."""
        if self._ai_routing_service is not None:
            chain = await self._ai_routing_service.resolve_text_chain(operation)
            if chain:
                return [(item.provider, item.sub_model or "") for item in chain]
        return [(provider, str(model or ""))]

    @staticmethod
    def _album_names_equal(left: str, right: str) -> bool:
        return str(left or "").strip().lower() == str(right or "").strip().lower()

    @staticmethod
    def _fallback_distinct_album(ok_album: str) -> str:
        """Deterministic Secondary name when pool/LLM cannot produce a distinct album."""
        base = str(ok_album or "").strip() or "Album"
        for suffix in (" II", " Alt", " Remix", " Dual"):
            candidate = f"{base}{suffix}"
            if not BatchService._album_names_equal(candidate, base):
                return candidate
        return f"{base} {uuid4().hex[:4]}"

    @staticmethod
    def _channel_album_label(batch: Batch, channel_role: ChannelRole) -> str:
        if channel_role == ChannelRole.ALT:
            return str(batch.alt_album or "").strip()
        return str(batch.ok_album or "").strip()

    async def _generate_distinct_alt_album(
        self,
        *,
        ok_album: str,
        album_seed: str | None,
        draft_request: DraftRequest,
        draft_routing: Any,
    ) -> str:
        """Polish pool seed (or generate) a Secondary album that differs from Primary."""
        from platform_api.ai.parsing.response_parser import parse_string_field
        from platform_api.ai.purposes.metadata_text import (
            is_valid_metadata_name,
            sanitize_metadata_name,
        )
        from platform_api.services.generation_service import (
            MAX_ALBUM_ATTEMPTS,
            build_album_slot_prompts,
        )

        user_context = str(draft_request.description or "").strip() or "Instrumental electronic music."
        avoid = [ok_album, *(draft_request.avoid_albums or [])]
        seed = str(album_seed or "").strip() or None
        if seed and self._album_names_equal(seed, ok_album):
            seed = None
        album_system, album_user = build_album_slot_prompts(
            user_context=user_context,
            album_seed=seed,
            avoid_albums=avoid,
            language=draft_request.language,
            secondary_language=draft_request.secondary_language,
        )
        album_user = (
            f"{album_user}\n\n"
            f'The Primary album is "{ok_album}". '
            "Create a distinct Secondary album name with different wording."
        )
        last_failure = "Failed to generate a distinct secondary album name."
        for attempt in range(1, MAX_ALBUM_ATTEMPTS + 1):
            album_raw = await self._generation_service.generate_text(
                system_prompt=album_system,
                user_prompt=album_user,
                provider=draft_routing.album.provider,
                model=draft_routing.album.sub_model or "",
                temperature=min(1.0, 0.8 + (attempt - 1) * 0.05),
                max_tokens=256,
                prefer_json=True,
            )
            album = sanitize_metadata_name(parse_string_field(album_raw, "album"), field="album")
            if not album or not is_valid_metadata_name(album, field="album"):
                last_failure = f"Invalid secondary album on attempt {attempt}"
                continue
            if self._album_names_equal(album, ok_album):
                last_failure = f"Secondary album matched Primary on attempt {attempt}"
                continue
            return album.strip()
        if seed and not self._album_names_equal(seed, ok_album):
            return seed
        raise RuntimeError(last_failure)

    async def _resolve_alt_channel_album(
        self,
        *,
        batch: Batch,
        user_id: str,
        ok_album: str,
        use_content_pools: bool,
        draft_request: DraftRequest,
        draft_routing: Any,
    ) -> str:
        existing = str(batch.alt_album or "").strip()
        if existing and not self._album_names_equal(existing, ok_album):
            return existing
        if not batch.alt_profile_id:
            return ""

        album_seed: str | None = None
        if use_content_pools:
            reservation_owner = f"{user_id}:{batch.id}:alt-album"
            try:
                alt_item = await claim_pool_item(
                    kind="albums",
                    reservation_owner=reservation_owner,
                    avoid_texts=[ok_album],
                )
                await finalize_pool_item(item=alt_item)
                candidate = str(alt_item.text or "").strip()
                if candidate and not self._album_names_equal(candidate, ok_album):
                    album_seed = candidate
            except Exception as exc:
                logger.warning(
                    "Secondary album pool claim failed for batch %s: %s",
                    batch.id,
                    exc,
                )

        try:
            return await self._generate_distinct_alt_album(
                ok_album=ok_album,
                album_seed=album_seed,
                draft_request=draft_request,
                draft_routing=draft_routing,
            )
        except Exception:
            if album_seed and not self._album_names_equal(album_seed, ok_album):
                return album_seed
            return self._fallback_distinct_album(ok_album)

    async def _persist_batch_channel_albums(
        self,
        *,
        batch_id: UUID,
        user_id: str,
        successful_songs: list[Song],
        use_content_pools: bool,
        draft_requests: list[Any],
        draft_routing: Any,
        channel_profile_id: UUID | None,
    ) -> Batch | None:
        if not successful_songs:
            return None
        batch = await self._batch_repo.get_batch_by_id(batch_id)
        if batch is None:
            return None

        locked_ok = str(getattr(batch, "ok_album", None) or "").strip()
        locked_alt = str(getattr(batch, "alt_album", None) or "").strip()
        has_alt_profile = bool(getattr(batch, "alt_profile_id", None))
        # Albums already locked — reuse without regenerating.
        if locked_ok and (locked_alt or not has_alt_profile):
            batch.ok_album = locked_ok
            batch.alt_album = locked_alt or None
            return batch

        candidate_ok = locked_ok or str(successful_songs[0].album or "").strip()
        if not candidate_ok:
            return batch

        candidate_alt = locked_alt
        if has_alt_profile and (
            not candidate_alt or self._album_names_equal(candidate_alt, candidate_ok)
        ):
            draft_request = draft_requests[getattr(successful_songs[0], "batch_index", 0)]
            try:
                candidate_alt = await self._resolve_alt_channel_album(
                    batch=batch,
                    user_id=user_id,
                    ok_album=candidate_ok,
                    use_content_pools=use_content_pools,
                    draft_request=draft_request,
                    draft_routing=draft_routing,
                )
            except Exception as exc:
                logger.warning(
                    "Secondary album resolution failed for batch %s: %s",
                    batch_id,
                    exc,
                )
                candidate_alt = self._fallback_distinct_album(candidate_ok)

        if candidate_alt and self._album_names_equal(candidate_alt, candidate_ok):
            candidate_alt = self._fallback_distinct_album(candidate_ok)

        ok_album, alt_album = await self._batch_repo.claim_batch_channel_albums(
            batch_id,
            ok_album=candidate_ok,
            alt_album=candidate_alt or None,
        )

        batch.ok_album = str(ok_album or candidate_ok).strip() or None
        batch.alt_album = str(alt_album or "").strip() or None
        return batch

    async def orchestrate_drafts(
        self,
        batch_id: UUID,
        user_id: str,
        draft_requests: list[Any],
        *,
        channel_profile_id: UUID | None = None,
        use_content_pools: bool = False,
        unique_opening: bool = False,
    ) -> list[Song]:
        """Orchestrate draft generation for all songs in a batch.

        Generates drafts for each song sequentially, handling partial
        failures: failed drafts are marked as 'draft_failed' while
        successful ones proceed.

        Args:
            batch_id: The UUID of the batch.
            user_id: The string UUID of the user.
            draft_requests: List of DraftRequest objects, one per song.

        Returns:
            List of songs with their updated statuses.
        """
        await self._batch_repo.update_batch_status(batch_id, BATCH_STATUS_PROCESSING)

        songs = await self._batch_repo.get_songs_by_batch(batch_id)
        successful_songs: list[Song] = []

        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        draft_routing = await self._resolve_draft_routing()
        batch = await self._batch_repo.get_batch_by_id(batch_id)
        secondary_channel_profile_id: UUID | None = None
        if batch is not None:
            alt_id = getattr(batch, "alt_profile_id", None)
            if isinstance(alt_id, UUID) and alt_id != channel_profile_id:
                secondary_channel_profile_id = alt_id

        batch_album: str | None = None
        batch_titles: list[str] = []
        batch_structures: list[str] = []

        for song, draft_request in zip(songs, draft_requests):
            try:
                song, batch_album, batch_titles, batch_structures = await self._generate_song_draft(
                    batch_id=batch_id,
                    user_id=user_id,
                    song=song,
                    draft_request=draft_request,
                    draft_routing=draft_routing,
                    channel_profile_id=channel_profile_id,
                    use_content_pools=use_content_pools,
                    unique_opening=unique_opening,
                    batch_album=batch_album,
                    batch_titles=batch_titles,
                    batch_structures=batch_structures,
                    secondary_channel_profile_id=secondary_channel_profile_id,
                )
                successful_songs.append(song)
            except Exception:
                continue

        if successful_songs:
            await self._persist_batch_channel_albums(
                batch_id=batch_id,
                user_id=user_id,
                successful_songs=successful_songs,
                use_content_pools=use_content_pools,
                draft_requests=draft_requests,
                draft_routing=draft_routing,
                channel_profile_id=channel_profile_id,
            )

        # Update batch status based on results
        if not successful_songs:
            await self._batch_repo.update_batch_status(batch_id, BATCH_STATUS_FAILED)
        elif len(successful_songs) < len(songs):
            await self._batch_repo.update_batch_status(batch_id, BATCH_STATUS_PARTIAL)
        else:
            # All drafts succeeded — still processing (Suno next)
            pass

        logger.info(
            "Draft orchestration complete for batch %s: %d/%d succeeded.",
            batch_id,
            len(successful_songs),
            len(songs),
        )
        draft_log.log_batch_draft_summary(
            batch_id=str(batch_id),
            succeeded=len(successful_songs),
            total=len(songs),
        )
        return songs

    async def validate_song_draft_retry(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
    ) -> None:
        """Validate ownership/status and mark the song pending before a background retry."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            raise NotFoundError(
                f"Song '{song_id}' not found in batch '{batch_id}'.",
                details={"batch_id": str(batch_id), "song_id": str(song_id)},
            )
        if song.status not in {SONG_STATUS_DRAFT_FAILED, SONG_STATUS_PENDING}:
            raise ValidationError(
                "Only songs with pending or draft_failed status can retry draft generation.",
                details={"status": song.status},
            )
        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        if song.status != SONG_STATUS_PENDING:
            await self._batch_repo.update_song_status(song_id, SONG_STATUS_PENDING)

    async def rewrite_batch_album(
        self,
        *,
        batch_id: UUID,
        user_id: str,
        role: str = "ok",
    ) -> dict[str, str]:
        """Regenerate Primary (ok) or Secondary (alt) album without changing lyrics/status."""
        from platform_api.ai.parsing.response_parser import parse_string_field
        from platform_api.ai.purposes.metadata_text import (
            is_valid_metadata_name,
            sanitize_metadata_name,
        )
        from platform_api.services.generation_service import (
            MAX_ALBUM_ATTEMPTS,
            build_album_slot_prompts,
            build_mood_writing_context,
        )

        role_key = str(role or "ok").strip().lower()
        if role_key not in {"ok", "alt"}:
            raise ValidationError(
                "Album rewrite role must be 'ok' (album 1) or 'alt' (album 2).",
                details={"role": role},
            )

        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )
        if role_key == "alt" and not batch.alt_profile_id:
            raise ValidationError(
                "This batch has no Secondary channel for album 2.",
                details={"batch_id": str(batch_id)},
            )
        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        if not songs:
            raise ValidationError(
                "Batch has no songs to anchor album rewrite.",
                details={"batch_id": str(batch_id)},
            )
        anchor = min(songs, key=lambda item: int(item.batch_index or 0))
        rewrite_ctx = await self.resolve_lyric_rewrite_context(song=anchor, batch=batch)
        mood_text = str(rewrite_ctx.get("mood") or "").strip()
        user_context = build_mood_writing_context(mood_text) or (
            str(anchor.title or "").strip() or "Instrumental electronic music."
        )

        ok_album = str(batch.ok_album or anchor.album or "").strip()
        alt_album = str(batch.alt_album or "").strip()
        avoid_candidates = [
            ok_album,
            alt_album,
            *(await self._recent_album_names(user_id)),
        ]
        avoid = [
            name
            for name in dict.fromkeys(avoid_candidates)
            if name and is_valid_metadata_name(name, field="album")
        ]

        draft_routing = await self._resolve_draft_routing()
        provider = str(getattr(draft_routing.album, "provider", "") or "").strip() or "deepseek"
        sub_model = str(getattr(draft_routing.album, "sub_model", "") or "").strip() or None
        album_chain = await self._text_slot_provider_chain(
            "album",
            provider=provider,
            model=sub_model,
        )

        charged = None
        if self._enforcement_service is not None:
            charged = await self._enforcement_service.check_and_deduct(
                UUID(user_id),
                batch.ok_profile_id,
                "album",
                provider,
                sub_model=sub_model,
            )

        album_system, album_user = build_album_slot_prompts(
            user_context=user_context,
            avoid_albums=avoid,
        )
        if role_key == "alt" and ok_album:
            album_user = (
                f"{album_user}\n\n"
                f'The Primary album is "{ok_album}". '
                "Create a distinct Secondary album name with a different wording."
            )

        new_album: str | None = None
        last_failure = "Album rewrite produced no usable name."
        try:
            for attempt in range(1, MAX_ALBUM_ATTEMPTS + 1):
                try:
                    album_raw = await self._generation_service.generate_text(
                        system_prompt=album_system,
                        user_prompt=album_user,
                        provider=draft_routing.album.provider,
                        model=draft_routing.album.sub_model or "",
                        temperature=0.85,
                        max_tokens=256,
                        prefer_json=True,
                        provider_chain=album_chain,
                    )
                except Exception as exc:
                    last_failure = f"Album LLM error on attempt {attempt}: {exc}"
                    logger.warning(last_failure)
                    continue
                candidate = sanitize_metadata_name(
                    parse_string_field(album_raw, "album"),
                    field="album",
                )
                if not candidate or not is_valid_metadata_name(candidate, field="album"):
                    last_failure = f"Album '{candidate}' failed validation on attempt {attempt}"
                    continue
                if any(candidate.lower() == item.lower() for item in avoid if item):
                    last_failure = f"Album '{candidate}' collided with existing names"
                    continue
                if role_key == "alt" and ok_album and candidate.lower() == ok_album.lower():
                    last_failure = "Secondary album matched Primary album"
                    continue
                new_album = candidate
                break
        except Exception:
            if charged is not None and self._enforcement_service is not None:
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        batch.ok_profile_id,
                        "album",
                        provider,
                        charged_credit_units=int(
                            getattr(charged, "charged_credit_units", 0) or 0
                        ),
                        sub_model=sub_model,
                        reason="album_rewrite_failed",
                        ref_id=str(batch_id),
                    )
                except Exception:
                    logger.exception("Failed to refund album rewrite for batch %s", batch_id)
            raise

        if not new_album:
            if charged is not None and self._enforcement_service is not None:
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        batch.ok_profile_id,
                        "album",
                        provider,
                        charged_credit_units=int(
                            getattr(charged, "charged_credit_units", 0) or 0
                        ),
                        sub_model=sub_model,
                        reason="album_rewrite_invalid",
                        ref_id=str(batch_id),
                    )
                except Exception:
                    logger.exception("Failed to refund album rewrite for batch %s", batch_id)
            raise ValidationError(
                f"Album rewrite failed. {last_failure}",
                details={"batch_id": str(batch_id), "role": role_key},
            )

        if role_key == "ok":
            await self._batch_repo.update_batch_channel_albums(
                batch_id,
                ok_album=new_album,
                alt_album=alt_album or None,
            )
            await self._batch_repo.update_batch_songs_album(batch_id, new_album)
        else:
            await self._batch_repo.update_batch_channel_albums(
                batch_id,
                ok_album=ok_album or None,
                alt_album=new_album,
            )

        logger.info(
            "Rewrote batch %s album role=%s -> %s",
            batch_id,
            role_key,
            new_album,
        )
        return {
            "batch_id": str(batch_id),
            "role": role_key,
            "album": new_album,
        }

    async def rewrite_song_title(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
    ) -> dict[str, str]:
        """Regenerate one song title without changing lyrics, album, or status."""
        from platform_api.ai.parsing.response_parser import parse_string_field
        from platform_api.ai.purposes.metadata_text import (
            is_valid_metadata_name,
            sanitize_metadata_name,
        )
        from platform_api.services.generation_service import (
            MAX_TITLE_ATTEMPTS,
            build_mood_writing_context,
            build_title_slot_prompts,
        )
        from platform_api.services import song_diversity_service as diversity

        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )
        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            raise NotFoundError(
                f"Song '{song_id}' not found in batch '{batch_id}'.",
                details={"batch_id": str(batch_id), "song_id": str(song_id)},
            )
        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        rewrite_ctx = await self.resolve_lyric_rewrite_context(song=song, batch=batch)
        mood_text = str(rewrite_ctx.get("mood") or "").strip()
        user_context = build_mood_writing_context(mood_text) or (
            str(song.album or batch.ok_album or "").strip() or "Instrumental electronic music."
        )
        avoid_titles = [
            str(item.title or "").strip()
            for item in songs
            if item.id != song.id and str(item.title or "").strip()
        ]
        current_title = str(song.title or "").strip()
        # Only avoid clean titles — don't feed corrupt titles into the prompt.
        avoid_titles = [
            name
            for name in avoid_titles
            if is_valid_metadata_name(name, field="title")
        ]
        title_seed = (
            current_title
            if current_title and is_valid_metadata_name(current_title, field="title")
            else None
        )
        if title_seed:
            avoid_titles.append(title_seed)
        registry_snapshot = await diversity.get_avoid_snapshot(user_id)
        avoid_titles = [
            *avoid_titles,
            *[
                title
                for title in registry_snapshot.titles
                if title.lower() not in {item.lower() for item in avoid_titles if item}
            ],
        ]

        draft_routing = await self._resolve_draft_routing()
        provider = str(getattr(draft_routing.title, "provider", "") or "").strip() or "deepseek"
        sub_model = str(getattr(draft_routing.title, "sub_model", "") or "").strip() or None
        title_chain = await self._text_slot_provider_chain(
            "title",
            provider=provider,
            model=sub_model,
        )

        charged = None
        if self._enforcement_service is not None:
            charged = await self._enforcement_service.check_and_deduct(
                UUID(user_id),
                batch.ok_profile_id,
                "title",
                provider,
                sub_model=sub_model,
            )

        title_system, title_user = build_title_slot_prompts(
            user_context=user_context,
            title_seed=title_seed,
            avoid_titles=avoid_titles,
        )
        new_title: str | None = None
        last_failure = "Title rewrite produced no usable name."
        try:
            for attempt in range(1, MAX_TITLE_ATTEMPTS + 1):
                try:
                    title_raw = await self._generation_service.generate_text(
                        system_prompt=title_system,
                        user_prompt=title_user,
                        provider=draft_routing.title.provider,
                        model=draft_routing.title.sub_model or "",
                        temperature=0.85,
                        max_tokens=256,
                        prefer_json=True,
                        provider_chain=title_chain,
                    )
                except Exception as exc:
                    last_failure = f"Title LLM error on attempt {attempt}: {exc}"
                    logger.warning(last_failure)
                    continue
                candidate = sanitize_metadata_name(
                    parse_string_field(title_raw, "title"),
                    field="title",
                )
                if not candidate or not is_valid_metadata_name(candidate, field="title"):
                    last_failure = f"Title '{candidate}' failed validation on attempt {attempt}"
                    continue
                if any(candidate.lower() == item.lower() for item in avoid_titles if item):
                    last_failure = f"Title '{candidate}' collided with existing titles"
                    continue
                registry_ok = await diversity.replace_song_text(
                    song_id=str(song_id),
                    user_id=user_id,
                    batch_id=str(batch_id),
                    kind=diversity.KIND_TITLE,
                    text=candidate,
                    source="title_rewrite",
                    provider=str(draft_routing.title.provider or ""),
                    model=str(draft_routing.title.sub_model or ""),
                )
                if not registry_ok:
                    last_failure = (
                        f"Title '{candidate}' collided with the shared song registry"
                    )
                    avoid_titles.append(candidate)
                    continue
                new_title = candidate
                break
        except Exception:
            if charged is not None and self._enforcement_service is not None:
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        batch.ok_profile_id,
                        "title",
                        provider,
                        charged_credit_units=int(
                            getattr(charged, "charged_credit_units", 0) or 0
                        ),
                        sub_model=sub_model,
                        reason="title_rewrite_failed",
                        ref_id=str(song_id),
                    )
                except Exception:
                    logger.exception("Failed to refund title rewrite for song %s", song_id)
            raise

        if not new_title:
            if charged is not None and self._enforcement_service is not None:
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        batch.ok_profile_id,
                        "title",
                        provider,
                        charged_credit_units=int(
                            getattr(charged, "charged_credit_units", 0) or 0
                        ),
                        sub_model=sub_model,
                        reason="title_rewrite_invalid",
                        ref_id=str(song_id),
                    )
                except Exception:
                    logger.exception("Failed to refund title rewrite for song %s", song_id)
            raise ValidationError(
                f"Title rewrite failed. {last_failure}",
                details={"song_id": str(song_id)},
            )

        await self._batch_repo.update_song_title_keep_status(song_id, new_title)
        logger.info("Rewrote song %s title -> %s", song_id, new_title)
        return {
            "batch_id": str(batch_id),
            "song_id": str(song_id),
            "title": new_title,
        }

    async def delete_failed_batch(
        self,
        *,
        batch_id: UUID,
        user_id: str,
        force: bool = False,
    ) -> dict[str, Any]:
        """Hard-delete a user-owned batch.

        Default keeps the safety check. ``force`` is the desktop confirmation for
        deleting a batch with pending/successful Suno audio or a partial render.
        """
        owner_id = UUID(user_id)
        batch = await self._batch_repo.get_batch_for_user(batch_id, owner_id)
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, owner_id)
        if not force:
            ok, reason = batch_songs_are_user_deletable(songs)
            if not ok:
                raise ValidationError(
                    reason or "Batch cannot be deleted.",
                    details={
                        "batch_id": str(batch_id),
                        "statuses": [str(song.status or "") for song in songs],
                    },
                )

        draft_failed_count = sum(
            1
            for song in songs
            if str(song.status or "").strip().lower() == SONG_STATUS_DRAFT_FAILED
        )
        draft_quota_released = 0
        if (
            draft_failed_count > 0
            and self._enforcement_service is not None
            and LEGACY_DRAFT_FAIL_LEAK_SLOTS > 0
        ):
            release = getattr(self._enforcement_service, "release_operation_quota", None)
            if release is not None:
                slots = draft_failed_count * LEGACY_DRAFT_FAIL_LEAK_SLOTS
                try:
                    await release(
                        user_id=owner_id,
                        channel_profile_id=batch.ok_profile_id,
                        operation_type="lyric",
                        count=slots,
                    )
                    draft_quota_released = slots
                except Exception:
                    logger.exception(
                        "Failed to release draft quota while deleting batch %s",
                        batch_id,
                    )

        delete_fn = getattr(self._batch_repo, "delete_batch_cascade", None)
        if delete_fn is None:
            raise ValidationError(
                "Batch delete is not available.",
                details={"batch_id": str(batch_id)},
            )
        deleted = await delete_fn(batch_id, owner_id)
        if not deleted:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        logger.info(
            "User %s deleted batch %s (songs=%d, draft_quota_released=%d)",
            user_id,
            batch_id,
            len(songs),
            draft_quota_released,
        )
        return {
            "batch_id": str(batch_id),
            "deleted": True,
            "songs_deleted": len(songs),
            "draft_quota_released": draft_quota_released,
        }

    async def _assert_song_allows_suno_retry(self, song: Song) -> None:
        """Ensure a song may submit or resubmit Suno."""
        if song.status in {SONG_STATUS_SUNO_FAILED, SONG_STATUS_DRAFT_READY}:
            return
        # A song whose finished audio is permanently gone (Suno temp link
        # expired with no durable copy) may be regenerated.
        latest_for_lost = await self._batch_repo.get_latest_suno_task_for_song(song.id)
        if latest_for_lost is not None and (
            bool(getattr(latest_for_lost, "download_unavailable_ok", False))
            or bool(getattr(latest_for_lost, "download_unavailable_alt", False))
        ):
            return
        if song.status == SONG_STATUS_SUNO_PENDING:
            latest = await self._batch_repo.get_latest_suno_task_for_song(song.id)
            if latest is not None and is_suno_failure_status(latest.status):
                return
            if latest is not None and is_suno_pending_status(latest.status):
                raise ValidationError(
                    "Suno is still in progress for this song. Wait for it to finish before retrying.",
                    details={
                        "status": song.status,
                        "suno_task_status": str(latest.status or ""),
                    },
                )
        raise ValidationError(
            "Only songs with draft_ready or suno_failed status can submit Suno.",
            details={"status": song.status},
        )

    async def validate_song_suno_retry(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
        lyrics_override: str | None = None,
        title_override: str | None = None,
    ) -> None:
        """Validate ownership/status before a background Suno retry."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            raise NotFoundError(
                f"Song '{song_id}' not found in batch '{batch_id}'.",
                details={"batch_id": str(batch_id), "song_id": str(song_id)},
            )
        await self._assert_song_allows_suno_retry(song)
        from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

        # Simple mode has no local draft by design: title and lyrics only exist
        # after Suno returns. Requiring them here rejected every retry of a
        # song whose first Suno call failed, which is exactly when a retry is
        # needed. The description is the payload instead.
        is_simple = str(getattr(batch, "structure_mode", "") or "") == STRUCTURE_MODE_SUNO
        title = str(title_override if title_override is not None else song.title or "").strip()
        lyrics = str(lyrics_override if lyrics_override is not None else song.lyrics or "").strip()
        if not is_simple and (not title or not lyrics):
            raise ValidationError(
                "Song draft is incomplete. Retry draft generation first.",
                details={"song_id": str(song_id)},
            )

        # Fail fast when the account cannot pay for a Suno generation, instead of
        # enqueueing a job guaranteed to fail on insufficient credits (desktops were
        # retrying failed songs on 0-credit accounts in a loop).
        if self._enforcement_service is not None:
            routing_music = await self._ai_routing_service.resolve("music")
            music_provider = str(getattr(routing_music, "provider", "") or "").strip()
            suno_model = await self._resolve_suno_model(batch.user_id)
            suno_price = await self._pricing_service.get_price(
                music_provider,
                "music",
                self._normalize_suno_pricing_model(suno_model),
            )
            await self._enforcement_service.preflight_quotas_and_balance(
                UUID(user_id),
                batch.ok_profile_id,
                "music",
                min_credits=int(suno_price),
            )

    async def latest_suno_failure_hint(self, song_id: UUID) -> str | None:
        """Return the latest Suno rejection message for rewrite context."""
        from platform_api.services.suno_status_messages import is_suno_failure_status

        latest = await self._batch_repo.get_latest_suno_task_for_song(song_id)
        if latest is None or not is_suno_failure_status(latest.status):
            return None
        message = str(latest.error_message or "").strip()
        return message or None

    async def fanout_draft_jobs(
        self,
        *,
        job_queue: Any,
        batch_id: UUID,
        user_id: str,
    ) -> int:
        """Mark batch processing and enqueue one ``draft`` job per pending song.

        Fair multi-tenant scheduling: worker drains per-song jobs interleaved with
        other users instead of holding one ``execute_batch`` for the whole album.
        """
        from platform_api.services.job_types import (
            JOB_DRAFT,
            JOB_EXECUTE_SIMPLE_BATCH,
            PRI_EXECUTE_BATCH,
            draft_priority_for_index,
        )

        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            logger.warning(
                "Skipping draft fan-out because batch %s was not found for user %s.",
                batch_id,
                user_id,
            )
            return 0

        from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

        if str(getattr(batch, "structure_mode", "") or "") == STRUCTURE_MODE_SUNO:
            # Simple mode is prompt-only: no drafts, no LLM title/lyrics. Hand the
            # whole batch to the Suno stage executor.
            await self._batch_repo.update_batch_status(batch.id, BATCH_STATUS_PROCESSING)
            await job_queue.enqueue(
                user_id=UUID(user_id),
                batch_id=batch.id,
                job_type=JOB_EXECUTE_SIMPLE_BATCH,
                payload={
                    "batch_id": str(batch.id),
                    "user_id": user_id,
                },
                priority=PRI_EXECUTE_BATCH,
            )
            return 1

        songs = await self._batch_repo.get_songs_by_batch(batch.id)
        await self._batch_repo.update_batch_status(batch.id, BATCH_STATUS_PROCESSING)
        draft_log.log_batch_execution_started(
            batch_id=str(batch.id),
            song_count=len(songs),
        )
        enqueued = 0
        for song in sorted(songs, key=lambda item: int(item.batch_index or 0)):
            if song.status not in {SONG_STATUS_PENDING, SONG_STATUS_DRAFT_FAILED}:
                continue
            priority = draft_priority_for_index(int(song.batch_index or 0))
            await job_queue.enqueue(
                user_id=UUID(user_id),
                batch_id=batch.id,
                song_id=song.id,
                job_type=JOB_DRAFT,
                payload={
                    "batch_id": str(batch.id),
                    "song_id": str(song.id),
                    "user_id": user_id,
                },
                priority=priority,
            )
            enqueued += 1
        if enqueued == 0:
            await self.refresh_batch_status(batch.id)
        return enqueued

    async def retry_song_draft(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
        submit_suno: bool = True,
    ) -> Song:
        """Retry draft generation for a single failed song in a batch."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

        # Simple batches never run the draft pipeline. Accepting a draft retry
        # here would let one click write a local title and lyrics onto a song
        # that Suno is supposed to write, and the callback only backfills empty
        # fields, so the song could never return to description mode.
        if str(getattr(batch, "structure_mode", "") or "") == STRUCTURE_MODE_SUNO:
            raise ValidationError(
                "Simple batches have no draft step. Retry the Suno submission instead.",
                details={
                    "batch_id": str(batch_id),
                    "structure_mode": STRUCTURE_MODE_SUNO,
                },
            )

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            raise NotFoundError(
                f"Song '{song_id}' not found in batch '{batch_id}'.",
                details={"batch_id": str(batch_id), "song_id": str(song_id)},
            )
        if song.status not in {SONG_STATUS_DRAFT_FAILED, SONG_STATUS_PENDING}:
            raise ValidationError(
                "Only songs with pending or draft_failed status can retry draft generation.",
                details={"status": song.status},
            )

        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        draft_routing = await self._resolve_draft_routing()
        use_content_pools, unique_opening = await self._load_music_pool_settings(user_id)

        # Parallel drafts may invent titles/lyrics, but Album 1 is batch-locked.
        from platform_api.services.ai_structure_diversity import (
            structure_fingerprint_from_lyrics,
        )

        batch_album = str(batch.ok_album or "").strip() or None
        batch_titles: list[str] = []
        batch_structures: list[str] = []
        for sibling in songs:
            if sibling.id == song_id:
                continue
            if sibling.title:
                batch_titles.append(str(sibling.title))
            if batch_album is None and sibling.album:
                batch_album = str(sibling.album)
            fingerprint = structure_fingerprint_from_lyrics(str(sibling.lyrics or ""))
            if fingerprint and fingerprint not in batch_structures:
                batch_structures.append(fingerprint)

        recent_albums = await self._recent_album_names(user_id)
        draft_requests = self._build_draft_requests(batch, avoid_albums=recent_albums)
        draft_request = draft_requests[song.batch_index]

        if song.status != SONG_STATUS_PENDING:
            await self._batch_repo.update_song_status(song_id, SONG_STATUS_PENDING)
            song.status = SONG_STATUS_PENDING

        async def generate_and_lock_albums() -> tuple[Song, Batch]:
            nonlocal song, batch, batch_album, draft_requests, draft_request
            song, batch_album, _batch_titles, _batch_structures = await self._generate_song_draft(
                batch_id=batch_id,
                user_id=user_id,
                song=song,
                draft_request=draft_request,
                draft_routing=draft_routing,
                channel_profile_id=batch.ok_profile_id,
                use_content_pools=use_content_pools,
                unique_opening=unique_opening,
                batch_album=batch_album,
                batch_titles=batch_titles,
                batch_structures=batch_structures,
            )
            album = str(song.album or batch_album or "").strip()
            if not album:
                return song, batch
            batch = (
                await self._persist_batch_channel_albums(
                    batch_id=batch.id,
                    user_id=user_id,
                    successful_songs=[song],
                    use_content_pools=use_content_pools,
                    draft_requests=draft_requests,
                    draft_routing=draft_routing,
                    channel_profile_id=batch.ok_profile_id,
                )
                or batch
            )
            ok_album = str(batch.ok_album or album).strip()
            alt_album = str(batch.alt_album or "").strip() or None
            # Stick every song to the locked Primary album even if this draft raced.
            if ok_album and not self._album_names_equal(str(song.album or ""), ok_album):
                await self._batch_repo.update_song_draft(
                    song.id,
                    str(song.title or "").strip() or "Untitled",
                    ok_album,
                    str(song.lyrics or ""),
                )
                song.album = ok_album
            batch = await self._assign_batch_run_directories_if_needed(
                batch,
                ok_album=ok_album,
                alt_album=alt_album,
            )
            # Always re-read dirs so Suno stamps the locked batch folders, not a race loser.
            refreshed = await self._batch_repo.get_batch_by_id(batch.id)
            if refreshed is not None:
                batch = refreshed
            batch_album = str(batch.ok_album or ok_album).strip() or None
            return song, batch

        needs_album_lock = not str(batch.ok_album or "").strip() or (
            bool(batch.alt_profile_id) and not str(batch.alt_album or "").strip()
        )
        if needs_album_lock:
            generated_inside_lock = False
            # Serialize first-album naming per user. Parallel draft workers for
            # several batches in one submission would otherwise all read the
            # same recent-name list before any of them persisted its album.
            async with self._album_naming_lock(user_id):
                fresh = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
                if fresh is not None:
                    batch = fresh
                    batch_album = str(batch.ok_album or "").strip() or batch_album
                still_needs_lock = not str(batch.ok_album or "").strip() or (
                    bool(batch.alt_profile_id)
                    and not str(batch.alt_album or "").strip()
                )
                if still_needs_lock:
                    recent_albums = await self._recent_album_names(user_id)
                    draft_requests = self._build_draft_requests(
                        batch, avoid_albums=recent_albums
                    )
                    draft_request = draft_requests[song.batch_index]
                    await generate_and_lock_albums()
                    generated_inside_lock = True
            if not generated_inside_lock:
                # Another worker named the albums while this job waited for the
                # lock, so this draft can run in parallel with the rest.
                recent_albums = await self._recent_album_names(user_id)
                draft_requests = self._build_draft_requests(
                    batch, avoid_albums=recent_albums
                )
                draft_request = draft_requests[song.batch_index]
                await generate_and_lock_albums()
        else:
            await generate_and_lock_albums()

        if submit_suno and batch.auto_gsuno:
            title = str(song.title or "").strip() or "Untitled"
            try:
                suno_model = await self._resolve_suno_model(batch.user_id)
                draft_log.log_suno_submit_started(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    model=suno_model,
                )
                task_id = await self._submit_song_to_suno(
                    song=song,
                    batch=batch,
                    user_id=user_id,
                    model=suno_model,
                )
                draft_log.log_suno_submitted(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    task_id=task_id,
                )
            except Exception as exc:
                await self.update_song_to_suno_failed(song.id)
                reason = str(exc) or exc.__class__.__name__
                draft_log.log_suno_submit_failed(
                    batch_id=str(batch.id),
                    song_number=song.batch_index + 1,
                    title=title,
                    reason=reason,
                    song_id=str(song.id),
                )
                self._log_suno_failure_metric(
                    batch_id=batch.id,
                    song_id=song.id,
                    error_message=reason,
                    is_retry=True,
                )
                logger.warning(
                    "Suno submission failed for retried song %s in batch %s: %s",
                    song.id,
                    batch.id,
                    reason,
                )

        await self.refresh_batch_status(batch_id)
        return song

    async def retry_song_suno(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
        title: str | None = None,
        album: str | None = None,
        lyrics: str | None = None,
    ) -> Song:
        """Retry Suno submission for a song that already has a draft."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, UUID(user_id))
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            raise NotFoundError(
                f"Song '{song_id}' not found in batch '{batch_id}'.",
                details={"batch_id": str(batch_id), "song_id": str(song_id)},
            )
        await self._assert_song_allows_suno_retry(song)

        from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

        is_simple = str(getattr(batch, "structure_mode", "") or "") == STRUCTURE_MODE_SUNO
        description = ""
        if is_simple:
            prepared = await self._resolve_song_prompt_content(
                song, self._build_draft_requests(batch)[0]
            )
            description = str(getattr(prepared, "description", "") or "").strip()

        resolved_title = str(title if title is not None else song.title or "").strip()
        resolved_album = str(album if album is not None else song.album or "").strip()
        resolved_lyrics = str(lyrics if lyrics is not None else song.lyrics or "").strip()
        if title is not None or album is not None or lyrics is not None:
            await self._batch_repo.update_song_draft(
                song_id,
                resolved_title or ("Untitled" if not description else ""),
                resolved_album,
                resolved_lyrics,
            )
            song.title = resolved_title or ("Untitled" if not description else "")
            song.album = resolved_album
            song.lyrics = resolved_lyrics
            if not description:
                from platform_api.services import song_diversity_service as diversity

                if title is not None and resolved_title:
                    await diversity.replace_song_text(
                        song_id=str(song_id),
                        user_id=user_id,
                        batch_id=str(batch_id),
                        kind=diversity.KIND_TITLE,
                        text=resolved_title,
                        source="manual_override",
                    )
                if lyrics is not None and resolved_lyrics:
                    await diversity.replace_song_text(
                        song_id=str(song_id),
                        user_id=user_id,
                        batch_id=str(batch_id),
                        kind=diversity.KIND_LYRICS,
                        text=resolved_lyrics,
                        source="manual_override",
                    )

        if not description and (not resolved_title or not resolved_lyrics):
            raise ValidationError(
                "Song draft is incomplete. Retry draft generation first.",
                details={"song_id": str(song_id)},
            )

        suno_model = await self._resolve_suno_model(batch.user_id)
        title_for_log = resolved_title or "Suno description"
        try:
            draft_log.log_suno_submit_started(
                batch_id=str(batch.id),
                song_number=song.batch_index + 1,
                title=title_for_log,
                model=suno_model,
            )
            task_id = await self._submit_song_to_suno(
                song=song,
                batch=batch,
                user_id=user_id,
                model=suno_model,
                is_retry=True,
                description=description,
            )
            draft_log.log_suno_submitted(
                batch_id=str(batch.id),
                song_number=song.batch_index + 1,
                title=title_for_log,
                task_id=task_id,
            )
        except Exception as exc:
            # A quota/cap rejection is a deferral, not a generation failure: the
            # song was never submitted and must stay retryable. Marking it
            # suno_failed hid the real reason and made desktops retry forever.
            if not isinstance(exc, QuotaExceededError):
                await self.update_song_to_suno_failed(song.id)
            reason = str(exc) or exc.__class__.__name__
            draft_log.log_suno_submit_failed(
                batch_id=str(batch.id),
                song_number=song.batch_index + 1,
                title=title_for_log,
                reason=reason,
                song_id=str(song.id),
            )
            self._log_suno_failure_metric(
                batch_id=batch.id,
                song_id=song.id,
                error_message=reason,
                is_retry=True,
            )
            logger.warning(
                "Suno retry failed for song %s in batch %s: %s",
                song.id,
                batch.id,
                reason,
            )
            raise

        await self.refresh_batch_status(batch_id)
        return song

    # ------------------------------------------------------------------
    # Track Song Status (Requirement 13.3)
    # ------------------------------------------------------------------

    async def update_song_to_suno_pending(self, song_id: UUID) -> None:
        """Mark a song as suno_pending when Suno task is submitted.

        Args:
            song_id: The UUID of the song.
        """
        await self._batch_repo.update_song_status(song_id, SONG_STATUS_SUNO_PENDING)

    async def update_song_to_suno_success(self, song_id: UUID) -> None:
        """Mark a song as suno_success when Suno task completes.

        Args:
            song_id: The UUID of the song.
        """
        await self._batch_repo.update_song_status(song_id, SONG_STATUS_SUNO_SUCCESS)

    async def update_song_to_suno_failed(self, song_id: UUID) -> None:
        """Mark a song as suno_failed when Suno task fails.

        Args:
            song_id: The UUID of the song.
        """
        await self._batch_repo.update_song_status(song_id, SONG_STATUS_SUNO_FAILED)

    # ------------------------------------------------------------------
    # Image Job Creation on Suno Completion (Requirements 13.7, 13.8)
    # ------------------------------------------------------------------

    @staticmethod
    def _resolution_orientation(resolution: str | None) -> str:
        text = str(resolution or "1920x1080").strip().lower().replace(" ", "")
        match = re.match(r"^(\d+)x(\d+)$", text)
        if match:
            width, height = int(match.group(1)), int(match.group(2))
            if width > height:
                return "landscape"
            if height > width:
                return "portrait"
            return "square"
        if text == "9x16":
            return "portrait"
        if text == "16x9":
            return "landscape"
        return text or "landscape"

    @classmethod
    def _is_portrait_resolution(cls, resolution: str | None) -> bool:
        return cls._resolution_orientation(resolution) == "portrait"

    @classmethod
    def _reel_background_resolution(cls, base_resolution: str | None) -> str | None:
        if cls._is_portrait_resolution(base_resolution):
            return None
        return "1080x1920"

    @staticmethod
    def _album_image_job_key(
        profile_id: UUID | None,
        kind: ImageKind | str,
        channel_role: ChannelRole | str,
        resolution: str | None = None,
    ) -> tuple[UUID | None, str, str, str]:
        kind_value = (kind.value if isinstance(kind, ImageKind) else str(kind)).strip().lower()
        role_value = (
            channel_role.value if isinstance(channel_role, ChannelRole) else str(channel_role)
        ).strip().upper()
        orientation = BatchService._resolution_orientation(resolution)
        return (profile_id, kind_value, role_value, orientation)

    def _pick_prompt_song(self, songs: list[Song], preferred: Song | None = None) -> Song | None:
        if preferred is not None:
            return preferred
        titled = [song for song in songs if str(song.title or "").strip()]
        if titled:
            return min(titled, key=lambda item: int(item.batch_index or 0))
        if songs:
            return min(songs, key=lambda item: int(item.batch_index or 0))
        return None

    async def create_image_jobs_for_batch(
        self,
        batch: Batch,
        *,
        prompt_song: Song | None = None,
        songs: list[Song] | None = None,
    ) -> list[ImageJob]:
        """Create shared album/channel image jobs for a batch (not per song).

        One background and/or thumbnail job per Primary/Secondary channel based on
        each profile's image_config mode. ``prompt_song`` is only used as prompt
        context / history anchor.
        """
        batch_songs = songs
        if batch_songs is None and prompt_song is None:
            batch_songs = await self._batch_repo.get_songs_by_batch(batch.id)
        song = self._pick_prompt_song(batch_songs or [], preferred=prompt_song)
        if song is None:
            logger.info(
                "Skipping image job creation for batch %s because it has no songs.",
                batch.id,
            )
            return []

        jobs: list[ImageJob] = []
        settings: dict[str, Any] = {}
        if self._settings_service is not None:
            settings = await self._settings_service.get_merged_settings(
                user_id=batch.user_id,
                include_sensitive=False,
            )

        used_samples = await self._batch_used_sample_paths(batch.id)
        existing = await self._batch_repo.get_image_jobs_by_batch(batch.id)
        existing_by_key = {
            self._album_image_job_key(
                item.profile_id,
                item.kind,
                item.channel_role,
                getattr(item, "resolution", "1920x1080"),
            ): item
            for item in existing
        }
        existing_keys = set(existing_by_key)
        used_prompt_ids = self._batch_used_prompt_ids(existing)
        used_text_ids: list[str] = []
        use_text_presets = False
        if self._thumbnail_text_library is not None:
            try:
                use_text_presets = bool(await self._thumbnail_text_library.active_count())
            except Exception:
                use_text_presets = False
        previous_batch_id = None
        get_previous = getattr(self._batch_repo, "get_previous_batch_id", None)
        if get_previous is not None:
            try:
                previous_batch_id = await get_previous(batch.user_id, batch.id)
            except Exception:
                logger.warning(
                    "Could not resolve previous batch for prompt rotation (batch %s).",
                    batch.id,
                    exc_info=True,
                )
            if not isinstance(previous_batch_id, UUID):
                previous_batch_id = None
        if batch.ok_profile_id:
            jobs.extend(
                await self._create_jobs_for_profile(
                    song=song,
                    batch=batch,
                    profile_id=batch.ok_profile_id,
                    channel_role=ChannelRole.OK,
                    settings=settings,
                    used_samples=used_samples,
                    used_prompt_ids=used_prompt_ids,
                    previous_batch_id=previous_batch_id,
                    existing_by_key=existing_by_key,
                    used_text_ids=used_text_ids,
                    use_text_presets=use_text_presets,
                )
            )
        if batch.alt_profile_id:
            jobs.extend(
                await self._create_jobs_for_profile(
                    song=song,
                    batch=batch,
                    profile_id=batch.alt_profile_id,
                    channel_role=ChannelRole.ALT,
                    settings=settings,
                    used_samples=used_samples,
                    used_prompt_ids=used_prompt_ids,
                    previous_batch_id=previous_batch_id,
                    existing_by_key=existing_by_key,
                    used_text_ids=used_text_ids,
                    use_text_presets=use_text_presets,
                )
            )

        if jobs:
            jobs = [
                job
                for job in jobs
                if self._album_image_job_key(
                    job.profile_id,
                    job.kind,
                    job.channel_role,
                    getattr(job, "resolution", "1920x1080"),
                )
                not in existing_keys
            ]

        await self._sync_batch_channel_asset_manifests(batch=batch, settings=settings)

        created: list[ImageJob] = []
        if jobs:
            created = await self._batch_repo.create_image_jobs(jobs)
            logger.info(
                "Created %d album image job(s) for batch %s (prompt song %s).",
                len(created),
                batch.id,
                song.id,
            )

        return created

    async def create_image_jobs_for_song(
        self,
        song: Song,
        batch: Batch,
    ) -> list[ImageJob]:
        """Compat wrapper: album/channel jobs anchored on the completing song."""
        return await self.create_image_jobs_for_batch(batch, prompt_song=song)

    async def _batch_used_sample_paths(self, batch_id: UUID) -> dict[ImageKind, list[str]]:
        jobs = await self._batch_repo.get_image_jobs_by_batch(batch_id)
        used: dict[ImageKind, list[str]] = {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        for job in jobs:
            input_path = str(job.input_image_path or "").strip()
            if input_path and input_path not in used[ImageKind.BACKGROUND]:
                used[ImageKind.BACKGROUND].append(input_path)
            style_path = str(job.style_reference_path or "").strip()
            if style_path and style_path not in used[ImageKind.THUMBNAIL]:
                used[ImageKind.THUMBNAIL].append(style_path)
        return used

    @staticmethod
    def _batch_used_prompt_ids(jobs: list[ImageJob]) -> dict[ImageKind, list[str]]:
        used: dict[ImageKind, list[str]] = {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        for job in jobs:
            style_id = str(getattr(job, "prompt_style_id", "") or "").strip()
            if not style_id:
                continue
            kind = (
                job.kind
                if isinstance(job.kind, ImageKind)
                else ImageKind(str(job.kind).strip().lower())
            )
            if style_id not in used[kind]:
                used[kind].append(style_id)
        return used

    async def enqueue_image_jobs_for_batches(
        self,
        user_id: str,
        batch_ids: list[str],
    ) -> int:
        created = 0
        user_uuid = UUID(user_id)

        for raw_batch_id in batch_ids:
            batch_id = UUID(raw_batch_id)
            batch = await self._batch_repo.get_batch_for_user(batch_id, user_uuid)
            if batch is None:
                continue

            songs = await self._batch_repo.get_songs_by_batch(batch.id)
            jobs = await self.create_image_jobs_for_batch(batch, songs=songs)
            created += len(jobs)

        return created

    async def create_manual_image_generation(
        self,
        *,
        user_id: str,
        kind: str,
        prompt: str | None = None,
        channel_profile_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a today-dated Not available batch + BG/TH jobs; run the clicked kind.

        Used by Image page Manual Generation when no queue row is selected.
        """
        from platform_api.exceptions import ValidationError
        from platform_api.services.image_source_mode import (
            empty_prompt_error_message,
            is_personal_reference_source,
            is_prompt_only_source,
            personal_reference_not_ready_message,
        )

        user_uuid = UUID(user_id)
        kind_value = str(kind or "").strip().lower()
        if kind_value not in {"background", "thumbnail"}:
            raise ValidationError(
                "kind must be background or thumbnail.",
                details={"kind": kind},
            )
        target_kind = (
            ImageKind.THUMBNAIL if kind_value == "thumbnail" else ImageKind.BACKGROUND
        )

        if self._settings_service is None:
            raise ValidationError("Settings service is not available.")
        settings = await self._settings_service.get_merged_settings(
            user_uuid,
            include_sensitive=False,
        )
        if self._normalize_image_source_mode(settings) == "manual":
            raise ValidationError(
                "Image source mode is User Provided. Switch Preferences to AI Generated "
                "before Manual Generation, or place files in the run folder."
            )

        if is_personal_reference_source(settings, target_kind):
            raise ValidationError(personal_reference_not_ready_message(target_kind))

        profile: Any | None = None
        if channel_profile_id:
            profile = await self._profile_repo.get_by_id_for_user(
                UUID(str(channel_profile_id)),
                user_uuid,
            )
            if profile is None:
                raise NotFoundError(
                    f"Channel profile '{channel_profile_id}' not found.",
                    details={"channel_profile_id": channel_profile_id},
                )
        else:
            profiles = await self._profile_repo.list_for_user(user_uuid)
            profile = profiles[0] if profiles else None
            if profile is None:
                raise ValidationError(
                    "Create a channel profile before Manual Generation.",
                    details={"field": "channel_profile_id"},
                )

        profile_id = UUID(str(profile.id))
        image_config = getattr(profile, "image_config", None) or {}
        today = datetime.now(timezone.utc).date()
        override_prompt = str(prompt or "").strip()
        settings_prompt = self._get_user_image_prompt(settings, target_kind)
        effective_user_prompt = override_prompt or settings_prompt
        if is_prompt_only_source(settings, target_kind) and not effective_user_prompt:
            raise ValidationError(empty_prompt_error_message(target_kind))

        batch = Batch(
            id=uuid4(),
            user_id=user_uuid,
            ok_profile_id=profile_id,
            alt_profile_id=None,
            song_count=0,
            status="manual_image",
            auto_gen_image=False,
            auto_gsuno=False,
            planned_from_date=today,
            planned_to_date=today,
            ok_album="Not available",
            alt_album=None,
        )
        await self._batch_repo.create_batch(batch)
        await self._batch_repo.update_batch_channel_albums(
            batch.id,
            ok_album="Not available",
            alt_album=None,
        )

        placeholder_song = Song(
            id=uuid4(),
            batch_id=batch.id,
            user_id=user_uuid,
            title="",
            album="Not available",
            status="manual_image",
        )
        resolution = str(
            settings.get("outputResolution")
            or settings.get("imageResolution")
            or image_config.get("resolution")
            or "1920x1080"
        )
        try:
            style_raw = settings.get("styleStrength", image_config.get("style_strength", 80))
            style_strength = float(style_raw)
            if style_strength > 1.0:
                style_strength = style_strength / 100.0
            style_strength = max(0.0, min(1.0, style_strength))
        except (TypeError, ValueError):
            style_strength = 0.8

        jobs: list[ImageJob] = []
        background_job_id = uuid4()
        thumbnail_mode = normalize_thumbnail_reference_mode(
            str(settings.get("thumbnailReferenceMode", "background_text") or "background_text")
        )
        used_prompt_ids: dict[ImageKind, list[str]] = {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        background_style: Any | None = None
        for job_kind in (ImageKind.BACKGROUND, ImageKind.THUMBNAIL):
            prompt_style = None
            thumbnail_text = ""
            if job_kind == ImageKind.BACKGROUND:
                profile_prompt = image_config.get("background_prompt", "")
                input_image_path = await self._resolve_sample_reference_path(
                    settings=settings,
                    kind=job_kind,
                )
                style_reference_path = None
                source_job_id = None
                job_id = background_job_id
            else:
                profile_prompt = image_config.get("thumbnail_prompt", "")
                input_image_path = None
                if thumbnail_mode == "background_text":
                    style_reference_path = None
                else:
                    style_reference_path = await self._resolve_sample_reference_path(
                        settings=settings,
                        kind=job_kind,
                    )
                source_job_id = background_job_id
                job_id = uuid4()

            target_override = job_kind == target_kind and bool(override_prompt)
            if target_override:
                user_prompt = override_prompt
            elif is_admin_prompt_source(settings, job_kind):
                paired_style = None
                if (
                    job_kind == ImageKind.THUMBNAIL
                    and background_style is not None
                    and self._image_prompt_library is not None
                ):
                    paired_style = await self._image_prompt_library.pick_paired_thumbnail(
                        background_sort_order=int(background_style.sort_order),
                        exclude_ids=used_prompt_ids.get(ImageKind.THUMBNAIL, []),
                        text_mode="legacy",
                    )
                if paired_style is not None:
                    prompt_style = paired_style
                    used_prompt_ids.setdefault(job_kind, []).append(prompt_style.id)
                else:
                    prompt_style = await self._pick_admin_prompt_style(
                        kind=job_kind,
                        batch=batch,
                        used_prompt_ids=used_prompt_ids,
                        previous_batch_id=None,
                        tag=(
                            str(settings.get("imageBackgroundCollection") or "").strip()
                            or None
                            if job_kind == ImageKind.BACKGROUND
                            else None
                        ),
                    )
                if job_kind == ImageKind.BACKGROUND:
                    background_style = prompt_style
                user_prompt = prompt_style.prompt_text
                if job_kind == ImageKind.THUMBNAIL:
                    thumbnail_text = self._resolve_style_text(
                        prompt_style,
                        song=placeholder_song,
                        album="Not available",
                        channel=str(getattr(profile, "name", "") or ""),
                    )
            else:
                user_prompt = (
                    effective_user_prompt
                    if job_kind == target_kind
                    else self._get_user_image_prompt(settings, job_kind)
                )

            if job_kind == ImageKind.THUMBNAIL and not thumbnail_text:
                thumbnail_text = "NEW MUSIC"

            composed = self._compose_image_prompt(
                song=placeholder_song,
                batch=batch,
                channel_role=ChannelRole.OK,
                profile_prompt=profile_prompt,
                user_prompt=user_prompt,
            )
            if job_kind == ImageKind.BACKGROUND:
                composed = enrich_background_prompt(composed, resolution=resolution)
            elif thumbnail_mode == "background_text":
                from platform_api.services.thumbnail_composite import (
                    enrich_thumbnail_background_text_prompt,
                    enrich_thumbnail_reference_prompt,
                )

                if prompt_style is not None:
                    # Legacy admin-library thumbnail prompt: force the supplied
                    # background to remain the exact base image.
                    composed = enrich_thumbnail_reference_prompt(
                        await self._themed_thumbnail_prompt(batch, composed),
                        resolution=resolution,
                    )
                else:
                    composed = enrich_thumbnail_background_text_prompt(
                        composed,
                        await self._themed_thumbnail_text(batch, thumbnail_text),
                        resolution=resolution,
                    )
            elif thumbnail_mode == "composite":
                composed = enrich_thumbnail_prompt(
                    composed,
                    prompt_only=is_prompt_only_source(settings, ImageKind.THUMBNAIL),
                    resolution=resolution,
                )
            composed = self._validate_image_prompt(composed, job_kind)
            if job_kind == target_kind and not composed.strip():
                raise ValidationError(empty_prompt_error_message(job_kind))

            jobs.append(
                ImageJob(
                    id=job_id,
                    song_id=None,
                    user_id=user_uuid,
                    batch_id=batch.id,
                    profile_id=profile_id,
                    kind=job_kind,
                    channel_role=ChannelRole.OK,
                    prompt=composed or None,
                    provider=await self._routed_image_provider(
                        "thumbnail_image"
                        if job_kind == ImageKind.THUMBNAIL
                        else "background_image"
                    ),
                    resolution=resolution,
                    style_strength=style_strength,
                    input_image_path=input_image_path,
                    style_reference_path=style_reference_path,
                    source_job_id=source_job_id,
                    prompt_style_id=(
                        UUID(prompt_style.id) if prompt_style is not None else None
                    ),
                    source_mode=normalize_image_kind_source_mode(settings, job_kind),
                    thumbnail_mode=(
                        thumbnail_mode if job_kind == ImageKind.THUMBNAIL else None
                    ),
                    status=TaskStatus.PENDING,
                    attempt_count=0,
                    error=None,
                )
            )

        created = await self._batch_repo.create_image_jobs(jobs)
        if not created:
            raise ValidationError(
                "Could not create image jobs for Manual Generation.",
                details={"batch_id": str(batch.id)},
            )

        target_job = next((job for job in created if job.kind == target_kind), None)
        if target_job is None:
            raise ValidationError(
                "Target image job was not created.",
                details={"kind": kind_value, "batch_id": str(batch.id)},
            )

        # Enqueue worker drain for the clicked kind only (BG click) or BG+TH
        # (TH click needs Background first for pipeline composite). Do not await
        # generation inline — client HTTP timeout is ~30s.
        run_job_ids = [str(target_job.id)]
        if target_kind == ImageKind.THUMBNAIL:
            bg_job = next((job for job in created if job.kind == ImageKind.BACKGROUND), None)
            if bg_job is not None:
                run_job_ids = [str(bg_job.id), str(target_job.id)]
        await self._schedule_image_jobs_run(
            user_id=user_id,
            batch_id=batch.id,
            job_ids=run_job_ids,
        )

        return {
            "batch_id": str(batch.id),
            "job_id": str(target_job.id),
            "kind": kind_value,
            "profile_id": str(profile_id),
            "planned_date": today.isoformat(),
            "album_label": "Not available",
            "created_jobs": [
                {
                    "id": str(job.id),
                    "kind": str(job.kind.value),
                    "status": str(job.status.value),
                }
                for job in created
            ],
        }

    async def ensure_batch_image_jobs(
        self,
        *,
        user_id: str,
        batch_id: UUID,
    ) -> int:
        """Create missing album image jobs when Suno finished but enqueue never ran."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None or not batch.auto_gen_image:
            return 0

        existing = await self._batch_repo.get_image_jobs_by_batch(batch_id)
        if existing:
            return 0

        songs = await self._batch_repo.get_songs_by_batch(batch_id)
        if not any(song.status == SONG_STATUS_SUNO_SUCCESS for song in songs):
            return 0

        try:
            created = await self.create_image_jobs_for_batch(batch, songs=songs)
        except Exception:
            logger.exception(
                "Failed to backfill image jobs for batch %s",
                batch_id,
            )
            return 0

        if created:
            logger.info(
                "Backfilled %d image job(s) for batch %s after Suno completion.",
                len(created),
                batch_id,
            )
            await self._schedule_image_jobs_run(user_id=user_id, batch_id=batch_id)
        return len(created)

    async def sync_manual_assets_for_batch(
        self,
        *,
        user_id: str,
        batch_id: str,
    ) -> int:
        batch = await self._batch_repo.get_batch_for_user(UUID(batch_id), UUID(user_id))
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": batch_id},
            )

        settings: dict[str, Any] = {}
        if self._settings_service is not None:
            settings = await self._settings_service.get_merged_settings(
                user_id=batch.user_id,
                include_sensitive=False,
            )

        if self._normalize_image_source_mode(settings) != "manual":
            raise ValidationError(
                "Manual asset sync is only available when Image Source Mode is set to Manual.",
                details={"setting": "imageSourceMode"},
            )

        songs = await self._batch_repo.get_songs_by_batch(batch.id)
        prompt_song = self._pick_prompt_song(songs)
        if prompt_song is None:
            return 0

        existing_jobs = await self._batch_repo.get_image_jobs_by_batch(batch.id)
        existing_by_key = {
            self._album_image_job_key(
                job.profile_id,
                job.kind,
                job.channel_role,
                getattr(job, "resolution", "1920x1080"),
            ): job
            for job in existing_jobs
        }

        created_jobs: list[ImageJob] = []
        updated = 0

        for profile_id, channel_role in (
            (batch.ok_profile_id, ChannelRole.OK),
            (batch.alt_profile_id, ChannelRole.ALT),
        ):
            if profile_id is None:
                continue

            manual_jobs = await self._create_jobs_for_profile(
                song=prompt_song,
                batch=batch,
                profile_id=profile_id,
                channel_role=channel_role,
                settings=settings,
            )

            for job in manual_jobs:
                key = self._album_image_job_key(
                    job.profile_id,
                    job.kind,
                    job.channel_role,
                    getattr(job, "resolution", "1920x1080"),
                )
                existing = existing_by_key.get(key)
                if existing is None:
                    created_jobs.append(job)
                    existing_by_key[key] = job
                    continue

                if (
                    existing.status == TaskStatus.SUCCESS
                    and str(existing.output_image_path or "").strip()
                    == str(job.output_image_path or "").strip()
                ):
                    continue

                await self._batch_repo.update_image_job_status(
                    existing.id,
                    batch.user_id,
                    status=TaskStatus.SUCCESS,
                    output_image_path=job.output_image_path,
                    error=None,
                    provider=job.provider,
                    attempt_count=int(existing.attempt_count or 0),
                )
                updated += 1

        if created_jobs:
            await self._batch_repo.create_image_jobs(created_jobs)

        await self._sync_batch_channel_asset_manifests(batch=batch, settings=settings)
        await self.refresh_batch_status(batch.id)
        return len(created_jobs) + updated

    async def list_pending_suno_downloads(
        self,
        *,
        user_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        # Reconciliation polls Suno per in-flight task and image-job healing hits
        # the DB per batch — both used to run inline and pushed this endpoint past
        # the desktop's 30s timeout, so no client ever retried its pending MP3s.
        # Run them debounced in the background; the next poll sees the updates.
        self._schedule_pending_reconcile(user_id=user_id, limit=max(limit, 10))
        # Fire-and-forget: detect Suno temp URLs that are permanently dead so the
        # next poll stops returning them (and back up any that are still alive).
        self._schedule_dead_download_probe(user_id=user_id)
        rows = await self._batch_repo.list_pending_suno_downloads(
            user_id=UUID(user_id),
            limit=limit,
            max_age_days=30,
        )
        batch_ids = {
            UUID(str(row["batch_id"]))
            for row in rows
            if row.get("batch_id")
        }
        self._schedule_pending_image_jobs(user_id=user_id, batch_ids=batch_ids)
        items: list[dict[str, Any]] = []
        from platform_api.clients.suno_client import coerce_suno_download_url

        # Prefer the durable Backblaze/CDN copy when archived: Suno temp URLs
        # expire, and older desktop builds have no B2 fallback of their own.
        b2_urls = await self._resolve_pending_b2_urls(rows)

        for row in rows:
            track_no_raw = row.get("batch_index")
            track_no = int(track_no_raw) + 1 if isinstance(track_no_raw, int) else None
            alt_output_dir = resolve_channel_run_dir(
                role="ALT",
                ok_run_dir=str(row.get("ok_run_dir") or row.get("output_dir_ok") or ""),
                alt_run_dir=str(row.get("alt_run_dir") or row.get("output_dir_alt") or ""),
                alt_profile_folder=str(row.get("alt_profile_folder") or ""),
                alt_profile_name=str(row.get("alt_profile_name") or ""),
            )
            # Prefer locked batch run dirs over any stale per-task race paths.
            ok_output_dir = str(row.get("ok_run_dir") or row.get("output_dir_ok") or "").strip() or None
            alt_output_dir = str(alt_output_dir or "").strip() or None
            title = str(row.get("title") or "").strip()
            task_key = str(row["id"])
            ok_url = b2_urls.get((task_key, "ok")) or coerce_suno_download_url(
                url=str(row.get("audio_url_ok") or "").strip() or None,
                audio_id=str(row.get("audio_id_ok") or "").strip() or None,
            ) or None
            alt_url = b2_urls.get((task_key, "alt")) or coerce_suno_download_url(
                url=str(row.get("audio_url_alt") or "").strip() or None,
                audio_id=str(row.get("audio_id_alt") or "").strip() or None,
            ) or None
            items.append(
                {
                    "task_id": str(row["id"]),
                    "song_id": str(row["song_id"]) if row.get("song_id") else None,
                    "batch_id": str(row["batch_id"]) if row.get("batch_id") else None,
                    "title": title or None,
                    "track_number": track_no,
                    "primary": {
                        "download_url": ok_url,
                        "downloaded": bool(row.get("downloaded_ok")),
                        "output_dir": ok_output_dir,
                        "target_path": self._build_suno_download_target_path(
                            output_dir=ok_output_dir or "",
                            title=title,
                            track_no=track_no,
                            variant="primary",
                        ),
                    },
                    "secondary": {
                        "download_url": alt_url,
                        "downloaded": bool(row.get("downloaded_alt")),
                        "output_dir": alt_output_dir,
                        "target_path": self._build_suno_download_target_path(
                            output_dir=alt_output_dir or "",
                            title=title,
                            track_no=track_no,
                            variant="secondary",
                        ),
                    },
                }
            )
        return [item for item in items if self._pending_download_is_actionable(item)]

    @staticmethod
    def _pending_download_is_actionable(item: dict[str, Any]) -> bool:
        for channel in ("primary", "secondary"):
            target = item.get(channel) or {}
            if target.get("downloaded"):
                continue
            if str(target.get("download_url") or "").strip() and str(target.get("target_path") or "").strip():
                return True
        return False

    async def _resolve_pending_b2_urls(
        self, rows: list[dict[str, Any]]
    ) -> dict[tuple[str, str], str]:
        """Durable Backblaze/CDN URL per (task_id, 'ok'|'alt') for pending downloads.

        Suno temp URLs expire; when the archived MP3 already exists, hand the
        desktop a stable URL so any client build — including older ones with no
        B2 fallback — can finish the download. Best-effort: never raises.
        """
        task_ids = [UUID(str(row["id"])) for row in rows if row.get("id")]
        if not task_ids:
            return {}
        try:
            from platform_api.dependencies import get_db_pool
            from platform_api.repositories.streaming_repo import StreamingRepository
            from platform_api.services.storage_service import StorageService
            from platform_api.services.streaming_config_service import resolve_streaming_storage_config

            pool = get_db_pool()
            config = await resolve_streaming_storage_config(pool)
            if not config.configured:
                return {}
            storage_keys = await StreamingRepository(pool).get_track_storage_keys_for_suno_tasks(task_ids)
            if not storage_keys:
                return {}
            packaged = await self._load_packaged_variants(pool, task_ids)
            storage = StorageService.from_config(config)
            resolved: dict[tuple[str, str], str] = {}

            pending: list[tuple[str, str, str]] = []
            for (task_id, variant), storage_key in storage_keys.items():
                key = str(storage_key or "")
                if not key or key.endswith((".cxa", ".cxo")):
                    continue
                if (str(task_id), str(variant)) in packaged:
                    continue
                pending.append((str(task_id), str(variant), key))
            if not pending:
                return resolved

            # Resolve concurrently: each cache-bust URL costs a B2 HEAD, and
            # sequential HEADs across a whole pending queue is what stalled the
            # poll. Bound the fan-out and cap the whole thing so the endpoint
            # still returns (with Suno URLs only) if B2 is slow.
            import asyncio

            semaphore = asyncio.Semaphore(self._PENDING_B2_RESOLVE_CONCURRENCY)

            async def _resolve_one(task_id: str, variant: str, key: str) -> None:
                async with semaphore:
                    try:
                        # cache_bust: the CDN caches by URL for a long TTL; an
                        # overwritten object would otherwise serve stale bytes.
                        url = await storage.get_signed_get_url(key, cache_bust=True)
                    except Exception:
                        return
                    if url:
                        resolved[(task_id, variant)] = url

            tasks = [
                asyncio.create_task(_resolve_one(task_id, variant, key))
                for task_id, variant, key in pending
            ]
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=self._PENDING_B2_RESOLVE_TIMEOUT_S,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Pending B2 URL resolution exceeded %.1fs; returning partial URLs",
                    self._PENDING_B2_RESOLVE_TIMEOUT_S,
                )
                for task in tasks:
                    task.cancel()
            return resolved
        except Exception:
            logger.warning("Could not resolve pending B2 download URLs", exc_info=True)
            return {}

    @staticmethod
    async def _load_packaged_variants(pool: Any, task_ids: list[UUID]) -> set[tuple[str, str]]:
        """(task_id, variant) pairs whose source is encrypted/packaged — not plain MP3."""
        try:
            rows = await pool.fetch(
                """
                SELECT suno_task_id, variant
                FROM stream_tracks
                WHERE suno_task_id = ANY($1::uuid[])
                  AND package_status = 'ready'
                """,
                task_ids,
            )
            return {
                (str(row["suno_task_id"]), str(row["variant"] or "ok"))
                for row in rows
            }
        except Exception:
            return set()

    # ------------------------------------------------------------------
    # Suno MP3 download health (terminal dead-URL marking)
    # ------------------------------------------------------------------

    _DEAD_DOWNLOAD_PROBE_COOLDOWN_S = 45.0
    _DEAD_DOWNLOAD_PROBE_LIMIT = 12
    _DEAD_DOWNLOAD_PROBE_TIMEOUT_S = 8.0
    _DEAD_DOWNLOAD_PROBE_HEADERS = {
        "User-Agent": "Mozilla/5.0 (compatible; Camxora-Platform/1.0)",
        "Accept": "audio/mpeg,application/octet-stream,*/*;q=0.8",
    }

    # The pending-download poll runs on the desktop's 30s budget. Keep every
    # enrichment step off that path and cap the B2 fan-out that remains.
    _PENDING_RECONCILE_COOLDOWN_S = 60.0
    _PENDING_IMAGE_ENSURE_COOLDOWN_S = 60.0
    _PENDING_B2_RESOLVE_CONCURRENCY = 8
    _PENDING_B2_RESOLVE_TIMEOUT_S = 8.0

    def _track_background_task(self, coro: Any) -> None:
        """Run ``coro`` detached, holding a strong ref so it isn't GC'd mid-flight."""
        import asyncio

        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()
            return
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _schedule_dead_download_probe(self, *, user_id: str) -> None:
        """Debounced background probe; safe to call on every pending poll."""
        import time

        key = str(user_id or "").strip()
        if not key or key in self._dead_download_probe_inflight:
            return
        now = time.monotonic()
        last = self._dead_download_probe_last.get(key, 0.0)
        if last and (now - last) < self._DEAD_DOWNLOAD_PROBE_COOLDOWN_S:
            return
        self._dead_download_probe_last[key] = now
        self._dead_download_probe_inflight.add(key)

        async def _run() -> None:
            try:
                await self.probe_dead_suno_downloads(user_id=key)
            except Exception:
                logger.exception("Suno download health probe failed for user %s", key)
            finally:
                self._dead_download_probe_inflight.discard(key)

        self._track_background_task(_run())

    def _schedule_pending_reconcile(self, *, user_id: str, limit: int) -> None:
        """Debounced background Suno reconcile; safe to call on every pending poll."""
        import time

        key = str(user_id or "").strip()
        if not key or key in self._pending_reconcile_inflight:
            return
        now = time.monotonic()
        if (now - self._pending_reconcile_last.get(key, 0.0)) < self._PENDING_RECONCILE_COOLDOWN_S:
            return
        self._pending_reconcile_last[key] = now
        self._pending_reconcile_inflight.add(key)

        async def _run() -> None:
            try:
                await self.reconcile_pending_suno_tasks(user_id=key, limit=limit)
            except Exception:
                logger.exception("Background Suno reconcile failed for user %s", key)
            finally:
                self._pending_reconcile_inflight.discard(key)

        self._track_background_task(_run())

    def _schedule_pending_image_jobs(self, *, user_id: str, batch_ids: set[UUID]) -> None:
        """Heal missing image-job rows off the request path (debounced per user)."""
        targets = sorted({str(batch_id) for batch_id in batch_ids if batch_id})
        key = str(user_id or "").strip()
        if not key or not targets or key in self._pending_image_ensure_inflight:
            return
        import time

        now = time.monotonic()
        if (now - self._pending_image_ensure_last.get(key, 0.0)) < self._PENDING_IMAGE_ENSURE_COOLDOWN_S:
            return
        self._pending_image_ensure_last[key] = now
        self._pending_image_ensure_inflight.add(key)

        async def _run() -> None:
            try:
                for raw_batch_id in targets:
                    try:
                        await self.ensure_batch_image_jobs(
                            user_id=key, batch_id=UUID(raw_batch_id)
                        )
                    except Exception:
                        logger.exception(
                            "Background image-job ensure failed for batch %s", raw_batch_id
                        )
            finally:
                self._pending_image_ensure_inflight.discard(key)

        self._track_background_task(_run())

    async def probe_dead_suno_downloads(
        self,
        *,
        user_id: str,
        limit: int | None = None,
    ) -> int:
        """Mark channels whose Suno URL is gone (and has no B2 copy) terminal.

        Returns the number of channels marked unavailable. Best-effort: network
        errors are inconclusive and never mark a channel.
        """
        import httpx

        try:
            user_uuid = UUID(str(user_id))
        except (TypeError, ValueError):
            return 0
        rows = await self._batch_repo.list_suno_download_health_candidates(
            user_id=user_uuid,
            limit=limit or self._DEAD_DOWNLOAD_PROBE_LIMIT,
        )
        if not rows:
            return 0

        b2_coverage = await self._load_b2_download_coverage(
            [UUID(str(row["id"])) for row in rows]
        )
        marked = 0
        async with httpx.AsyncClient(
            timeout=self._DEAD_DOWNLOAD_PROBE_TIMEOUT_S,
            follow_redirects=True,
            headers=self._DEAD_DOWNLOAD_PROBE_HEADERS,
        ) as client:
            for row in rows:
                task_id = UUID(str(row["id"]))
                channels = (
                    ("primary", row.get("audio_url_ok"), row.get("audio_id_ok"), row.get("downloaded_ok"), row.get("download_unavailable_ok")),
                    ("secondary", row.get("audio_url_alt"), row.get("audio_id_alt"), row.get("downloaded_alt"), row.get("download_unavailable_alt")),
                )
                for variant, url, audio_id, downloaded, unavailable in channels:
                    if downloaded or unavailable:
                        continue
                    candidate = str(url or "").strip()
                    if not candidate:
                        continue
                    state = await self._probe_download_url(client, candidate)
                    if state is None:
                        continue
                    if state:
                        self._schedule_download_backup(task_id)
                        continue
                    # Stored URL is dead. Ask the provider to re-mint a fresh link
                    # (scoped to the key that generated the task) before giving up.
                    recovered_url = await self._recover_download_url(
                        row.get("external_task_id"), audio_id
                    )
                    if recovered_url:
                        await self._batch_repo.set_suno_audio_url(
                            task_id=task_id, variant=variant, url=recovered_url
                        )
                        self._schedule_download_backup(task_id)
                        logger.info(
                            "Recovered Suno download via provider task=%s variant=%s",
                            task_id,
                            variant,
                        )
                        continue
                    # Fallback: the reseller's durable stream host is keyed by clip id.
                    stream_url = self._stream_url_for_audio_id(audio_id)
                    if stream_url:
                        stream_state = await self._probe_download_url(client, stream_url)
                        if stream_state:
                            await self._batch_repo.set_suno_audio_url(
                                task_id=task_id, variant=variant, url=stream_url
                            )
                            self._schedule_download_backup(task_id)
                            logger.info(
                                "Recovered Suno download from stream host task=%s variant=%s",
                                task_id,
                                variant,
                            )
                            continue
                        if stream_state is None:
                            # Inconclusive (host throttled/empty): leave the channel
                            # for the client to try rather than hiding it.
                            continue
                    if (str(task_id), variant) in b2_coverage:
                        # Durable copy exists; a later client build downloads it.
                        continue
                    await self._batch_repo.mark_suno_download_unavailable(
                        task_id=task_id, variant=variant, unavailable=True
                    )
                    marked += 1
                    logger.info(
                        "Marked Suno download unavailable task=%s variant=%s url=%s",
                        task_id,
                        variant,
                        candidate[:96],
                    )
        return marked

    @staticmethod
    async def _probe_download_url(client: Any, url: str) -> bool | None:
        """True=alive MP3, False=dead, None=inconclusive (never hide)."""
        try:
            async with client.stream("GET", url) as response:
                status = int(response.status_code)
                if status in {403, 404, 410}:
                    return False
                if not (200 <= status < 400):
                    return None
                prefix = b""
                async for chunk in response.aiter_bytes():
                    prefix += chunk
                    if len(prefix) >= 16:
                        break
        except Exception:
            return None
        if len(prefix) < 12:
            # Empty/partial 200 (e.g. a throttled host) is inconclusive - never
            # hide a channel the client might still be able to fetch.
            return None
        if prefix[:3] == b"ID3" or (prefix[0] == 0xFF and (prefix[1] & 0xE0) == 0xE0):
            return True
        return False

    @staticmethod
    def _stream_url_for_audio_id(audio_id: Any) -> str:
        """Durable reseller stream URL for a Suno clip id (sunoapi.org only).

        The ``audiostream.api.box`` host is sunoapi.org-specific and never has
        Camxora's musicapi clips, so skip it when musicapi is the active
        provider (it only produces a wasted probe / dead stored URL).
        """
        from platform_api.clients.suno_client import active_provider_is_musicapi

        if active_provider_is_musicapi():
            return ""
        value = str(audio_id or "").strip()
        if not value or value.startswith(("http://", "https://")):
            return ""
        return f"https://audiostream.api.box/stream/{value}.mp3"

    async def _recover_download_url(self, external_task_id: Any, audio_id: Any) -> str:
        """Provider Recovery Audio: fresh playable URL for an expired clip, or ""."""
        task_id = str(external_task_id or "").strip()
        clip_id = str(audio_id or "").strip()
        if not task_id or not clip_id:
            return ""
        from platform_api.clients.suno_client import active_provider_is_musicapi

        if active_provider_is_musicapi():
            # musicapi job ids are dashed UUIDs. Legacy sunoapi.org-era ids are
            # 32-char hex (and `uuid.UUID()` accepts those too), so match the
            # dashed form explicitly and skip recovery for them.
            import re

            if not re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                task_id,
            ):
                return ""
        try:
            from platform_api.dependencies import get_db_pool
            from platform_api.services.suno_audio_resolver import recover_suno_task_download_urls

            mapping = await recover_suno_task_download_urls(get_db_pool(), task_id)
            return str(mapping.get(clip_id) or "")
        except Exception:
            logger.warning("Suno audio recovery failed for task %s", task_id, exc_info=True)
            return ""

    async def _load_b2_download_coverage(self, task_ids: list[UUID]) -> set[tuple[str, str]]:
        """(task_id, 'primary'|'secondary') pairs that already have a durable copy."""
        coverage: set[tuple[str, str]] = set()
        if not task_ids:
            return coverage
        try:
            from platform_api.dependencies import get_db_pool

            pool = get_db_pool()
            rows = await pool.fetch(
                """
                SELECT suno_task_id, variant
                FROM stream_tracks
                WHERE suno_task_id = ANY($1)
                  AND COALESCE(storage_key, '') <> ''
                """,
                task_ids,
            )
            for row in rows:
                variant = "secondary" if str(row["variant"]).lower() == "alt" else "primary"
                coverage.add((str(row["suno_task_id"]), variant))
            cols = await pool.fetch(
                """
                SELECT id, b2_storage_key_ok, b2_storage_key_alt
                FROM suno_tasks
                WHERE id = ANY($1)
                """,
                task_ids,
            )
            for row in cols:
                if str(row["b2_storage_key_ok"] or "").strip():
                    coverage.add((str(row["id"]), "primary"))
                if str(row["b2_storage_key_alt"] or "").strip():
                    coverage.add((str(row["id"]), "secondary"))
        except Exception:
            logger.warning("Could not resolve B2 download coverage", exc_info=True)
        return coverage

    @staticmethod
    def _schedule_download_backup(task_id: UUID) -> None:
        try:
            from platform_api.dependencies import get_db_pool
            from platform_api.services.streaming_upload_service import StreamingUploadService

            StreamingUploadService(get_db_pool()).schedule_suno_streaming_upload(suno_task_id=task_id)
        except Exception:
            logger.warning("Could not schedule Suno backup for task %s", task_id, exc_info=True)

    # A provider 404 ("task not found") immediately after submit is usually
    # propagation lag; for a task older than this the provider has lost it, which
    # is terminal. Resolve it as a failure so the song stops hanging in `pending`
    # and the wallet debit is refunded.
    _SUNO_NOT_FOUND_TERMINAL_AFTER = timedelta(minutes=30)

    @staticmethod
    def _suno_poll_is_terminal_not_found(exc: Exception) -> bool:
        details = getattr(exc, "details", None) or {}
        return isinstance(details, dict) and details.get("status_code") == 404

    @classmethod
    def _suno_task_aged_for_terminal_not_found(
        cls, created_at: Any, *, now: datetime | None = None
    ) -> bool:
        if not isinstance(created_at, datetime):
            return False
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return (now or datetime.now(timezone.utc)) - created_at > cls._SUNO_NOT_FOUND_TERMINAL_AFTER

    async def reconcile_pending_suno_tasks(
        self,
        *,
        user_id: str,
        limit: int = 10,
    ) -> int:
        """Poll Suno for in-flight tasks when callbacks are unavailable (local dev)."""
        reconciled = await self._reconcile_stuck_suno_pending_songs(
            user_id=user_id,
            limit=max(limit, 10),
        )

        rows = await self._batch_repo.list_reconcilable_suno_tasks(
            user_id=UUID(user_id),
            limit=limit,
        )
        if not rows:
            return reconciled

        reconciled = 0
        batches_to_run_images: set[UUID] = set()
        for row in rows:
            external_task_id = str(row.get("external_task_id") or "").strip()
            if not external_task_id:
                continue
            try:
                # record-info is account-scoped; iterate the pool so a
                # multi-account setup polls with the task's owner key.
                from platform_api.dependencies import get_db_pool
                from platform_api.services.suno_audio_resolver import (
                    poll_suno_generate_with_pool,
                )

                poll_result = await poll_suno_generate_with_pool(
                    get_db_pool(), external_task_id
                )
            except ExternalServiceError as exc:
                if self._suno_poll_is_terminal_not_found(
                    exc
                ) and self._suno_task_aged_for_terminal_not_found(row.get("created_at")):
                    logger.warning(
                        "Suno task %s not found upstream (404) and aged; "
                        "reconciling as failed.",
                        row.get("id"),
                    )
                    from platform_api.clients.suno_client import SunoGeneratePollResult

                    poll_result = SunoGeneratePollResult(
                        state="failed",
                        error="Suno task no longer exists upstream (404).",
                    )
                else:
                    logger.warning(
                        "Suno reconcile poll failed for task %s: %s",
                        row.get("id"),
                        str(exc)[:200],
                    )
                    continue
            except Exception as exc:
                logger.warning(
                    "Suno reconcile poll failed for task %s: %s",
                    row.get("id"),
                    str(exc)[:200],
                )
                continue

            from platform_api.models.enums import TaskStatus

            if poll_result.state == "pending":
                continue

            task_id = UUID(str(row["id"]))
            song_id = UUID(str(row["song_id"])) if row.get("song_id") else None
            batch_id = UUID(str(row["batch_id"])) if row.get("batch_id") else None
            if poll_result.state == "success":
                from platform_api.clients.suno_client import coerce_suno_download_url
                from platform_api.services.suno_audio_resolver import normalize_http_download_url

                id_ok = str(poll_result.audio_id_ok or row.get("audio_id_ok") or "").strip() or None
                id_alt = str(poll_result.audio_id_alt or row.get("audio_id_alt") or "").strip() or None
                url_ok = normalize_http_download_url(
                    coerce_suno_download_url(
                        url=poll_result.audio_url_ok or row.get("audio_url_ok"),
                        audio_id=id_ok,
                    )
                ) or None
                url_alt = normalize_http_download_url(
                    coerce_suno_download_url(
                        url=poll_result.audio_url_alt or row.get("audio_url_alt"),
                        audio_id=id_alt,
                    )
                ) or None
                # Heal id→CDN without a fresh poll when Suno already stored the clip id.
                if not url_ok and not url_alt:
                    url_ok = normalize_http_download_url(
                        coerce_suno_download_url(url=row.get("audio_url_ok"), audio_id=id_ok)
                    ) or None
                    url_alt = normalize_http_download_url(
                        coerce_suno_download_url(url=row.get("audio_url_alt"), audio_id=id_alt)
                    ) or None
                if not url_ok and not url_alt:
                    logger.warning(
                        "Suno reconcile success without download URLs for task %s",
                        row.get("id"),
                    )
                    continue

                await self._batch_repo.update_status(
                    task_id,
                    status=TaskStatus.SUCCESS,
                    audio_url_ok=url_ok,
                    audio_url_alt=url_alt,
                    audio_id_ok=id_ok,
                    audio_id_alt=id_alt,
                )
                generated_title = str(
                    getattr(poll_result, "title_ok", "")
                    or getattr(poll_result, "title_alt", "")
                    or ""
                ).strip()
                generated_lyrics = str(getattr(poll_result, "lyrics", "") or "").strip()
                if generated_title or generated_lyrics:
                    # The callback persists Suno's title/lyrics on delivery. A
                    # missed webhook must not lose them: the poll that has just
                    # proved SUCCESS carries the same values.
                    await self._batch_repo.update_suno_generated_metadata(
                        task_id,
                        title_ok=str(getattr(poll_result, "title_ok", "") or ""),
                        title_alt=str(getattr(poll_result, "title_alt", "") or ""),
                        lyrics=str(getattr(poll_result, "lyrics", "") or ""),
                    )
                if song_id and batch_id:
                    await self.handle_suno_task_update(
                        song_id=song_id,
                        batch_id=batch_id,
                        status=TaskStatus.SUCCESS,
                    )
                    batch = await self._batch_repo.get_batch_by_id(batch_id)
                    if batch and batch.auto_gen_image:
                        batches_to_run_images.add(batch_id)
                    try:
                        from platform_api.dependencies import get_db_pool
                        from platform_api.services.streaming_upload_service import StreamingUploadService

                        if url_ok or url_alt:
                            StreamingUploadService(get_db_pool()).schedule_suno_streaming_upload(
                                suno_task_id=task_id
                            )
                    except Exception as exc:
                        logger.warning(
                            "Failed to schedule streaming upload during reconcile for task %s: %s",
                            task_id,
                            exc,
                        )
                reconciled += 1
                continue

            await self._batch_repo.update_status(
                task_id,
                status=TaskStatus.FAILED,
                error_message=str(poll_result.error or "").strip() or None,
            )
            if song_id and batch_id:
                await self.handle_suno_task_update(
                    song_id=song_id,
                    batch_id=batch_id,
                    status=TaskStatus.FAILED,
                    error_message=str(poll_result.error or "").strip() or None,
                )
            else:
                # Web Create tasks have no song/batch row, so the batch refund
                # path cannot see them. Without this, a missed callback left the
                # 10-credit charge in place forever.
                source = str(row.get("source") or "").strip().lower()
                if source == "web_music" and row.get("user_id"):
                    from platform_api.dependencies import get_db_pool
                    from platform_api.services.web_music_refund import (
                        refund_web_music_generation_on_failure,
                    )

                    await refund_web_music_generation_on_failure(
                        get_db_pool(),
                        user_id=str(row["user_id"]),
                        task_id=task_id,
                        prior_status=row.get("status"),
                    )
            reconciled += 1
        for batch_id in batches_to_run_images:
            await self._schedule_image_jobs_run(user_id=user_id, batch_id=batch_id)
        return reconciled

    async def _reconcile_stuck_suno_pending_songs(
        self,
        *,
        user_id: str,
        limit: int = 25,
    ) -> int:
        """Fix songs left at suno_pending after the latest Suno task already failed."""
        rows = await self._batch_repo.list_stuck_suno_pending_songs(
            user_id=UUID(user_id),
            limit=limit,
        )
        fixed = 0
        batch_ids: set[UUID] = set()
        for row in rows:
            song_id_raw = row.get("song_id")
            if not song_id_raw:
                continue
            song_id = UUID(str(song_id_raw))
            await self.update_song_to_suno_failed(song_id)
            batch_id_raw = row.get("batch_id")
            if batch_id_raw:
                batch_ids.add(UUID(str(batch_id_raw)))
            fixed += 1
        for batch_id in batch_ids:
            await self.refresh_batch_status(batch_id)
        return fixed

    async def _schedule_image_jobs_run(
        self,
        *,
        user_id: str,
        batch_id: UUID,
        job_ids: list[str] | None = None,
    ) -> None:
        """Enqueue durable image drain (deduped) for the platform worker."""
        try:
            from platform_api.dependencies import get_job_queue_repo
            from platform_api.services.job_types import JOB_RUN_IMAGE_JOBS, PRI_RUN_IMAGE_JOBS

            payload: dict[str, Any] = {
                "user_id": user_id,
                "batch_id": str(batch_id),
            }
            if job_ids:
                payload["job_ids"] = [str(job_id) for job_id in job_ids if str(job_id).strip()]

            await get_job_queue_repo().enqueue_if_absent(
                user_id=UUID(user_id),
                batch_id=batch_id,
                job_type=JOB_RUN_IMAGE_JOBS,
                payload=payload,
                priority=PRI_RUN_IMAGE_JOBS,
            )
        except Exception:
            logger.exception(
                "Failed to enqueue run_image_jobs for user %s batch %s",
                user_id,
                batch_id,
            )

    async def refresh_image_job_prompts_for_retry(
        self,
        *,
        user_id: str,
        job_ids: list[str] | None = None,
        batch_id: str | None = None,
        force: bool = False,
    ) -> int:
        """Re-compose prompts from current profile + Image page settings before retry.

        Normal retry keeps a prompt that came from the admin prompt library so the
        same style is not randomly swapped on a failure. Force regenerate picks a
        genuinely different style (never the job's previous style when another
        active style exists), and keeps 16:9/9:16 jobs of the same album/channel
        on the same new style while pairing thumbnails to their new background.
        """
        user_uuid = UUID(user_id)
        parsed_job_ids = [UUID(value) for value in (job_ids or []) if str(value or "").strip()]
        parsed_batch_id = UUID(batch_id) if batch_id else None
        if not parsed_job_ids and parsed_batch_id is None:
            return 0

        settings = await self._settings_service.get_merged_settings(
            user_uuid,
            include_sensitive=False,
        )
        jobs = await self._batch_repo.get_image_jobs_for_user(
            user_uuid,
            batch_id=parsed_batch_id,
            limit=500,
        )
        all_jobs = list(jobs)
        if parsed_job_ids:
            requested = {str(job_id) for job_id in parsed_job_ids}
            jobs = [job for job in jobs if str(job.id) in requested]
        else:
            requested = {str(job.id) for job in jobs}

        def _job_kind(job: Any) -> ImageKind:
            value = getattr(job, "kind", ImageKind.BACKGROUND)
            return value if isinstance(value, ImageKind) else ImageKind(str(value).strip().lower())

        refreshed = 0
        batch_cache: dict[UUID, Batch | None] = {}
        used_prompt_ids: dict[ImageKind, list[str]] = {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        force_exclude_ids: dict[ImageKind, list[str]] = {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        use_text_presets = False
        if self._thumbnail_text_library is not None:
            try:
                use_text_presets = bool(await self._thumbnail_text_library.active_count())
            except Exception:
                use_text_presets = False
        used_text_ids: list[str] = []
        background_collection = (
            str(settings.get("imageBackgroundCollection") or "").strip() or None
        )

        def _slot_key(job: Any) -> tuple[Any, Any, Any]:
            return (job.batch_id, job.profile_id, job.channel_role)

        def _combined_excludes(kind: ImageKind) -> list[str]:
            combined: list[str] = []
            for style_id in (
                *used_prompt_ids.get(kind, []),
                *force_exclude_ids.get(kind, []),
            ):
                value = str(style_id or "").strip()
                if value and value not in combined:
                    combined.append(value)
            return combined

        # Batch siblings keep their styles; the requested jobs' own previous
        # styles are excluded only for forced regeneration so the re-roll cannot
        # hand back the same prompt the user asked to replace.
        for sibling in all_jobs:
            if str(sibling.id) in requested:
                continue
            style_id = str(getattr(sibling, "prompt_style_id", "") or "").strip()
            if not style_id:
                continue
            kind = _job_kind(sibling)
            if style_id not in used_prompt_ids.setdefault(kind, []):
                used_prompt_ids[kind].append(style_id)
        if force:
            for job in jobs:
                style_id = str(getattr(job, "prompt_style_id", "") or "").strip()
                if not style_id:
                    continue
                kind = _job_kind(job)
                if style_id not in force_exclude_ids.setdefault(kind, []):
                    force_exclude_ids[kind].append(style_id)
            if self._image_prompt_library is not None:
                force_exclude_fn = getattr(
                    self._image_prompt_library,
                    "force_regenerate_exclude_ids",
                    None,
                )
                if callable(force_exclude_fn):
                    reference_prompts: dict[ImageKind, list[str]] = {
                        ImageKind.BACKGROUND: [],
                        ImageKind.THUMBNAIL: [],
                    }
                    get_style_fn = getattr(self._image_prompt_library, "get_style", None)
                    for job in jobs:
                        kind = _job_kind(job)
                        reference_text = ""
                        old_style_id = str(
                            getattr(job, "prompt_style_id", "") or ""
                        ).strip()
                        if old_style_id and callable(get_style_fn):
                            try:
                                old_style = await get_style_fn(old_style_id)
                            except Exception:
                                old_style = None
                            reference_text = str(
                                getattr(old_style, "prompt_text", "") or ""
                            ).strip()
                        if not reference_text:
                            reference_text = str(job.prompt or "").strip()
                        if reference_text:
                            reference_prompts.setdefault(kind, []).append(
                                reference_text
                            )
                    for kind, references in reference_prompts.items():
                        if not references:
                            continue
                        try:
                            similar_ids = await force_exclude_fn(
                                kind=kind,
                                reference_prompts=references,
                            )
                        except Exception:
                            logger.warning(
                                "Could not compute near-duplicate prompt exclusions "
                                "for %s force regeneration.",
                                kind.value,
                                exc_info=True,
                            )
                            similar_ids = []
                        for similar_id in similar_ids or []:
                            value = str(similar_id or "").strip()
                            if value and value not in force_exclude_ids[kind]:
                                force_exclude_ids[kind].append(value)

        jobs = sorted(
            jobs,
            key=lambda job: 0 if _job_kind(job) == ImageKind.BACKGROUND else 1,
        )
        paired_background_styles: dict[tuple[Any, Any, Any], Any] = {}
        chosen_thumbnail_styles: dict[tuple[Any, Any, Any], Any] = {}
        background_job_by_slot: dict[tuple[Any, Any, Any], Any] = {}
        for sibling in all_jobs:
            if _job_kind(sibling) == ImageKind.BACKGROUND:
                background_job_by_slot.setdefault(_slot_key(sibling), sibling)

        for job in jobs:
            if job.song_id is None or job.profile_id is None or job.batch_id is None:
                continue
            kind = _job_kind(job)
            if (
                not force
                and str(job.prompt or "").strip()
                and getattr(job, "prompt_style_id", None) is not None
            ):
                # Keep the library selection stable across ordinary retries.
                continue
            if job.batch_id not in batch_cache:
                batch_cache[job.batch_id] = await self._batch_repo.get_batch_by_id(job.batch_id)
            batch = batch_cache[job.batch_id]
            if batch is None:
                continue
            song = await self._batch_repo.get_song_by_id(job.song_id)
            profile = await self._profile_repo.get_by_id(job.profile_id)
            if song is None or profile is None:
                continue
            image_config = getattr(profile, "image_config", None) or {}
            if kind == ImageKind.BACKGROUND:
                profile_prompt = image_config.get("background_prompt", "")
            else:
                profile_prompt = image_config.get("thumbnail_prompt", "")

            thumbnail_mode = normalize_thumbnail_reference_mode(
                str(
                    getattr(job, "thumbnail_mode", "")
                    or settings.get("thumbnailReferenceMode", "background_text")
                    or "background_text"
                )
            )
            use_text_for_kind = (
                use_text_presets
                and kind == ImageKind.THUMBNAIL
                and thumbnail_mode == "background_text"
            )
            style = None
            thumbnail_text = ""
            thumbnail_lockup = None
            slot = _slot_key(job)
            if is_admin_prompt_source(settings, kind):
                if kind == ImageKind.BACKGROUND:
                    # 16:9 and 9:16 jobs of one album/channel share one style.
                    style = paired_background_styles.get(slot)
                    if style is None:
                        style, _ = await self._pick_admin_prompt_style_with_lockup_fallback(
                            kind=kind,
                            batch=batch,
                            used_prompt_ids=used_prompt_ids,
                            previous_batch_id=None,
                            text_mode=None,
                            tag=background_collection,
                            extra_exclude_ids=list(force_exclude_ids.get(kind, [])),
                        )
                        paired_background_styles[slot] = style
                else:
                    style = chosen_thumbnail_styles.get(slot)
                    if style is None:
                        paired_style = None
                        background_style = paired_background_styles.get(slot)
                        if background_style is None and self._image_prompt_library is not None:
                            background_job = background_job_by_slot.get(slot)
                            background_style_id = (
                                str(getattr(background_job, "prompt_style_id", "") or "").strip()
                                if background_job is not None
                                else ""
                            )
                            if background_style_id:
                                background_style = await self._image_prompt_library.get_style(
                                    background_style_id
                                )
                        if (
                            background_style is not None
                            and self._image_prompt_library is not None
                        ):
                            paired_excludes = _combined_excludes(ImageKind.THUMBNAIL)
                            if use_text_for_kind:
                                paired_style = (
                                    await self._image_prompt_library.pick_paired_thumbnail(
                                        background_sort_order=int(background_style.sort_order),
                                        exclude_ids=paired_excludes,
                                        text_mode="lockup",
                                    )
                                )
                            if paired_style is None:
                                paired_style = (
                                    await self._image_prompt_library.pick_paired_thumbnail(
                                        background_sort_order=int(background_style.sort_order),
                                        exclude_ids=paired_excludes,
                                        text_mode="legacy",
                                    )
                                )
                        if paired_style is not None:
                            style = paired_style
                            used_prompt_ids.setdefault(kind, []).append(style.id)
                        else:
                            # The old paired thumbnail style is excluded on a
                            # force regenerate, so fall back to library rotation
                            # for a genuinely different thumbnail prompt.
                            style, _ = await self._pick_admin_prompt_style_with_lockup_fallback(
                                kind=kind,
                                batch=batch,
                                used_prompt_ids=used_prompt_ids,
                                previous_batch_id=None,
                                text_mode="lockup" if use_text_for_kind else None,
                                tag=None,
                                extra_exclude_ids=list(force_exclude_ids.get(kind, [])),
                            )
                        chosen_thumbnail_styles[slot] = style
                lockup_mode = bool(
                    use_text_for_kind
                    and str(getattr(style, "text_mode", "") or "").strip().lower()
                    == "lockup"
                )
                ui_prompt = style.prompt_text
                if kind == ImageKind.THUMBNAIL:
                    if lockup_mode:
                        record = await self._pick_thumbnail_text(batch, used_text_ids)
                        if record is not None:
                            from platform_api.services.thumbnail_composite import (
                                ThumbnailTextLockup,
                            )

                            thumbnail_lockup = ThumbnailTextLockup(
                                title=record.title,
                                subtitle=record.subtitle or "",
                                subline=record.subline or "",
                                placement=record.placement,
                                alignment=record.alignment,
                                style_hint=record.style_hint or "",
                            )
                    else:
                        thumbnail_text = self._resolve_style_text(
                            style,
                            song=song,
                            album=self._channel_album_label(batch, job.channel_role),
                            channel=str(getattr(profile, "name", "") or ""),
                        )
            else:
                ui_prompt = self._get_user_image_prompt(settings, job.kind)

            if job.kind == ImageKind.THUMBNAIL and not thumbnail_text and thumbnail_lockup is None:
                thumbnail_text = (
                    str(song.title or "").strip()
                    or self._channel_album_label(batch, job.channel_role)
                    or "NEW MUSIC"
                )

            prompt = self._compose_image_prompt(
                song=song,
                batch=batch,
                channel_role=job.channel_role,
                profile_prompt=profile_prompt,
                user_prompt=ui_prompt,
            )
            job_resolution = str(getattr(job, "resolution", None) or "1920x1080")
            if job.kind == ImageKind.BACKGROUND:
                prompt = enrich_background_prompt(prompt, resolution=job_resolution)
            elif thumbnail_mode == "background_text":
                from platform_api.services.thumbnail_composite import (
                    enrich_thumbnail_background_text_prompt,
                    enrich_thumbnail_reference_prompt,
                    enrich_thumbnail_text_lockup,
                )

                if thumbnail_lockup is not None:
                    prompt = enrich_thumbnail_text_lockup(
                        prompt, thumbnail_lockup, resolution=job_resolution
                    )
                elif style is not None and is_admin_prompt_source(settings, job.kind):
                    # Legacy admin-library thumbnail prompt: force the supplied
                    # background to remain the exact base image.
                    prompt = enrich_thumbnail_reference_prompt(
                        await self._themed_thumbnail_prompt(batch, prompt),
                        resolution=job_resolution,
                    )
                else:
                    prompt = enrich_thumbnail_background_text_prompt(
                        prompt,
                        await self._themed_thumbnail_text(batch, thumbnail_text),
                        resolution=job_resolution,
                    )
            elif thumbnail_mode == "composite":
                from platform_api.services.image_source_mode import is_prompt_only_source

                prompt = enrich_thumbnail_prompt(
                    prompt,
                    prompt_only=is_prompt_only_source(settings, ImageKind.THUMBNAIL),
                    resolution=str(getattr(job, "resolution", None) or "1920x1080"),
                )
            prompt = self._validate_image_prompt(prompt, job.kind)
            if not prompt.strip():
                continue
            await self._batch_repo.update_image_job_prompt(
                job.id,
                user_uuid,
                prompt=prompt,
                prompt_style_id=(
                    UUID(style.id) if style is not None else None
                ),
                source_mode=normalize_image_kind_source_mode(settings, job.kind),
                thumbnail_mode=(
                    thumbnail_mode if job.kind == ImageKind.THUMBNAIL else None
                ),
            )
            refreshed += 1
        return refreshed

    async def sync_suno_downloads(
        self,
        *,
        user_id: str,
        items: list[dict[str, Any]],
    ) -> int:
        updated = 0
        user_uuid = UUID(user_id)
        for item in items:
            task_id_raw = str(item.get("task_id") or "").strip()
            if not task_id_raw:
                continue
            changed = await self._batch_repo.update_suno_download_state(
                task_id=UUID(task_id_raw),
                user_id=user_uuid,
                downloaded_ok=bool(item.get("downloaded_primary")) if "downloaded_primary" in item else None,
                downloaded_alt=bool(item.get("downloaded_secondary")) if "downloaded_secondary" in item else None,
                output_dir_ok=normalize_run_key(item.get("output_dir_primary")),
                output_dir_alt=normalize_run_key(item.get("output_dir_secondary")),
            )
            if changed:
                updated += 1
        return updated

    async def sync_local_progress_from_desktop(
        self,
        *,
        user_id: str,
        items: list[dict[str, Any]],
    ) -> int:
        """Upsert channel asset manifests from desktop-local run-folder truth."""
        if not items:
            return 0

        settings: dict[str, Any] = {}
        if self._settings_service is not None:
            settings = await self._settings_service.get_merged_settings(
                user_id=UUID(user_id),
                include_sensitive=False,
            )
        source_mode = self._normalize_image_source_mode(settings)
        user_uuid = UUID(user_id)
        updated = 0
        batches_to_refresh: set[UUID] = set()

        for item in items:
            batch_id_raw = str(item.get("batch_id") or "").strip()
            profile_id_raw = str(item.get("profile_id") or "").strip()
            if not batch_id_raw or not profile_id_raw:
                continue
            batch = await self._batch_repo.get_batch_for_user(UUID(batch_id_raw), user_uuid)
            if batch is None:
                continue

            role_raw = str(item.get("role") or "OK").strip().upper()
            role = ChannelRole.OK if role_raw in {"OK", "PRIMARY"} else ChannelRole.ALT
            raw_run_dir = str(item.get("run_dir") or "").strip() or self._resolve_batch_run_dir(batch, role)
            # Persist portable key only; desktop resolves under its local Suno root.
            run_dir = normalize_run_key(raw_run_dir) or str(raw_run_dir or "").strip()
            if not run_dir:
                continue

            role_disambiguate = self._batch_roles_share_run_dir(batch)
            # Scan local absolute path when desktop sent one; store key only.
            scan_dir = str(raw_run_dir or run_dir).strip()
            scanned = build_batch_channel_assets(
                batch_id=batch.id,
                user_id=batch.user_id,
                profile_id=UUID(profile_id_raw),
                role=role,
                run_dir=scan_dir,
                source_mode=source_mode,
                role_disambiguate=role_disambiguate,
            )

            def pick_path(key: str) -> str | None:
                explicit = str(item.get(key) or "").strip()
                if explicit:
                    # Image filenames / relative asset names only — strip machine roots.
                    name = ntpath.basename(explicit)
                    return name or explicit
                value = getattr(scanned, key, None)
                if value:
                    return ntpath.basename(str(value)) or str(value)
                return None

            mark_complete = bool(item.get("pipeline_complete"))
            asset = BatchChannelAssets(
                batch_id=batch.id,
                user_id=batch.user_id,
                profile_id=UUID(profile_id_raw),
                role=role,
                run_dir=run_dir,
                source_mode=source_mode,
                background_16x9_path=pick_path("background_16x9_path"),
                background_9x16_path=pick_path("background_9x16_path"),
                thumbnail_16x9_path=pick_path("thumbnail_16x9_path"),
                thumbnail_9x16_path=pick_path("thumbnail_9x16_path"),
                pipeline_complete=mark_complete,
                pipeline_completed_at=datetime.now(timezone.utc) if mark_complete else None,
            )
            await self._batch_repo.upsert_batch_channel_assets(asset)
            # Rewrite batch run dirs only when desktop explicitly asks (Change Run
            # Folder). Background Progress sync must not mutate legacy absolute
            # ok_run_dir / alt_run_dir values. Only the requested role is updated.
            if bool(item.get("persist_batch_run_dir")):
                key = normalize_run_key(run_dir) or run_dir
                if key:
                    ok_persist = key if role == ChannelRole.OK else batch.ok_run_dir
                    alt_persist = key if role == ChannelRole.ALT else batch.alt_run_dir
                    if ok_persist != batch.ok_run_dir or alt_persist != batch.alt_run_dir:
                        await self._batch_repo.update_batch_run_directories(
                            batch.id,
                            ok_run_dir=ok_persist,
                            alt_run_dir=alt_persist,
                        )
                        batch.ok_run_dir = ok_persist
                        batch.alt_run_dir = alt_persist
            updated += 1
            batches_to_refresh.add(batch.id)

        for batch_id in batches_to_refresh:
            await self.refresh_batch_status(batch_id)
        return updated

    async def build_batch_redownload_plan(
        self,
        *,
        user_id: str,
        batch_id: UUID,
        role: str,
        run_dir: str,
    ) -> list[dict[str, Any]]:
        """Songs + Suno audio URLs for one batch/channel, targeted at a NEW run folder.

        Powers the "change run folder + resume" recovery flow: re-download already
        -successful MP3s into a different folder without re-drafting lyrics/title/album
        or re-requesting Suno generation. Deliberately ignores `downloaded_*` flags —
        those tracked downloads into the *old* (possibly bad/full-drive) folder.

        Each item's `download_url` is the original Suno URL (primary — Suno retains
        generated audio for 14 days) with an optional `fallback_download_url` pointing
        at our own Backblaze-archived copy, used only if the Suno URL has expired/gone.
        """
        normalized_dir = str(run_dir or "").strip()
        if not normalized_dir:
            return []
        batch = await self._batch_repo.get_batch_for_user(batch_id, UUID(user_id))
        if batch is None:
            return []
        role_norm = str(role or "OK").strip().upper()
        variant = "primary" if role_norm in {"OK", "PRIMARY"} else "secondary"
        url_field = "audio_url_ok" if variant == "primary" else "audio_url_alt"
        # `stream_tracks.variant` uses the "ok"/"alt" vocabulary (StreamingUploadService),
        # distinct from this method's own "primary"/"secondary" download-target naming.
        stream_variant = "ok" if variant == "primary" else "alt"

        rows = await self._batch_repo.list_suno_audio_for_batch(batch_id=batch_id, user_id=UUID(user_id))
        # Channels whose Suno URL is permanently gone (and had no durable copy) are
        # terminal - never offer a download that is guaranteed to fail.
        unavail_field = "download_unavailable_ok" if variant == "primary" else "download_unavailable_alt"
        rows = [row for row in rows if not row.get(unavail_field)]
        storage_keys = await self._resolve_redownload_storage_keys(rows, variant=stream_variant)

        items: list[dict[str, Any]] = []
        for row in rows:
            task_id = str(row["id"])
            id_field = "audio_id_ok" if variant == "primary" else "audio_id_alt"
            from platform_api.clients.suno_client import coerce_suno_download_url

            raw_url = str(row.get(url_field) or "").strip()
            audio_id = str(row.get(id_field) or "").strip() or None
            suno_url = coerce_suno_download_url(url=raw_url or None, audio_id=audio_id)
            # Persist synthesized CDN URL so Progress download_ready catches up.
            if suno_url and not raw_url and audio_id:
                try:
                    await self._batch_repo.update_status(
                        UUID(task_id),
                        status=TaskStatus.SUCCESS,
                        audio_url_ok=suno_url if variant == "primary" else None,
                        audio_url_alt=suno_url if variant != "primary" else None,
                        audio_id_ok=audio_id if variant == "primary" else None,
                        audio_id_alt=audio_id if variant != "primary" else None,
                    )
                except Exception:
                    logger.warning(
                        "Could not persist synthesized Suno CDN URL for task %s",
                        task_id,
                        exc_info=True,
                    )
            # Suno keeps generated audio for 14 days, so its URL is the primary source —
            # we only reach for our own Backblaze copy as a fallback if the Suno URL is
            # gone/expired (e.g. an old batch outside that window), not proactively.
            backblaze_url = storage_keys.get(task_id)
            primary_url = suno_url or backblaze_url or ""
            fallback_url = backblaze_url if (suno_url and backblaze_url and backblaze_url != suno_url) else None
            if not primary_url:
                continue
            track_no_raw = row.get("batch_index")
            track_no = int(track_no_raw) + 1 if isinstance(track_no_raw, int) else None
            title = str(row.get("title") or "").strip()
            target_path = self._build_suno_download_target_path(
                output_dir=normalized_dir,
                title=title,
                track_no=track_no,
                variant=variant,
            )
            if not target_path:
                continue
            items.append(
                {
                    "song_id": str(row["song_id"]) if row.get("song_id") else None,
                    "task_id": task_id,
                    "title": title or None,
                    "track_number": track_no,
                    "download_url": primary_url,
                    "fallback_download_url": fallback_url,
                    "target_path": target_path,
                }
            )
        return items

    async def _resolve_redownload_storage_keys(
        self, rows: list[dict[str, Any]], *, variant: str
    ) -> dict[str, str]:
        """Best-effort: signed Backblaze GET URLs for {task_id: url}, or {} on any failure.

        These are only ever used as a *fallback* if the Suno URL (primary — Suno
        retains audio for 14 days) turns out to be dead; never fetched eagerly on
        their own. Never raises — a streaming-storage hiccup must still leave the
        Suno-URL-only path fully usable in `build_batch_redownload_plan`.
        """
        task_ids = [UUID(str(row["id"])) for row in rows if row.get("id")]
        if not task_ids:
            return {}
        try:
            from platform_api.dependencies import get_db_pool
            from platform_api.repositories.streaming_repo import StreamingRepository
            from platform_api.services.storage_service import StorageService
            from platform_api.services.streaming_config_service import resolve_streaming_storage_config

            pool = get_db_pool()
            config = await resolve_streaming_storage_config(pool)
            if not config.configured:
                return {}
            storage_keys = await StreamingRepository(pool).get_track_storage_keys_for_suno_tasks(task_ids)
            if not storage_keys:
                return {}
            storage = StorageService.from_config(config)
            urls: dict[str, str] = {}
            packaged: set[tuple[str, str]] = set()
            try:
                pkg_rows = await pool.fetch(
                    """
                    SELECT suno_task_id, variant, package_status
                    FROM stream_tracks
                    WHERE suno_task_id = ANY($1::uuid[])
                    """,
                    task_ids,
                )
                packaged = {
                    (str(row["suno_task_id"]), str(row["variant"] or "ok"))
                    for row in pkg_rows
                    if str(row["package_status"] or "") == "ready"
                }
            except Exception:
                packaged = set()
            for (task_id, track_variant), storage_key in storage_keys.items():
                if track_variant != variant:
                    continue
                if (str(task_id), str(track_variant)) in packaged:
                    continue
                key = str(storage_key or "")
                if key.endswith((".cxa", ".cxo")):
                    continue
                urls[task_id] = await storage.get_signed_get_url(storage_key, cache_bust=True)
            return urls
        except Exception:
            logger.warning(
                "Could not resolve Backblaze redownload URLs; falling back to Suno CDN URLs.",
                exc_info=True,
            )
            return {}

    async def on_suno_task_completed(
        self,
        song_id: UUID,
        batch_id: UUID,
    ) -> list[ImageJob]:
        """Handle Suno task completion for a song in a batch.

        Updates song status and creates image jobs based on profile config.

        Args:
            song_id: The UUID of the song whose Suno task completed.
            batch_id: The UUID of the batch.

        Returns:
            List of created image jobs (may be empty if no image config).
        """
        # Update song status
        await self.update_song_to_suno_success(song_id)

        # Get batch and song
        batch = await self._batch_repo.get_batch_by_id(batch_id)
        if batch is None:
            logger.warning("Batch %s not found for Suno completion.", batch_id)
            return []

        songs = await self._batch_repo.get_songs_by_batch(batch_id)
        song = next((s for s in songs if s.id == song_id), None)
        if song is None:
            logger.warning("Song %s not found in batch %s.", song_id, batch_id)
            return []

        # Simple/Description mode: Suno wrote the title and lyrics. Copy them onto
        # the song before image prompts and folder metadata consume the row.
        if not str(song.title or "").strip() or not str(getattr(song, "lyrics", None) or "").strip():
            latest_task = await self._batch_repo.get_latest_suno_task_for_song(song.id)
            if latest_task is not None:
                suno_title = str(latest_task.title or "").strip()
                suno_lyrics = str(latest_task.lyrics or "").strip()
                if suno_title or suno_lyrics:
                    resolved_title = str(song.title or "").strip() or suno_title or "Untitled"
                    resolved_lyrics = str(getattr(song, "lyrics", None) or "").strip() or suno_lyrics
                    resolved_album = str(
                        getattr(song, "album", None)
                        or getattr(batch, "ok_album", None)
                        or ""
                    ).strip()
                    await self._batch_repo.update_song_draft(
                        song.id,
                        resolved_title,
                        resolved_album,
                        resolved_lyrics,
                    )
                    song.title = resolved_title
                    song.lyrics = resolved_lyrics
                    song.album = resolved_album

        # ``update_song_draft`` writes status='draft_ready'. Now that Suno's
        # title/lyrics are copied, re-assert the terminal success status so the
        # callback cannot leave a finished song (and its batch) stuck at
        # processing forever.
        await self.update_song_to_suno_success(song_id)

        draft_log.log_suno_callback_succeeded(
            batch_id=str(batch_id),
            song_number=song.batch_index + 1,
            title=str(song.title or "").strip() or "Untitled",
        )

        if not batch.auto_gen_image:
            logger.info(
                "Skipping image job creation for song %s because auto_gen_image is disabled on batch %s.",
                song_id,
                batch_id,
            )
            await self.refresh_batch_status(batch_id)
            return []

        jobs: list[ImageJob] = []
        try:
            jobs = await self.create_image_jobs_for_song(song, batch)
        except Exception:
            logger.exception(
                "Image job creation failed for song %s in batch %s",
                song_id,
                batch_id,
            )
        if not jobs:
            created_count = await self.ensure_batch_image_jobs(
                user_id=str(batch.user_id),
                batch_id=batch_id,
            )
            if created_count:
                jobs = await self._batch_repo.get_image_jobs_by_batch(batch_id)
        await self.refresh_batch_status(batch_id)
        return jobs

    async def handle_suno_task_update(
        self,
        song_id: UUID,
        batch_id: UUID,
        status: TaskStatus,
        *,
        task_id: UUID | None = None,
        error_message: str | None = None,
    ) -> list[ImageJob]:
        """Route Suno callback status changes back into the batch lifecycle.

        ``task_id`` identifies the individual attempt. It is threaded through
        here and not yet used: a song can be submitted several times, and the
        refund path currently keys its per-attempt charge on the song, so a
        retry overwrites the amount the previous failure needed to refund. The
        follow-up change keys that stash on ``task_id`` instead.
        """
        if status == TaskStatus.SUCCESS:
            if self._enforcement_service is not None:
                pop = getattr(self._enforcement_service, "pop_operation_charge", None)
                if pop is not None:
                    for key in charge_stash_keys(song_id, task_id):
                        await pop(key)
            return await self.on_suno_task_completed(song_id=song_id, batch_id=batch_id)

        song = await self._batch_repo.get_song_by_id(song_id)
        if status in {TaskStatus.FAILED, TaskStatus.CANCELLED}:
            # Never refund after a terminal SUCCESS — blocks SUCCESS→FAILED abuse.
            if song is not None and song.status == SONG_STATUS_SUNO_SUCCESS:
                logger.warning(
                    "Ignoring Suno FAILED/CANCELLED after SUCCESS for song %s "
                    "(batch %s); skipping refund.",
                    song_id,
                    batch_id,
                )
                return []

            already_failed = (
                song is not None and song.status == SONG_STATUS_SUNO_FAILED
            )
            if song is not None:
                draft_log.log_suno_callback_failed(
                    batch_id=str(batch_id),
                    song_number=song.batch_index + 1,
                    title=str(song.title or "").strip() or "Untitled",
                    status=status.value,
                    reason=str(error_message or "").strip(),
                )
            else:
                draft_log.log_suno_callback_failed(
                    batch_id=str(batch_id),
                    song_number=None,
                    title="Unknown",
                    status=status.value,
                    reason=str(error_message or "").strip() or f"song_id={str(song_id)[:8]}",
                )
            latest_task = await self._batch_repo.get_latest_suno_task_for_song(song_id)
            from platform_api.services.suno_lyrics_sanitize import extract_blocked_terms_from_suno_error

            blocked_terms = extract_blocked_terms_from_suno_error(error_message)
            failure_type = classify_suno_failure_type(
                status=status.value,
                error_message=error_message,
            )
            self._log_suno_failure_metric(
                batch_id=batch_id,
                song_id=song_id,
                status=status.value,
                error_message=error_message,
                is_retry=latest_task is not None,
                blocked_terms=blocked_terms,
            )

            if failure_type in {"SENSITIVE_WORD_ERROR", "producer_tag"} and blocked_terms:
                await self._promote_suno_blocked_terms(blocked_terms)

            if song is not None and failure_type in {"SENSITIVE_WORD_ERROR", "producer_tag"}:
                retried = await self._try_auto_retry_suno_after_failure(
                    song=song,
                    batch_id=batch_id,
                    user_id=str(song.user_id),
                )
                if retried:
                    await self.refresh_batch_status(batch_id)
                    return []

            await self.update_song_to_suno_failed(song_id)
            if not already_failed:
                batch = await self._batch_repo.get_batch_by_id(batch_id)
                refund_user_id = ""
                if batch is not None:
                    refund_user_id = str(batch.user_id)
                elif song is not None:
                    refund_user_id = str(song.user_id)
                if refund_user_id:
                    music_provider = "suno"
                    music_sub_model = None
                    if self._ai_routing_service is not None:
                        try:
                            routing_music = await self._ai_routing_service.resolve("music")
                            music_provider = str(
                                getattr(routing_music, "provider", "") or "suno"
                            ).strip() or "suno"
                        except Exception:
                            pass
                    await self._refund_suno_billing(
                        user_id=refund_user_id,
                        channel_profile_id=(
                            batch.ok_profile_id if batch is not None else None
                        ),
                        music_provider=music_provider,
                        music_sub_model=music_sub_model,
                        charged_credit_units=None,
                        song_id=song_id,
                        ref_id=str(task_id) if task_id else None,
                        reason="suno_generation_failed",
                        secondary_channel_profile_id=(
                            batch.alt_profile_id if batch is not None else None
                        ),
                    )
            await self.refresh_batch_status(batch_id)
        else:
            await self.refresh_batch_status(batch_id)

        return []

    async def refresh_batch_status(self, batch_id: UUID) -> str:
        """Recompute the current batch status from song and Suno counters."""
        batch = await self._batch_repo.get_batch_by_id(batch_id)
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.",
                details={"batch_id": str(batch_id)},
            )

        counters = await self._batch_repo.get_batch_status_counters(batch_id)
        status = self._derive_batch_status(batch, counters)
        await self._batch_repo.update_batch_status(batch_id, status)
        return status

    # ------------------------------------------------------------------
    # Private Helpers
    # ------------------------------------------------------------------

    async def _calculate_batch_cost(
        self,
        *,
        user_id: UUID,
        song_count: int,
        ok_profile_id: UUID,
        alt_profile_id: UUID,
        auto_gen_image: bool,
        auto_gsuno: bool,
        structure_mode: str = "template",
        auto_reel_after_video: bool = False,
        settings: dict[str, Any] | None = None,
    ) -> int:
        """Calculate total batch cost for the configured automation path.

        Looks up the configured pricing for draft generation and, when the
        matching automation toggles are enabled, adds Suno and image credits
        based on the selected Primary/Secondary profile image modes.

        Args:
            song_count: Number of songs in the batch.
            ok_profile_id: Selected Primary channel profile for the batch.
            alt_profile_id: Selected Secondary channel profile for the batch.
            auto_gen_image: Whether this batch should auto-create image jobs.
            auto_gsuno: Whether this batch should include Suno generation.

        Returns:
            Total credit cost for the batch.

        Raises:
            ValidationError: If pricing is not configured for required operations.
        """
        if self._ai_routing_service is None:
            raise NoAvailableKeysError("deepseek", {})

        from platform_api.ai.purposes.draft_routing import build_draft_routing
        from platform_api.services.draft_billing import calculate_batch_draft_cost
        from platform_api.services.generation_service import STRUCTURE_MODE_SUNO

        if structure_mode == STRUCTURE_MODE_SUNO:
            # Simple mode has no title/lyric draft; albums are charged when the
            # batch actually names them, so the precheck only covers Suno/image.
            total_cost = 0
        else:
            routing_lyric = await self._ai_routing_service.resolve("lyric")
            routing_title = await self._ai_routing_service.resolve("title")
            routing_album = await self._ai_routing_service.resolve("album")
            draft_routing = build_draft_routing(routing_lyric, routing_title, routing_album)

            try:
                total_cost = await calculate_batch_draft_cost(
                    self._pricing_service, draft_routing, song_count
                )
            except ValidationError:
                raise
            except Exception as exc:
                raise ValidationError(
                    "LLM draft generation pricing is not configured. Cannot estimate batch cost. "
                    "Add approved pricing rows for title, album, and lyric in Admin → Credits → Pricing.",
                    details={"error": str(exc)},
                ) from exc

        if auto_gsuno:
            routing_music = await self._ai_routing_service.resolve("music")
            music_provider = str(getattr(routing_music, "provider", "") or "").strip()
            suno_model = await self._resolve_suno_model(user_id)

            try:
                suno_price = await self._pricing_service.get_price(
                    music_provider,
                    "music",
                    self._normalize_suno_pricing_model(suno_model),
                )
            except Exception as exc:
                model_label = str(suno_model or "default")
                raise ValidationError(
                    "Music generation pricing is not configured. Cannot estimate batch cost. "
                    f"Add pricing for provider '{music_provider}', operation 'music', "
                    f"model '{model_label}'.",
                    details={
                        "provider": music_provider,
                        "operation": "music",
                        "sub_model": suno_model,
                        "error": str(exc),
                    },
                ) from exc

            total_cost += suno_price * song_count

        if auto_gen_image:
            routing_image = await self._ai_routing_service.resolve("background_image")
            image_provider = str(getattr(routing_image, "provider", "") or "").strip()
            image_sub_model = getattr(routing_image, "sub_model", None)

            try:
                image_price = await self._pricing_service.get_price(
                    image_provider,
                    "background_image",
                    image_sub_model,
                )
            except Exception as exc:
                model_label = str(image_sub_model or "default")
                raise ValidationError(
                    "Image generation pricing is not configured. Cannot estimate batch cost. "
                    f"Add pricing for provider '{image_provider}', operation 'background_image', "
                    f"model '{model_label}'.",
                    details={
                        "provider": image_provider,
                        "operation": "background_image",
                        "sub_model": image_sub_model,
                        "error": str(exc),
                    },
                ) from exc

            image_jobs_per_channel = 0
            image_jobs_per_channel += await self._estimate_profile_image_job_count(
                ok_profile_id, settings=settings
            )
            image_jobs_per_channel += await self._estimate_profile_image_job_count(
                alt_profile_id, settings=settings
            )
            if auto_reel_after_video:
                image_jobs_per_channel += await self._estimate_profile_reel_background_job_count(
                    ok_profile_id, settings=settings
                )
                image_jobs_per_channel += await self._estimate_profile_reel_background_job_count(
                    alt_profile_id, settings=settings
                )
            total_cost += image_jobs_per_channel * image_price

        return total_cost

    async def _local_operation_price(self, operation_type: str) -> int:
        """Unit price (micro-credits) for a local desktop operation.

        Video export / merge are local FFmpeg ops priced under the ``local``
        provider. Falls back to the registry list price when the pricing row is
        missing so preflight never hard-fails on unseeded installs.
        """
        from platform_api.services.credit_units import credits_to_units
        from platform_api.services.local_platform_operations import (
            LOCAL_PLATFORM_OPERATIONS,
        )

        try:
            price = await self._pricing_service.get_price("local", operation_type, "")
            if price:
                return int(price)
        except Exception:
            pass
        spec = LOCAL_PLATFORM_OPERATIONS.get(operation_type)
        if spec is None:
            return 0
        return credits_to_units(float(spec["list_credits_display"]))

    async def _publish_operation_price(self) -> int:
        """Unit price (micro-credits) for one Post for Me YouTube upload.

        Reads the ``credit_pricing`` row for the postforme provider; falls back to
        the publishing list price so preflight never hard-fails when the row is
        missing (same pattern as ``_local_operation_price``).
        """
        from platform_api.services.credit_units import credits_to_units
        from platform_api.services.publish_pricing import (
            POSTFORME_UPLOAD_CREDITS,
        )

        try:
            price = await self._pricing_service.get_price("postforme", "upload", "")
            if price:
                return int(price)
        except Exception:
            pass
        return credits_to_units(float(POSTFORME_UPLOAD_CREDITS))

    async def _resolve_batch_languages(
        self,
        *,
        user_id: str,
        description_id: str | None,
        language: str,
        secondary_language: str | None,
    ) -> tuple[str, str | None]:
        from platform_api.ai.purposes.vocal_profile import resolve_workspace_batch_languages

        _ = (user_id, description_id)
        return resolve_workspace_batch_languages(
            language=language,
            secondary_language=secondary_language,
        )

    async def _resolve_song_structure_ids(
        self,
        *,
        user_id: UUID,
        batch_id: UUID,
        song_count: int,
        structure_id: str | None,
        shuffle_structure: bool,
        structure_mode: str = "template",
    ) -> list[UUID | None]:
        """Assign per-song structure ids for a batch.

        When shuffle is off, every song uses the selected structure_id.
        When on, structures are shuffled from the workspace catalog so songs in
        the same batch vary (seeded by batch_id; full pool before repeats).
        """
        from platform_api.services.generation_service import is_free_structure_mode

        if is_free_structure_mode(structure_mode):
            return [None for _ in range(song_count)]
        fixed = UUID(structure_id) if structure_id else None
        if song_count < 1:
            return []
        if not shuffle_structure:
            return [fixed for _ in range(song_count)]
        if self._prompt_service is None:
            return [fixed for _ in range(song_count)]

        structures = await self._prompt_service.list_structures_workspace(user_id)
        pool = [item for item in structures if getattr(item, "id", None) is not None]
        if not pool:
            return [fixed for _ in range(song_count)]

        from platform_api.services.prompt_service import PromptService

        assigned = PromptService.assign_structures_shuffle(pool, song_count, batch_id)
        return [item.id for item in assigned]

    async def _resolve_song_mood_ids(
        self,
        *,
        user_id: UUID,
        batch_id: UUID,
        song_count: int,
        mood_id: str | None,
        shuffle_mood: bool,
    ) -> list[UUID | None]:
        """Assign per-song mood ids (fixed or shuffled from workspace catalog)."""
        fixed = UUID(mood_id) if mood_id else None
        if song_count < 1:
            return []
        if not shuffle_mood:
            return [fixed for _ in range(song_count)]
        if self._prompt_service is None:
            return [fixed for _ in range(song_count)]

        moods = await self._prompt_service.list_moods_workspace(user_id)
        pool = [item for item in moods if getattr(item, "id", None) is not None]
        if not pool:
            return [fixed for _ in range(song_count)]

        from platform_api.services.prompt_service import PromptService

        assigned = PromptService.assign_moods_shuffle(pool, song_count, batch_id)
        return [item.id for item in assigned]

    async def _resolve_song_prompt_content(self, song: Song, draft_request: Any) -> Any:
        """Hydrate hidden prompt content from stored song ids when possible.

        This keeps the client-facing selectors name-only while ensuring the
        batch orchestration path can still use the real admin-managed prompt
        content.
        """
        if self._prompt_service is None or not isinstance(draft_request, DraftRequest):
            return draft_request

        from platform_api.ai.purposes.vocal_profile import (
            lyric_vocal_profile_for_batch,
            parse_vocal_profile,
            sanitize_production_description,
            vocal_profile_to_dict,
        )
        from platform_api.services.generation_service import is_free_structure_mode

        from platform_api.services.music_genre_utils import parse_genre_list

        description_text = draft_request.description.strip()
        structure_text = draft_request.structure.strip()
        mood_text = str(getattr(draft_request, "mood", "") or "").strip()
        ai_free = is_free_structure_mode(draft_request.structure_mode)
        description_profile = parse_vocal_profile(draft_request.vocal_profile)
        description_genres = list(getattr(draft_request, "description_genres", None) or [])
        recipe = None

        if song.description_id is not None:
            description = await self._prompt_service.get_description_for_access(
                song.description_id, song.user_id
            )
            description_text = sanitize_production_description(
                str(getattr(description, "content", "") or "")
            )
            description_profile = parse_vocal_profile(
                getattr(description, "vocal_profile", None)
            )
            description_genres = parse_genre_list(getattr(description, "genres", None))
            from platform_api.services.suno_recipe import parse_recipe

            recipe = parse_recipe(getattr(description, "suno_recipe", None))

        if song.structure_id is not None and not ai_free:
            structure = await self._prompt_service.get_structure_for_access(
                song.structure_id, song.user_id
            )
            structure_text = str(getattr(structure, "content", "") or "").strip()

        mood_id = getattr(song, "mood_id", None)
        if mood_id is not None:
            mood = await self._prompt_service.get_mood_for_access(mood_id, song.user_id)
            mood_text = str(getattr(mood, "content", "") or "").strip()

        # A channel brief replaces the shuffled mood and the story seed: one theme
        # drives every song in the batch.
        brief_theme = await self._song_music_theme(song)
        if brief_theme is None and recipe is not None:
            from platform_api.services.suno_recipe import recipe_theme

            brief_theme = recipe_theme(str(song.id))
        if brief_theme is not None:
            from platform_api.services.music_brief import theme_writing_context

            mood_text = theme_writing_context(brief_theme)
            draft_request = replace(
                draft_request,
                music_theme=brief_theme.to_dict(),
                lyrics_layout=recipe.layout if recipe is not None else None,
                suno_authored_lyrics=draft_request.structure_mode != "suno",
            )

        lyric_profile = lyric_vocal_profile_for_batch(
            description_profile=description_profile,
            primary=draft_request.language,
            secondary=draft_request.secondary_language,
        )

        return replace(
            draft_request,
            description=description_text or draft_request.description,
            structure="" if ai_free else (structure_text or draft_request.structure),
            mood=mood_text or str(getattr(draft_request, "mood", "") or ""),
            vocal_profile=vocal_profile_to_dict(lyric_profile),
            description_genres=description_genres,
        )

    async def resolve_lyric_rewrite_context(
        self,
        *,
        song: Song,
        batch: Batch | None = None,
    ) -> dict[str, str]:
        """Resolve mood + structure + title for lyric rewrite (same sources as draft lyric)."""
        from platform_api.services.generation_service import is_free_structure_mode

        title = str(song.title or "").strip()
        mood_text = ""
        structure_text = ""
        structure_mode = str(
            getattr(batch, "structure_mode", "template") if batch is not None else "template"
        ) or "template"
        ai_free = is_free_structure_mode(structure_mode)

        if self._prompt_service is not None:
            mood_id = getattr(song, "mood_id", None)
            if mood_id is not None:
                try:
                    mood = await self._prompt_service.get_mood_for_access(mood_id, song.user_id)
                    mood_text = str(getattr(mood, "content", "") or "").strip()
                except Exception:
                    logger.exception(
                        "Failed to resolve mood %s for lyric rewrite song %s",
                        mood_id,
                        song.id,
                    )
            if song.structure_id is not None and not ai_free:
                try:
                    structure = await self._prompt_service.get_structure_for_access(
                        song.structure_id, song.user_id
                    )
                    structure_text = str(getattr(structure, "content", "") or "").strip()
                except Exception:
                    logger.exception(
                        "Failed to resolve structure %s for lyric rewrite song %s",
                        song.structure_id,
                        song.id,
                    )

        brief_theme = await self._song_music_theme(song, batch=batch)
        if brief_theme is not None:
            from platform_api.services.music_brief import theme_writing_context

            mood_text = theme_writing_context(brief_theme)

        return {
            "title": title,
            "mood": mood_text,
            "structure": structure_text,
        }

    async def lyric_rewrite_context_for_user_song(
        self,
        *,
        batch_id: UUID,
        song_id: UUID,
        user_id: str,
    ) -> dict[str, str] | None:
        """Load owned song rewrite context (mood/structure/title) or None if missing."""
        owner = UUID(user_id)
        batch = await self._batch_repo.get_batch_for_user(batch_id, owner)
        if batch is None:
            return None
        songs = await self._batch_repo.get_songs_for_user_batch(batch_id, owner)
        song = next((item for item in songs if item.id == song_id), None)
        if song is None:
            return None
        return await self.resolve_lyric_rewrite_context(song=song, batch=batch)

    def _build_draft_requests(
        self,
        batch: Batch,
        *,
        avoid_albums: list[str] | None = None,
    ) -> list[DraftRequest]:
        """Create one draft request per song using persisted batch settings."""
        secondary_language = getattr(batch, "secondary_language", None)
        structure_mode = str(getattr(batch, "structure_mode", "template") or "template")
        original_custom_mode = bool(
            getattr(batch, "use_original_custom_mode", False)
        )
        return [
            DraftRequest(
                language=batch.language,
                secondary_language=secondary_language,
                creativity_level=batch.creativity_level,
                description="",
                structure="",
                mood="",
                structure_mode=structure_mode,
                avoid_albums=list(avoid_albums or []),
                suno_authored_lyrics=(
                    structure_mode != "suno" and not original_custom_mode
                ),
            )
            for _ in range(batch.song_count)
        ]

    async def _load_music_pool_settings(self, user_id: str) -> tuple[bool, bool]:
        if self._settings_service is None:
            return False, False
        settings = await self._settings_service.get_merged_settings(
            user_id=UUID(user_id),
            include_sensitive=False,
        )
        return (
            _read_bool_setting(settings, "useContentPools"),
            _read_bool_setting(settings, "uniqueOpening"),
        )

    async def _resolve_suno_model(self, user_id: UUID) -> str:
        """Resolve the current user's preferred Suno model."""
        from platform_api.ai.registry import DEFAULT_SUNO_MUSIC_MODEL, resolve_suno_model_id

        if self._settings_service is None:
            return DEFAULT_SUNO_MUSIC_MODEL

        settings = await self._settings_service.get_merged_settings(
            user_id=user_id,
            include_sensitive=False,
        )
        configured = settings.get("sunoDefaultVersion", "v6")
        return resolve_suno_model_id(configured)

    @staticmethod
    def _normalize_suno_pricing_model(model: str | None) -> str | None:
        from platform_api.services.pricing_keys import normalize_suno_pricing_sub_model

        normalized = normalize_suno_pricing_sub_model(model)
        return normalized or None

    async def _deduct_split_draft_billing(
        self,
        *,
        user_id: str,
        channel_profile_id: UUID | None,
        draft_routing: Any,
        draft_request: DraftRequest,
    ) -> tuple[int, int, int, list[tuple[str, int]]]:
        """Apply subscription quota or wallet billing for each LLM draft slot.

        Returns:
            (charged_credit_units, list_credit_units, billed_slots, slot_charges)
            — charged is wallet spend (0 on plan allowance); list is sum of
            pricing list units for COGS; billed_slots is how many draft meter
            increments were applied; slot_charges is (operation, charged_units)
            per slot for fallback settlement.
        """
        if self._enforcement_service is None:
            return 0, 0, 0, []

        from platform_api.services.draft_billing import deduct_split_draft_billing

        return await deduct_split_draft_billing(
            self._enforcement_service,
            user_id=UUID(user_id),
            channel_profile_id=channel_profile_id,
            draft_routing=draft_routing,
            include_title=not draft_request.forced_title,
            include_album=not draft_request.forced_album,
            pricing=self._pricing_service,
        )
    async def _sanitize_suno_payload(
        self,
        song: Song,
        batch: Batch,
        *,
        latest_task: SunoTask | None = None,
        is_retry: bool = False,
    ) -> SunoSanitizedPayload:
        """Sanitize lyrics/title/style using static blocklist and latest Suno failure hints."""
        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.suno_lyrics_sanitize import (
            SunoSanitizeReplacement,
            extract_blocked_terms_from_suno_error,
            sanitize_text_for_suno_with_changes,
        )

        if latest_task is None:
            latest_task = await self._batch_repo.get_latest_suno_task_for_song(song.id)

        runtime_config = await get_suno_blocklist_service().get_runtime_config(
            channel_profile_id=batch.ok_profile_id,
        )

        blocked_terms: list[str] = []
        if latest_task is not None and is_suno_failure_status(latest_task.status):
            blocked_terms = extract_blocked_terms_from_suno_error(latest_task.error_message)

        raw_lyrics = str(song.lyrics or "").strip()
        raw_title = str(song.title or "").strip()
        raw_style = await self._resolve_song_style(song, batch)

        lyrics, lyrics_changes = sanitize_text_for_suno_with_changes(
            raw_lyrics,
            field="lyrics",
            blocked_terms=blocked_terms,
            runtime_config=runtime_config,
        )
        title, title_changes = sanitize_text_for_suno_with_changes(
            raw_title,
            field="title",
            blocked_terms=blocked_terms,
            runtime_config=runtime_config,
        )
        style, style_changes = sanitize_text_for_suno_with_changes(
            raw_style,
            field="style",
            blocked_terms=blocked_terms,
            runtime_config=runtime_config,
        )

        replacements: list[SunoSanitizeReplacement] = [
            *lyrics_changes,
            *title_changes,
            *style_changes,
        ]
        resolved_title = title.strip() or "Untitled"
        if lyrics != raw_lyrics or resolved_title != raw_title:
            await self._batch_repo.update_song_draft(
                song.id,
                resolved_title,
                str(song.album or "").strip(),
                lyrics,
            )
            song.title = resolved_title
            song.lyrics = lyrics

        if replacements:
            await self._batch_repo.update_song_suno_sanitize_metadata(
                song.id,
                {
                    "replacements": [
                        {
                            "field": item.field,
                            "source": item.source,
                            "target": item.target,
                        }
                        for item in replacements
                    ],
                    "at": datetime.now(timezone.utc).isoformat(),
                    "blocked_terms": list(blocked_terms),
                },
            )

        return SunoSanitizedPayload(
            title=resolved_title,
            lyrics=lyrics,
            style=style,
            replacements=tuple(replacements),
            blocked_terms=tuple(blocked_terms),
            is_retry=is_retry or latest_task is not None,
        )

    def _log_suno_failure_metric(
        self,
        *,
        batch_id: UUID | None,
        song_id: UUID | None,
        status: object = "",
        error_message: object = "",
        is_retry: bool = False,
        blocked_terms: list[str] | None = None,
    ) -> None:
        failure_type = classify_suno_failure_type(
            status=status,
            error_message=error_message,
        )
        draft_log.log_suno_failure_metric(
            batch_id=str(batch_id) if batch_id else None,
            song_id=str(song_id) if song_id else None,
            failure_type=failure_type,
            is_retry=is_retry,
            blocked_terms_extracted=blocked_terms,
        )
        if failure_type == "provider_capacity":
            # Operational (not user error): page ops so a missing paid account /
            # unfunded key is fixed instead of silently failing every song.
            try:
                from platform_api.services.telegram_ops_alert_service import (
                    notify_provider_capacity_failure,
                )

                notify_provider_capacity_failure(
                    failure_type=failure_type,
                    error_message=str(error_message or ""),
                    batch_id=batch_id,
                    song_id=song_id,
                )
            except Exception:
                logger.debug("Provider capacity alert skipped", exc_info=True)

    async def _promote_suno_blocked_terms(self, blocked_terms: list[str]) -> None:
        """Promote parsed Suno block terms into the learned blocklist registry."""
        if not blocked_terms:
            return
        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.suno_lyrics_sanitize import DEFAULT_REPLACEMENTS

        service = get_suno_blocklist_service()
        for term in blocked_terms:
            normalized = str(term or "").strip().lower()
            if not normalized:
                continue
            replacement = DEFAULT_REPLACEMENTS.get(normalized)
            try:
                await service.promote_learned_term(
                    term=normalized,
                    replacement=replacement,
                    severity="block",
                    notes="Auto-promoted from Suno callback failure",
                )
            except Exception:
                logger.exception("Failed to promote learned Suno term %s", normalized)

    async def _try_auto_retry_suno_after_failure(
        self,
        *,
        song: Song,
        batch_id: UUID,
        user_id: str,
    ) -> bool:
        """Rewrite (when needed) and resubmit after content-policy / sensitive failures.

        Caps at 2 automatic attempts per song. First attempt rewrites lyrics via the
        lyric LLM when available; later attempts resubmit with sanitize-only safety.
        """
        retry_count = await self._batch_repo.get_suno_auto_retry_count(song.id)
        max_auto_retries = 2
        if retry_count >= max_auto_retries:
            return False

        batch = await self._batch_repo.get_batch_by_id(batch_id)
        if batch is None:
            return False

        failure_hint = await self.latest_suno_failure_hint(song.id)
        rewritten = await self._auto_rewrite_song_lyrics_for_suno_retry(
            song=song,
            batch=batch,
            user_id=user_id,
            failure_hint=failure_hint,
        )
        if rewritten:
            refreshed = await self._batch_repo.get_song_by_id(song.id)
            if refreshed is not None:
                song = refreshed

        await self._batch_repo.increment_suno_auto_retry_count(song.id)
        suno_model = await self._resolve_suno_model(batch.user_id)
        try:
            await self._submit_song_to_suno(
                song=song,
                batch=batch,
                user_id=user_id,
                model=suno_model,
                is_retry=True,
            )
            logger.info(
                "Auto-retried Suno for song %s in batch %s after content-policy failure "
                "(rewrite=%s attempt=%s)",
                song.id,
                batch_id,
                rewritten,
                retry_count + 1,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Auto-retry Suno failed for song %s in batch %s: %s",
                song.id,
                batch_id,
                str(exc)[:200],
            )
            return False

    async def _auto_rewrite_song_lyrics_for_suno_retry(
        self,
        *,
        song: Song,
        batch: Batch,
        user_id: str,
        failure_hint: str | None,
    ) -> bool:
        """Polish song lyrics for a safer Suno resubmit. Returns True when lyrics changed."""
        lyrics = str(song.lyrics or "").strip()
        if not lyrics or self._generation_service is None:
            return False
        if self._ai_routing_service is None:
            return False

        try:
            text_chain = await self._ai_routing_service.resolve_text_chain("lyric")
        except Exception:
            logger.exception("Auto-rewrite skipped: lyric routing failed for song %s", song.id)
            return False

        polish_chain = [
            (item.provider, item.sub_model or "")
            for item in text_chain
            if str(getattr(item, "provider", "") or "").strip().lower() != "suno"
        ]
        if not polish_chain:
            return False

        bill_provider, bill_model = polish_chain[0]
        charged = None
        if self._enforcement_service is not None:
            try:
                charged = await self._enforcement_service.check_and_deduct(
                    user_id=UUID(user_id),
                    channel_profile_id=batch.ok_profile_id,
                    operation_type="lyric",
                    ai_service=bill_provider,
                    sub_model=bill_model or None,
                )
            except Exception as exc:
                logger.info(
                    "Auto-rewrite skipped for song %s (billing/quota): %s",
                    song.id,
                    str(exc)[:160],
                )
                return False

        rewrite_ctx = await self.resolve_lyric_rewrite_context(song=song, batch=batch)
        try:
            polished = await self._generation_service.polish_lyrics_text(
                user_id,
                lyrics,
                75,
                bill_provider,
                bill_model,
                provider_chain=polish_chain,
                title=rewrite_ctx["title"] or song.title,
                mood=rewrite_ctx["mood"],
                structure=rewrite_ctx["structure"],
                suno_failure_hint=failure_hint,
            )
        except Exception as exc:
            if charged is not None and self._enforcement_service is not None:
                try:
                    await self._enforcement_service.refund_failed_operation(
                        UUID(user_id),
                        batch.ok_profile_id,
                        "lyric",
                        bill_provider,
                        charged_credit_units=int(charged or 0),
                        sub_model=bill_model or None,
                        reason="auto_suno_rewrite_failed",
                        ref_id=str(song.id),
                    )
                except Exception:
                    pass
            logger.warning(
                "Auto-rewrite failed for song %s: %s",
                song.id,
                str(exc)[:200],
            )
            return False

        if charged is not None and self._enforcement_service is not None:
            try:
                await self._enforcement_service.settle_text_charge(
                    user_id=UUID(user_id),
                    operation_type="lyric",
                    charged_units=int(charged or 0),
                    routed_provider=bill_provider,
                    routed_model=bill_model or None,
                )
            except Exception:
                logger.debug(
                    "Auto-rewrite settle failed for song %s", song.id, exc_info=True
                )

        cleaned = str(polished or "").strip()
        recipe = await self._description_recipe(song.description_id, song.user_id)
        if cleaned and recipe is not None:
            from platform_api.services.suno_recipe import render_layout

            # Polishing may rewrite section tags; the recipe's layout is the point.
            cleaned = render_layout(recipe.layout, cleaned)
        if not cleaned or cleaned == lyrics:
            return False

        await self._batch_repo.update_song_draft(
            song.id,
            str(song.title or "").strip() or "Untitled",
            str(song.album or "").strip() or "",
            cleaned,
        )
        return True

    async def _assert_suno_payload_has_no_block_terms(
        self,
        payload: SunoSanitizedPayload,
        *,
        batch: Batch,
    ) -> None:
        """Reject Suno submit when block-severity terms remain after sanitize."""
        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.suno_lyrics_sanitize import find_suno_risk_terms_in_text

        runtime_config = await get_suno_blocklist_service().get_runtime_config(
            channel_profile_id=batch.ok_profile_id,
        )
        for field_name, text in (
            ("title", payload.title),
            ("lyrics", payload.lyrics),
            ("style", payload.style),
        ):
            hits = find_suno_risk_terms_in_text(
                text,
                learned_terms=payload.blocked_terms,
                runtime_config=runtime_config,
            )
            block_hits = [hit for hit in hits if hit.severity == "block"]
            if block_hits:
                terms = ", ".join(hit.term for hit in block_hits[:5])
                raise ValidationError(
                    "Suno-safe lyrics still contain blocked terms after sanitize.",
                    details={"field": field_name, "terms": terms},
                )

    async def _active_suno_task_for_song(self, song_id: UUID) -> SunoTask | None:
        """Return the song's latest live Suno task (pending/success), else ``None``.

        Failures and permanently-lost audio are regenerable, so they return
        ``None``. Anything else means a retry (draft or suno) would create a
        duplicate ``suno_tasks`` row for the same song ΓÇö which inflated the
        progress Music counter (e.g. 16/15) and double-billed the user.
        """
        latest = await self._batch_repo.get_latest_suno_task_for_song(song_id)
        if latest is None:
            return None
        if is_suno_failure_status(latest.status):
            return None
        if bool(getattr(latest, "download_unavailable_ok", False)) or bool(
            getattr(latest, "download_unavailable_alt", False)
        ):
            return None
        return latest

    async def _submit_song_to_suno(
        self,
        song: Song,
        batch: Batch,
        user_id: str,
        model: str,
        *,
        is_retry: bool = False,
        description: str = "",
    ) -> str:
        """Submit one successful draft to Suno and link the created task back to the batch.

        One Suno API job produces Primary + Secondary channel audio; billing is per
        submission, not per downloaded track.

        With `description`, this is Suno Description mode (Simple): no local
        title/lyrics are sent, and Suno writes both from the prompt.

        Song quota / wallet is deducted before the Suno API call. On submit failure
        (or later callback failure via ``_refund_suno_billing``), the song unit and
        any wallet debit are refunded while the original plan_allowance debit remains
        for owner COGS visibility.
        """
        # Single-flight per song: a retry must never create a second task while the
        # song already has live (pending) or finished (success) audio. Concurrent
        # original + retry draft jobs both used to submit and double-bill.
        existing = await self._active_suno_task_for_song(song.id)
        if existing is not None:
            logger.info(
                "Skipping duplicate Suno submit for song %s: task %s is already %s.",
                song.id,
                existing.id,
                existing.status,
            )
            return str(existing.id)

        from platform_api.services.music_brief import SunoOptions

        brief = await self._channel_music_brief(batch)
        options = SunoOptions()
        if brief is not None:
            options = brief.suno_options(
                int(song.batch_index or 0), description_mode=bool(description.strip())
            )
            if not description.strip() and song.description_id is None:
                raise ValidationError(
                    "Choose a music description for this channel. Without one, Suno "
                    "would fall back to contemporary pop.",
                    details={"field": "description_id"},
                )
        if not description.strip():
            recipe = await self._description_recipe(song.description_id, song.user_id)
            if recipe is not None:
                # The chosen recipe is more specific than the channel's brief.
                options = recipe.suno_options()

        payload = (
            SunoSanitizedPayload(
                title="",
                lyrics="",
                style="",
                replacements=(),
                blocked_terms=(),
                is_retry=is_retry,
            )
            if description.strip()
            else await self._sanitize_suno_payload(
                song,
                batch,
                is_retry=is_retry,
            )
        )
        await self._assert_suno_payload_has_no_block_terms(payload, batch=batch)

        charged = 0
        music_provider = "suno"
        music_sub_model = self._normalize_suno_pricing_model(model)
        billing_applied = False
        try:
            if self._enforcement_service is not None and self._ai_routing_service is not None:
                routing_music = await self._ai_routing_service.resolve("music")
                music_provider = str(
                    getattr(routing_music, "provider", "") or "suno"
                ).strip() or "suno"
                charged = await self._enforcement_service.deduct_for_operation(
                    UUID(user_id),
                    batch.ok_profile_id,
                    "music",
                    music_provider,
                    sub_model=music_sub_model,
                    ref_id=str(song.id),
                )
                billing_applied = True
                alt_profile_id = getattr(batch, "alt_profile_id", None)
                if (
                    isinstance(alt_profile_id, UUID)
                    and alt_profile_id != batch.ok_profile_id
                ):
                    attribute = getattr(
                        self._enforcement_service,
                        "attribute_secondary_daily_usage",
                        None,
                    )
                    if attribute is not None:
                        await attribute(
                            UUID(user_id),
                            alt_profile_id,
                            "music",
                        )
            task_id = await self._generation_service.submit_suno(
                user_id,
                SunoRequest(
                    model=model,
                    title=payload.title,
                    lyrics="" if options.instrumental else payload.lyrics,
                    style=payload.style,
                    instrumental=options.instrumental,
                    negative_tags=options.negative_tags,
                    style_weight=options.style_weight,
                    weirdness_constraint=options.weirdness_constraint,
                    variety=options.variety,
                    duration=options.duration,
                    description=description.strip(),
                    nonce=str(song.id) if description.strip() else "",
                ),
                skip_pricing=self._enforcement_service is not None,
            )
            await self._batch_repo.link_suno_task(UUID(task_id), song.id, batch.id)
            fresh_batch = await self._batch_repo.get_batch_by_id(batch.id)
            if fresh_batch is not None:
                batch = fresh_batch
            ok_output_dir = self._resolve_batch_run_dir(batch, ChannelRole.OK)
            alt_output_dir = self._resolve_batch_run_dir(batch, ChannelRole.ALT)
            if ok_output_dir or alt_output_dir:
                await self._batch_repo.update_suno_download_state(
                    task_id=UUID(task_id),
                    user_id=UUID(user_id),
                    output_dir_ok=ok_output_dir or None,
                    output_dir_alt=alt_output_dir or None,
                )
            await self.update_song_to_suno_pending(song.id)
            if self._enforcement_service is not None:
                stash = getattr(self._enforcement_service, "stash_operation_charge", None)
                if stash is not None:
                    for key in charge_stash_keys(song.id, task_id):
                        await stash(key, int(charged or 0))
            return task_id
        except Exception as exc:
            self._log_suno_failure_metric(
                batch_id=batch.id,
                song_id=song.id,
                error_message=str(exc),
                is_retry=payload.is_retry,
                blocked_terms=list(payload.blocked_terms),
            )
            if billing_applied:
                alt_for_refund = getattr(batch, "alt_profile_id", None)
                await self._refund_suno_billing(
                    user_id=user_id,
                    channel_profile_id=batch.ok_profile_id,
                    music_provider=music_provider,
                    music_sub_model=music_sub_model,
                    charged_credit_units=int(charged or 0),
                    song_id=song.id,
                    reason="suno_generation_failed",
                    secondary_channel_profile_id=(
                        alt_for_refund if isinstance(alt_for_refund, UUID) else None
                    ),
                )
            raise

    async def _refund_suno_billing(
        self,
        *,
        user_id: str,
        channel_profile_id: UUID | None,
        music_provider: str = "suno",
        music_sub_model: str | None = None,
        charged_credit_units: int | None = None,
        song_id: UUID,
        ref_id: str | None = None,
        reason: str = "suno_generation_failed",
        secondary_channel_profile_id: UUID | None = None,
    ) -> None:
        """Release song quota and refund wallet after a Suno failure."""
        if self._enforcement_service is None:
            return
        charged = charged_credit_units
        if charged is None:
            pop = getattr(self._enforcement_service, "pop_operation_charge", None)
            charged = 0
            if pop is not None:
                # The task key is per attempt, so a retry of the same song does
                # not overwrite it. The song key stays as a fallback for an
                # attempt that never produced a task id.
                for key in charge_stash_keys(song_id, ref_id):
                    stored = await pop(key)
                    if stored is not None:
                        charged = int(stored or 0)
                        break
        try:
            await self._enforcement_service.refund_failed_operation(
                UUID(user_id),
                channel_profile_id,
                "music",
                music_provider,
                charged_credit_units=int(charged or 0),
                sub_model=music_sub_model,
                reason=reason,
                ref_id=str(song_id),
                prior_ledger_recorded=True,
            )
            if (
                secondary_channel_profile_id is not None
                and secondary_channel_profile_id != channel_profile_id
            ):
                release = getattr(
                    self._enforcement_service, "release_operation_quota", None
                )
                if release is not None:
                    await release(
                        user_id=UUID(user_id),
                        channel_profile_id=secondary_channel_profile_id,
                        operation_type="music",
                        count=1,
                    )
        except Exception:
            logger.exception(
                "Failed to refund Suno billing for song %s (reason=%s).",
                song_id,
                reason,
            )

    async def _description_recipe(
        self, description_id: UUID | str | None, user_id: UUID
    ) -> Any | None:
        """The full Suno setup stored on a description, or ``None``."""
        if self._prompt_service is None or not description_id:
            return None
        from platform_api.services.suno_recipe import parse_recipe

        description = await self._prompt_service.get_description_for_access(
            UUID(str(description_id)), user_id
        )
        return parse_recipe(getattr(description, "suno_recipe", None))

    async def _channel_music_brief(self, batch: Batch | None) -> Any | None:
        """The primary channel's active music brief, or ``None``."""
        profile_id = getattr(batch, "ok_profile_id", None)
        if not isinstance(profile_id, UUID):
            return None
        from platform_api.services.music_brief import brief_from_config

        profile = await self._profile_repo.get_by_id(profile_id)
        return brief_from_config(getattr(profile, "music_config", None))

    async def _batch_music_theme(self, batch: Batch, brief: Any) -> Any:
        """Pick one theme per batch, once, and remember it.

        The choice is stored so drafts, thumbnails, retries and the YouTube title
        agree. The per-channel lock keeps batches created together from all
        picking the same theme.
        """
        from platform_api.services.music_brief import MusicTheme

        pool = self._db_pool()
        if pool is None:
            return brief.theme_for_key(str(batch.id))
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))",
                f"music_theme:{batch.ok_profile_id}",
            )
            stored = await conn.fetchval(
                "SELECT music_theme FROM batches WHERE id = $1", batch.id
            )
            if stored:
                # A theme renamed after the batch started keeps its stored name.
                return brief.theme_named(stored) or MusicTheme(name=str(stored))
            rows = await conn.fetch(
                """
                SELECT music_theme
                FROM batches
                WHERE ok_profile_id = $1 AND music_theme IS NOT NULL
                ORDER BY created_at DESC
                LIMIT 100
                """,
                batch.ok_profile_id,
            )
            theme = brief.least_recent_theme([row["music_theme"] for row in rows])
            await conn.execute(
                "UPDATE batches SET music_theme = $2 WHERE id = $1", batch.id, theme.name
            )
        return theme

    async def _song_music_theme(self, song: Song, *, batch: Batch | None = None) -> Any | None:
        if batch is None:
            batch_id = getattr(song, "batch_id", None)
            if not isinstance(batch_id, UUID):
                return None
            batch = await self._batch_repo.get_batch_by_id(batch_id)
        brief = await self._channel_music_brief(batch)
        if brief is None or batch is None:
            return None
        return await self._batch_music_theme(batch, brief)

    async def get_batch_music_theme(self, batch_id: UUID, user_id: UUID) -> str | None:
        """Stored theme name for one owned batch (used for titles and results)."""
        batch = await self._batch_repo.get_batch_for_user(batch_id, user_id)
        if batch is None:
            raise NotFoundError(
                f"Batch '{batch_id}' not found.", details={"batch_id": str(batch_id)}
            )
        pool = self._db_pool()
        if pool is None:
            return None
        value = await pool.fetchval("SELECT music_theme FROM batches WHERE id = $1", batch_id)
        return str(value) if value else None

    async def _themed_thumbnail_text(self, batch: Batch, text: str) -> str:
        """The batch theme as thumbnail text, or the configured text without a brief."""
        brief = await self._channel_music_brief(batch)
        if brief is None:
            return text
        from platform_api.services.music_brief import thumbnail_theme_text

        return thumbnail_theme_text(await self._batch_music_theme(batch, brief))

    async def _themed_thumbnail_prompt(self, batch: Batch, prompt: str) -> str:
        """Replace text baked into a shared library prompt with the batch theme."""
        brief = await self._channel_music_brief(batch)
        if brief is None:
            return prompt
        from platform_api.services.music_brief import apply_thumbnail_theme

        return apply_thumbnail_theme(prompt, await self._batch_music_theme(batch, brief))

    async def _resolve_song_style(self, song: Song, batch: Batch) -> str:
        """Resolve Suno style from the stored music description prompt."""
        from platform_api.ai.purposes.vocal_profile import resolve_suno_style_from_description

        _ = batch
        if self._prompt_service is not None and song.description_id is not None:
            description = await self._prompt_service.get_description_for_access(
                song.description_id, song.user_id
            )
            return resolve_suno_style_from_description(
                str(getattr(description, "content", "") or "")
            )
        return resolve_suno_style_from_description("")

    def _derive_batch_status(self, batch: Batch, counters: dict[str, int]) -> str:
        """Map current pipeline counters to a batch-level status."""
        total_songs = int(counters.get("total_songs", 0) or 0)
        drafts_completed = int(counters.get("drafts_completed", 0) or 0)
        drafts_failed = int(counters.get("drafts_failed", 0) or 0)
        suno_submitted = int(counters.get("suno_submitted", 0) or 0)
        suno_completed = int(counters.get("suno_completed", 0) or 0)
        suno_failed = int(counters.get("suno_failed", 0) or 0)

        if total_songs <= 0:
            return BATCH_STATUS_PENDING

        if drafts_completed == 0 and drafts_failed == 0:
            return BATCH_STATUS_PENDING

        if not batch.auto_gsuno:
            if drafts_completed == total_songs and drafts_failed == 0:
                return BATCH_STATUS_COMPLETED
            if drafts_completed == 0 and drafts_failed == total_songs:
                return BATCH_STATUS_FAILED
            if drafts_completed + drafts_failed >= total_songs:
                return BATCH_STATUS_PARTIAL
            return BATCH_STATUS_PROCESSING

        if suno_submitted == 0:
            if drafts_completed == 0 and drafts_failed == total_songs:
                return BATCH_STATUS_FAILED
            if drafts_completed + drafts_failed >= total_songs:
                if drafts_failed > 0:
                    return BATCH_STATUS_PARTIAL
                return BATCH_STATUS_PROCESSING
            return BATCH_STATUS_PROCESSING

        suno_terminal = suno_completed + suno_failed
        if suno_terminal < drafts_completed:
            return BATCH_STATUS_PROCESSING

        if drafts_failed == 0 and suno_failed == 0 and suno_completed == drafts_completed:
            return BATCH_STATUS_COMPLETED

        if suno_completed > 0 or drafts_failed > 0:
            return BATCH_STATUS_PARTIAL

        return BATCH_STATUS_FAILED

    async def _profiles_request_any_image(
        self,
        profile_ids: list[UUID],
        settings: dict[str, Any],
        *,
        auto_reel: bool,
    ) -> bool:
        """True when at least one selected channel will generate an image."""
        for profile_id in profile_ids:
            profile = await self._profile_repo.get_by_id(profile_id)
            if profile is None:
                continue
            image_config = getattr(profile, "image_config", None) or {}
            base_resolution = (
                str(image_config.get("resolution") or "1920x1080").strip()
                or "1920x1080"
            )
            reel_enabled = auto_reel and (
                self._reel_background_resolution(base_resolution) is not None
            )
            plan = _profile_image_plan(image_config, settings, auto_reel=reel_enabled)
            if any(plan.values()):
                return True
        return False

    async def _estimate_profile_image_job_count(
        self,
        profile_id: UUID | None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> int:
        """Return how many 16:9 image jobs one profile creates per album/channel."""
        if profile_id is None:
            return 0

        profile = await self._profile_repo.get_by_id(profile_id)
        if profile is None:
            return 0

        image_config = getattr(profile, "image_config", None) or {}
        plan = _profile_image_plan(image_config, settings, auto_reel=False)
        return int(plan["long_background"]) + int(plan["long_thumbnail"])

    async def _estimate_profile_reel_background_job_count(
        self,
        profile_id: UUID | None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> int:
        """Extra 9:16 image jobs when Auto-Reel is enabled (background and/or thumbnail)."""
        if profile_id is None:
            return 0
        profile = await self._profile_repo.get_by_id(profile_id)
        if profile is None:
            return 0
        image_config = getattr(profile, "image_config", None) or {}
        base_resolution = str(image_config.get("resolution") or "1920x1080").strip()
        if self._reel_background_resolution(base_resolution) is None:
            return 0
        plan = _profile_image_plan(image_config, settings, auto_reel=True)
        return int(plan["reel_background"]) + int(plan["reel_thumbnail"])

    async def _routed_image_provider(self, operation: str = "background_image") -> str:
        """Resolve create-time image provider from AI routing (not profile image_config).

        Profile ``image_config.provider`` is legacy and ignored for execution truth.
        """
        if self._ai_routing_service is None:
            return "slai"
        try:
            chain = await self._ai_routing_service.resolve_image_chain(operation)
        except Exception:
            logger.warning(
                "Image routing resolve failed for %s; defaulting provider to slai",
                operation,
                exc_info=True,
            )
            return "slai"
        if not chain:
            return "slai"
        return str(getattr(chain[0], "provider", "") or "").strip() or "slai"

    async def _create_jobs_for_profile(
        self,
        song: Song,
        batch: Batch,
        profile_id: UUID,
        channel_role: ChannelRole,
        settings: dict[str, Any],
        used_samples: dict[ImageKind, list[str]] | None = None,
        used_prompt_ids: dict[ImageKind, list[str]] | None = None,
        previous_batch_id: UUID | None = None,
        existing_by_key: dict[Any, ImageJob] | None = None,
        used_text_ids: list[str] | None = None,
        use_text_presets: bool = False,
    ) -> list[ImageJob]:
        """Create image jobs for a specific profile based on its image_config.

        Args:
            song: The song to generate images for.
            batch: The parent batch.
            profile_id: The UUID of the channel profile.
            channel_role: Primary (OK) or Secondary (ALT) role code.
            used_samples: Sample paths already used in this batch.
            used_prompt_ids: Admin prompt style ids already used in this batch.
            previous_batch_id: Previous batch id, for rotation avoidance.
            existing_by_key: Already-persisted jobs for this batch/profile/role.

        Returns:
            List of ImageJob domain objects (not yet persisted).
        """
        profile = await self._profile_repo.get_by_id(profile_id)
        if profile is None:
            logger.warning(
                "Profile %s not found for image job creation (batch %s).",
                profile_id,
                batch.id,
            )
            return []

        # Get image config from profile (mode/prompts/resolution only — not provider).
        image_config = getattr(profile, "image_config", None) or {}
        base_resolution = str(image_config.get("resolution") or "1920x1080").strip() or "1920x1080"
        kinds = self._resolve_profile_image_kinds(image_config)

        if self._normalize_image_source_mode(settings) == "manual":
            return self._build_manual_jobs_for_profile(
                song=song,
                batch=batch,
                profile_id=profile_id,
                channel_role=channel_role,
                image_config=image_config,
                kinds=kinds,
                settings=settings,
            )

        sample_usage = used_samples or {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        prompt_usage = used_prompt_ids if used_prompt_ids is not None else {
            ImageKind.BACKGROUND: [],
            ImageKind.THUMBNAIL: [],
        }
        text_usage = used_text_ids if used_text_ids is not None else []
        existing = existing_by_key or {}
        thumbnail_mode = normalize_thumbnail_reference_mode(
            str(settings.get("thumbnailReferenceMode", "background_text") or "background_text")
        )
        album_label = self._channel_album_label(batch, channel_role)
        channel_name = str(getattr(profile, "name", "") or "").strip()
        background_collection = (
            str(settings.get("imageBackgroundCollection") or "").strip() or None
        )
        reel_resolution = self._reel_background_resolution(base_resolution)
        auto_reel = (
            bool(getattr(batch, "auto_reel_after_video", False))
            and reel_resolution is not None
        )
        plan = _profile_image_plan(image_config, settings, auto_reel=auto_reel)
        need_long_bg = plan["long_background"]
        need_long_th = plan["long_thumbnail"]
        need_reel_bg = plan["reel_background"]
        need_reel_th = plan["reel_thumbnail"]
        if not (need_long_bg or need_long_th or need_reel_bg or need_reel_th):
            return []

        # Loop over only the orientations that are needed. When a reel image is
        # selected without the 16:9 background checkbox, the landscape job is
        # still composed here as the shared prompt/style template but is not
        # persisted unless long_background is actually selected.
        loop_kinds: list[ImageKind] = []
        if ImageKind.BACKGROUND in kinds and (need_long_bg or need_reel_bg):
            loop_kinds.append(ImageKind.BACKGROUND)
        if ImageKind.THUMBNAIL in kinds and (need_long_th or need_reel_th):
            loop_kinds.append(ImageKind.THUMBNAIL)

        existing_reel_bg = (
            existing.get(
                self._album_image_job_key(
                    profile_id, ImageKind.BACKGROUND, channel_role, reel_resolution
                )
            )
            if reel_resolution
            else None
        )
        existing_reel_th = (
            existing.get(
                self._album_image_job_key(
                    profile_id, ImageKind.THUMBNAIL, channel_role, reel_resolution
                )
            )
            if reel_resolution
            else None
        )
        reel_background_job_id: UUID | None = (
            existing_reel_bg.id if existing_reel_bg is not None else None
        )

        jobs: list[ImageJob] = []
        background_job_id: UUID | None = None
        background_style: Any | None = None
        background_for_reel: ImageJob | None = None
        thumbnail_for_reel: ImageJob | None = None
        routed_bg_provider = await self._routed_image_provider("background_image")
        routed_thumb_provider = await self._routed_image_provider("thumbnail_image")
        for kind in loop_kinds:
            slot_key = self._album_image_job_key(
                profile_id, kind, channel_role, base_resolution
            )
            existing_job = existing.get(slot_key)
            if existing_job is not None:
                if kind == ImageKind.BACKGROUND:
                    background_job_id = existing_job.id
                    background_for_reel = existing_job
                    if (
                        getattr(existing_job, "prompt_style_id", None)
                        and self._image_prompt_library is not None
                    ):
                        background_style = await self._image_prompt_library.get_style(
                            existing_job.prompt_style_id
                        )
                elif thumbnail_for_reel is None:
                    thumbnail_for_reel = existing_job
                continue

            style = None
            thumbnail_text = ""
            thumbnail_lockup = None
            if kind == ImageKind.BACKGROUND:
                profile_prompt = image_config.get("background_prompt", "")
                input_image_path = await self._resolve_sample_reference_path(
                    settings=settings,
                    kind=kind,
                    exclude=sample_usage.get(kind, []),
                )
                if input_image_path:
                    sample_usage.setdefault(kind, []).append(input_image_path)
                style_reference_path = None
                source_job_id = None
            else:
                profile_prompt = image_config.get("thumbnail_prompt", "")
                input_image_path = None
                if thumbnail_mode == "background_text":
                    if background_job_id is None:
                        raise ValidationError(
                            "Thumbnail: AI text on background needs a generated background. "
                            "Switch this channel to Background + Thumbnail, or set Thumbnail "
                            "generation to Composite / User Provided.",
                            details={
                                "profile_id": str(profile_id),
                                "channel_role": channel_role.value,
                            },
                        )
                    style_reference_path = None
                else:
                    style_reference_path = await self._resolve_sample_reference_path(
                        settings=settings,
                        kind=kind,
                        exclude=sample_usage.get(kind, []),
                    )
                    if style_reference_path:
                        sample_usage.setdefault(kind, []).append(style_reference_path)
                source_job_id = background_job_id
                if source_job_id is None:
                    input_image_path = style_reference_path

            use_text_preset_for_kind = (
                use_text_presets
                and kind == ImageKind.THUMBNAIL
                and thumbnail_mode == "background_text"
            )
            if is_admin_prompt_source(settings, kind):
                paired_style = None
                if (
                    kind == ImageKind.THUMBNAIL
                    and background_style is not None
                    and self._image_prompt_library is not None
                ):
                    if use_text_preset_for_kind:
                        paired_style = await self._image_prompt_library.pick_paired_thumbnail(
                            background_sort_order=int(background_style.sort_order),
                            exclude_ids=prompt_usage.get(ImageKind.THUMBNAIL, []),
                            text_mode="lockup",
                        )
                    if paired_style is None:
                        paired_style = await self._image_prompt_library.pick_paired_thumbnail(
                            background_sort_order=int(background_style.sort_order),
                            exclude_ids=prompt_usage.get(ImageKind.THUMBNAIL, []),
                            text_mode="legacy",
                        )
                if paired_style is not None:
                    style = paired_style
                    lockup_mode = bool(
                        use_text_preset_for_kind
                        and str(getattr(style, "text_mode", "") or "").strip().lower()
                        == "lockup"
                    )
                    prompt_usage.setdefault(kind, []).append(style.id)
                else:
                    style, lockup_mode = await self._pick_admin_prompt_style_with_lockup_fallback(
                        kind=kind,
                        batch=batch,
                        used_prompt_ids=prompt_usage,
                        previous_batch_id=previous_batch_id,
                        text_mode="lockup" if use_text_preset_for_kind else None,
                        tag=background_collection if kind == ImageKind.BACKGROUND else None,
                    )
                if kind == ImageKind.BACKGROUND:
                    background_style = style
                ui_prompt = style.prompt_text
                if kind == ImageKind.THUMBNAIL:
                    if lockup_mode:
                        record = await self._pick_thumbnail_text(batch, text_usage)
                        if record is not None:
                            from platform_api.services.thumbnail_composite import (
                                ThumbnailTextLockup,
                            )

                            thumbnail_lockup = ThumbnailTextLockup(
                                title=record.title,
                                subtitle=record.subtitle or "",
                                subline=record.subline or "",
                                placement=record.placement,
                                alignment=record.alignment,
                                style_hint=record.style_hint or "",
                            )
                    else:
                        thumbnail_text = self._resolve_style_text(
                            style,
                            song=song,
                            album=album_label,
                            channel=channel_name,
                        )
            else:
                ui_prompt = self._get_user_image_prompt(settings, kind)

            if kind == ImageKind.THUMBNAIL and not thumbnail_text:
                thumbnail_text = (
                    str(song.title or "").strip()
                    or album_label
                    or "NEW MUSIC"
                )

            prompt = self._compose_image_prompt(
                song=song,
                batch=batch,
                channel_role=channel_role,
                profile_prompt=profile_prompt,
                user_prompt=ui_prompt,
            )
            if kind == ImageKind.BACKGROUND:
                prompt = enrich_background_prompt(prompt, resolution=base_resolution)
            elif thumbnail_mode == "background_text":
                from platform_api.services.thumbnail_composite import (
                    enrich_thumbnail_background_text_prompt,
                    enrich_thumbnail_reference_prompt,
                    enrich_thumbnail_text_lockup,
                )

                if thumbnail_lockup is not None:
                    prompt = enrich_thumbnail_text_lockup(
                        prompt, thumbnail_lockup, resolution=base_resolution
                    )
                elif style is not None and is_admin_prompt_source(settings, kind):
                    # Legacy admin-library thumbnail prompt: force the supplied
                    # background to remain the exact base image.
                    prompt = enrich_thumbnail_reference_prompt(
                        await self._themed_thumbnail_prompt(batch, prompt),
                        resolution=base_resolution,
                    )
                else:
                    prompt = enrich_thumbnail_background_text_prompt(
                        prompt,
                        await self._themed_thumbnail_text(batch, thumbnail_text),
                        resolution=base_resolution,
                    )
            elif thumbnail_mode == "composite":
                from platform_api.services.image_source_mode import is_prompt_only_source

                prompt = enrich_thumbnail_prompt(
                    prompt,
                    prompt_only=is_prompt_only_source(settings, ImageKind.THUMBNAIL),
                    resolution=base_resolution,
                )
            prompt = self._validate_image_prompt(prompt, kind)

            job = ImageJob(
                id=uuid4(),
                song_id=song.id,
                user_id=batch.user_id,
                batch_id=batch.id,
                profile_id=profile_id,
                kind=kind,
                channel_role=channel_role,
                prompt=prompt or None,
                provider=(
                    routed_thumb_provider
                    if kind == ImageKind.THUMBNAIL
                    else routed_bg_provider
                ),
                resolution=base_resolution,
                style_strength=float(image_config.get("style_strength", 0.6)),
                input_image_path=input_image_path,
                style_reference_path=style_reference_path,
                source_job_id=source_job_id,
                prompt_style_id=UUID(style.id) if style is not None else None,
                source_mode=normalize_image_kind_source_mode(settings, kind),
                thumbnail_mode=(
                    thumbnail_mode if kind == ImageKind.THUMBNAIL else None
                ),
                status=TaskStatus.PENDING,
                attempt_count=0,
            )
            if kind == ImageKind.BACKGROUND:
                background_job_id = job.id
                background_for_reel = job
                if need_long_bg:
                    jobs.append(job)
            else:
                thumbnail_for_reel = job
                if need_long_th:
                    jobs.append(job)

        # Reel (9:16) background: same prompt, provider, style and reference as
        # the 16:9 background, generated into a separate portrait image job.
        if need_reel_bg and reel_resolution and background_for_reel is not None:
            if existing_reel_bg is None:
                source_bg = background_for_reel
                source_style = getattr(source_bg, "style_strength", None)
                if source_style is None:
                    source_style = image_config.get("style_strength", 0.6)
                reel_bg_job = ImageJob(
                    id=uuid4(),
                    song_id=getattr(source_bg, "song_id", None) or song.id,
                    user_id=batch.user_id,
                    batch_id=batch.id,
                    profile_id=profile_id,
                    kind=ImageKind.BACKGROUND,
                    channel_role=channel_role,
                    prompt=adapt_prompt_for_resolution(
                        getattr(source_bg, "prompt", None), reel_resolution
                    )
                    or None,
                    provider=getattr(source_bg, "provider", None),
                    resolution=reel_resolution,
                    style_strength=float(source_style),
                    input_image_path=getattr(source_bg, "input_image_path", None),
                    style_reference_path=getattr(source_bg, "style_reference_path", None),
                    source_job_id=None,
                    prompt_style_id=getattr(source_bg, "prompt_style_id", None),
                    source_mode=getattr(source_bg, "source_mode", None),
                    thumbnail_mode=None,
                    status=TaskStatus.PENDING,
                    attempt_count=0,
                )
                jobs.append(reel_bg_job)
                reel_background_job_id = reel_bg_job.id

        # Reel (9:16) thumbnail: same prompt/style/text as the long thumbnail,
        # composed from the portrait background and fitted for 9:16 typography.
        if (
            need_reel_th
            and reel_resolution
            and existing_reel_th is None
            and reel_background_job_id is not None
            and thumbnail_for_reel is not None
        ):
            from platform_api.services.thumbnail_composite import (
                thumbnail_prompt_for_resolution,
            )

            reel_prompt = thumbnail_prompt_for_resolution(
                str(thumbnail_for_reel.prompt or ""), reel_resolution
            )
            reel_prompt = self._validate_image_prompt(reel_prompt, ImageKind.THUMBNAIL)
            jobs.append(
                ImageJob(
                    id=uuid4(),
                    song_id=thumbnail_for_reel.song_id or song.id,
                    user_id=batch.user_id,
                    batch_id=batch.id,
                    profile_id=profile_id,
                    kind=ImageKind.THUMBNAIL,
                    channel_role=channel_role,
                    prompt=reel_prompt or None,
                    provider=thumbnail_for_reel.provider or routed_thumb_provider,
                    resolution=reel_resolution,
                    style_strength=float(
                        thumbnail_for_reel.style_strength
                        if thumbnail_for_reel.style_strength is not None
                        else image_config.get("style_strength", 0.6)
                    ),
                    input_image_path=(
                        None
                        if reel_background_job_id is not None
                        else thumbnail_for_reel.input_image_path
                    ),
                    style_reference_path=thumbnail_for_reel.style_reference_path,
                    source_job_id=reel_background_job_id,
                    prompt_style_id=thumbnail_for_reel.prompt_style_id,
                    source_mode=thumbnail_for_reel.source_mode
                    or normalize_image_kind_source_mode(settings, ImageKind.THUMBNAIL),
                    thumbnail_mode=thumbnail_for_reel.thumbnail_mode or thumbnail_mode,
                    status=TaskStatus.PENDING,
                    attempt_count=0,
                )
            )

        return jobs

    async def _pick_admin_prompt_style(
        self,
        *,
        kind: ImageKind,
        batch: Batch,
        used_prompt_ids: dict[ImageKind, list[str]],
        previous_batch_id: UUID | None,
        text_mode: str | None = None,
        tag: str | None = None,
        extra_exclude_ids: list[str] | None = None,
    ) -> Any:
        from platform_api.exceptions import ValidationError
        from platform_api.services.image_source_mode import empty_prompt_library_message

        if self._image_prompt_library is None:
            raise ValidationError(
                empty_prompt_library_message(kind),
                details={"kind": kind.value, "source": "admin_library"},
            )
        exclude_ids = list(used_prompt_ids.get(kind, []))
        for style_id in extra_exclude_ids or []:
            value = str(style_id or "").strip()
            if value and value not in exclude_ids:
                exclude_ids.append(value)
        style = await self._image_prompt_library.pick_style(
            user_id=batch.user_id,
            kind=kind,
            batch_id=batch.id,
            exclude_ids=exclude_ids,
            previous_batch_id=previous_batch_id,
            text_mode=text_mode,
            tag=tag,
        )
        used_prompt_ids.setdefault(kind, []).append(style.id)
        return style

    async def _pick_admin_prompt_style_with_lockup_fallback(
        self,
        *,
        kind: ImageKind,
        batch: Batch,
        used_prompt_ids: dict[ImageKind, list[str]],
        previous_batch_id: UUID | None,
        text_mode: str | None = None,
        tag: str | None = None,
        extra_exclude_ids: list[str] | None = None,
    ) -> tuple[Any, bool]:
        """Pick an admin style, falling back to legacy when no lockup style exists.

        Returns ``(style, lockup_applied)``. When the caller asks for lockup
        text but the library has no active lockup thumbnail styles, a legacy
        thumbnail prompt is used instead. This keeps standalone thumbnail
        prompts usable while the thumbnail text library remains populated for
        future lockup styles.
        """
        from platform_api.exceptions import ValidationError

        if text_mode == "lockup":
            try:
                style = await self._pick_admin_prompt_style(
                    kind=kind,
                    batch=batch,
                    used_prompt_ids=used_prompt_ids,
                    previous_batch_id=previous_batch_id,
                    text_mode="lockup",
                    tag=tag,
                    extra_exclude_ids=extra_exclude_ids,
                )
                return style, True
            except ValidationError:
                logger.info(
                    "No active lockup thumbnail styles; falling back to legacy "
                    "thumbnail prompts for batch %s.",
                    batch.id,
                )

        style = await self._pick_admin_prompt_style(
            kind=kind,
            batch=batch,
            used_prompt_ids=used_prompt_ids,
            previous_batch_id=previous_batch_id,
            text_mode=None,
            tag=tag,
            extra_exclude_ids=extra_exclude_ids,
        )
        return style, False

    def _resolve_style_text(
        self,
        style: Any,
        *,
        song: Song,
        album: str,
        channel: str,
    ) -> str:
        if self._image_prompt_library is None:
            return ""
        return self._image_prompt_library.resolve_text_template(
            style,
            title=str(song.title or ""),
            album=album,
            channel=channel,
        )

    async def _pick_thumbnail_text(
        self, batch: Batch, used_text_ids: list[str]
    ) -> Any | None:
        if self._thumbnail_text_library is None:
            return None
        record = await self._thumbnail_text_library.pick_text(
            user_id=batch.user_id,
            batch_id=batch.id,
            exclude_ids=used_text_ids,
        )
        used_text_ids.append(record.id)
        return record

    @staticmethod
    def _validate_image_prompt(prompt: str, kind: ImageKind) -> str:
        from platform_api.exceptions import ValidationError
        from platform_api.services.generation_service import IMAGE_MAX_PROMPT_LENGTH

        value = str(prompt or "").strip()
        if len(value) > IMAGE_MAX_PROMPT_LENGTH:
            kind_label = "Background" if kind == ImageKind.BACKGROUND else "Thumbnail"
            raise ValidationError(
                f"{kind_label}: Image prompt exceeds maximum length of "
                f"{IMAGE_MAX_PROMPT_LENGTH} characters. Shorten the admin prompt or "
                "switch the prompt source to My prompt.",
                details={
                    "kind": kind.value,
                    "prompt_length": len(value),
                    "max_length": IMAGE_MAX_PROMPT_LENGTH,
                },
            )
        return value

    @staticmethod
    def _normalize_image_source_mode(settings: dict[str, Any]) -> str:
        return (
            "manual"
            if str(settings.get("imageSourceMode", "") or "").strip().lower() == "manual"
            else "ai"
        )

    @staticmethod
    def _sanitize_music_file_name(value: str) -> str:
        return re.sub(
            r"\s+",
            " ",
            re.sub(r'[\\/:*?"<>|]', "_", str(value or "")),
        ).strip()[:120]

    @staticmethod
    def _build_suno_download_target_path(
        *,
        output_dir: str,
        title: str,
        track_no: int | None,
        variant: str,
    ) -> str | None:
        normalized_dir = str(output_dir or "").strip()
        if not normalized_dir:
            return None
        base = BatchService._sanitize_music_file_name(title) or "track"
        prefix = f"{max(1, int(track_no))}. " if isinstance(track_no, int) else ""
        suffix = "OK" if str(variant).lower() == "primary" else "Alt"
        # ntpath.join keeps the Windows separators the desktop client expects even
        # when the API runs on Linux; Path/ on a Linux host would emit "/".
        return ntpath.join(normalized_dir, f"{prefix}{base}_{suffix}.mp3")

    @staticmethod
    def _resolve_profile_image_kinds(image_config: dict[str, Any]) -> list[ImageKind]:
        mode = str(image_config.get("mode", "bg_thumb") or "bg_thumb").strip().lower()
        if mode == "thumb_only":
            return [ImageKind.THUMBNAIL]
        if mode == "bg_only":
            return [ImageKind.BACKGROUND]
        return [ImageKind.BACKGROUND, ImageKind.THUMBNAIL]

    async def _assign_batch_run_directories_if_needed(
        self,
        batch: Batch,
        *,
        ok_album: str,
        alt_album: str | None = None,
    ) -> Batch:
        fresh = await self._batch_repo.get_batch_by_id(batch.id)
        if fresh is not None:
            batch = fresh
        if str(batch.ok_run_dir or "").strip() and str(batch.alt_run_dir or "").strip():
            return batch
        ok_album_text = str(ok_album or batch.ok_album or "").strip()
        if not ok_album_text:
            return batch
        alt_album_text = str(alt_album or batch.alt_album or "").strip()
        if not alt_album_text or self._album_names_equal(alt_album_text, ok_album_text):
            alt_album_text = self._fallback_distinct_album(ok_album_text)
        if self._settings_service is None:
            return batch
        settings = await self._settings_service.get_merged_settings(
            user_id=batch.user_id,
            include_sensitive=False,
        )
        from_date = batch.planned_from_date
        if from_date is None:
            from_date = batch.created_at.date() if batch.created_at else date.today()
        ok_run_dir, alt_run_dir = await self._resolve_batch_run_directories(
            ok_profile_id=batch.ok_profile_id,
            alt_profile_id=batch.alt_profile_id,
            from_date=from_date,
            ok_run_dir=None,
            alt_run_dir=None,
            ok_album=ok_album_text,
            alt_album=alt_album_text,
            settings=settings,
        )
        if not ok_run_dir and not alt_run_dir:
            return batch
        locked_ok, locked_alt = await self._batch_repo.claim_batch_run_directories(
            batch.id,
            ok_run_dir=ok_run_dir,
            alt_run_dir=alt_run_dir,
        )
        batch.ok_run_dir = locked_ok or ok_run_dir
        batch.alt_run_dir = locked_alt or alt_run_dir
        return batch

    def _db_pool(self) -> Any | None:
        """The batch repository owns the pool; services reach it through here."""
        return getattr(self._batch_repo, "_pool", None)

    @asynccontextmanager
    async def _album_naming_lock(self, user_id: str):
        """Serialize first-album naming per user across draft workers.

        Uses a session-level PostgreSQL advisory lock on a dedicated pooled
        connection. If the lock is unavailable (for example a lightweight unit
        test double), generation continues without it.
        """
        pool = self._db_pool()
        if pool is None or not hasattr(pool, "acquire"):
            yield
            return
        try:
            keyspace = 0x43414D58  # "CAMX"
            user_key = int.from_bytes(UUID(str(user_id)).bytes[:4], "big", signed=True)
        except Exception:
            yield
            return
        conn = None
        locked = False
        try:
            conn = await pool.acquire()
            await conn.execute("SELECT pg_advisory_lock($1, $2)", keyspace, user_key)
            locked = True
        except Exception:
            logger.debug("Album naming lock unavailable for %s", user_id, exc_info=True)
        try:
            yield
        finally:
            if conn is not None:
                if locked:
                    try:
                        await conn.execute(
                            "SELECT pg_advisory_unlock($1, $2)", keyspace, user_key
                        )
                    except Exception:
                        logger.debug(
                            "Album naming unlock failed for %s", user_id, exc_info=True
                        )
                try:
                    await pool.release(conn)
                except Exception:
                    logger.debug(
                        "Album naming connection release failed for %s",
                        user_id,
                        exc_info=True,
                    )

    async def _resolve_batch_run_directories(
        self,
        *,
        ok_profile_id: UUID,
        alt_profile_id: UUID,
        from_date: date,
        ok_run_dir: str | None,
        alt_run_dir: str | None,
        ok_album: str | None,
        alt_album: str | None = None,
        settings: dict[str, Any],
    ) -> tuple[str | None, str | None]:
        resolved_ok = normalize_run_key(ok_run_dir)
        resolved_alt = normalize_run_key(alt_run_dir)
        if resolved_ok and resolved_alt and resolved_ok != resolved_alt:
            return resolved_ok, resolved_alt

        ok_profile = await self._profile_repo.get_by_id(ok_profile_id)
        alt_profile = await self._profile_repo.get_by_id(alt_profile_id)
        if ok_profile is None or alt_profile is None:
            return resolved_ok, resolved_alt

        ok_folder = str(ok_profile.folder_name or ok_profile.name or "").strip()
        alt_folder = str(alt_profile.folder_name or alt_profile.name or "").strip()
        if not ok_folder or not alt_folder:
            return resolved_ok, resolved_alt

        # Optional uniqueness listing only when a real local folder exists on this host.
        # Production API is Linux — user Windows sunoOutputDir is never listed there.
        base_dir = str(settings.get("sunoOutputDir") or settings.get("downloadsDir") or "").strip()
        existing_ok: list[str] = []
        existing_alt: list[str] = []
        if base_dir and Path(base_dir).is_dir():
            existing_ok = list_run_folder_entries(base_dir, ok_folder)
            existing_alt = list_run_folder_entries(base_dir, alt_folder)

        # The API host cannot see the user's Windows folder, so the batches table
        # is the record of run folders already handed out to these channels.
        # Without it every same-day rerun reused the same folder.
        try:
            pool = self._db_pool()
            if pool is None:
                raise RuntimeError("batch repository has no pool")
            rows = await pool.fetch(
                """
                SELECT ok_profile_id, ok_run_dir, alt_profile_id, alt_run_dir
                FROM batches
                WHERE ok_profile_id = $1 OR alt_profile_id = $1
                   OR ok_profile_id = $2 OR alt_profile_id = $2
                """,
                ok_profile_id,
                alt_profile_id,
            )
        except Exception:
            logger.warning(
                "Could not read previous run folders for %s/%s; planning without them",
                ok_profile_id,
                alt_profile_id,
                exc_info=True,
            )
            rows = []
        for row in rows:
            for profile_key, run_key, bucket_ok, bucket_alt in (
                ("ok_profile_id", "ok_run_dir", existing_ok, existing_alt),
                ("alt_profile_id", "alt_run_dir", existing_alt, existing_ok),
            ):
                try:
                    profile_value = str(row[profile_key] or "")
                    key = str(row[run_key] or "")
                except Exception:
                    continue
                name = ntpath.basename(key.replace("/", "\\"))
                if not name:
                    continue
                if profile_value == str(ok_profile_id):
                    bucket_ok.append(name)
                if profile_value == str(alt_profile_id):
                    bucket_alt.append(name)
        existing_ok = sorted(set(existing_ok))
        existing_alt = sorted(set(existing_alt))

        planned = plan_relative_run_directories(
            ok_profile_folder=ok_folder,
            alt_profile_folder=alt_folder,
            run_label=build_run_folder_label(run_date=from_date, album=ok_album),
            ok_run_label=build_run_folder_label(run_date=from_date, album=ok_album),
            alt_run_label=build_run_folder_label(
                run_date=from_date,
                album=(
                    alt_album
                    if alt_album
                    and not self._album_names_equal(str(alt_album), str(ok_album or ""))
                    else self._fallback_distinct_album(str(ok_album or "Album"))
                ),
            ),
            existing_ok_entries=existing_ok,
            existing_alt_entries=existing_alt,
        )
        if not resolved_ok:
            resolved_ok = normalize_run_key(planned.ok_run_dir)
        if not resolved_alt or resolved_alt == resolved_ok:
            resolved_alt = normalize_run_key(planned.alt_run_dir)
        return resolved_ok, resolved_alt

    @staticmethod
    def _batch_roles_share_run_dir(batch: Batch) -> bool:
        ok_dir = str(batch.ok_run_dir or "").strip()
        alt_dir = str(batch.alt_run_dir or "").strip()
        return bool(ok_dir and alt_dir and ok_dir == alt_dir)

    @staticmethod
    def _resolve_batch_run_dir(batch: Batch, channel_role: ChannelRole) -> str:
        if channel_role == ChannelRole.OK:
            return str(batch.ok_run_dir or "").strip()
        return str(batch.alt_run_dir or "").strip()

    def _resolve_manual_asset_outputs(
        self,
        *,
        run_dir: str,
        kinds: list[ImageKind],
        channel_role: ChannelRole,
        role_disambiguate: bool,
    ) -> dict[ImageKind, str] | None:
        asset_paths = resolve_channel_asset_paths(
            run_dir,
            channel_role=channel_role,
            role_disambiguate=role_disambiguate,
        )
        outputs: dict[ImageKind, str] = {}
        if ImageKind.BACKGROUND in kinds:
            # Export/manual BG sync needs background only (thumbnail is YouTube-only).
            if not compute_long_ready(asset_paths) and not compute_reel_ready(asset_paths):
                return None
            outputs[ImageKind.BACKGROUND] = str(
                asset_paths.get("background_16x9_path")
                or asset_paths.get("background_9x16_path")
                or ""
            )
        if ImageKind.THUMBNAIL in kinds:
            thumb_path = (
                asset_paths.get("thumbnail_16x9_path")
                or asset_paths.get("thumbnail_9x16_path")
            )
            if not thumb_path:
                return None
            outputs[ImageKind.THUMBNAIL] = str(thumb_path)
        if any(not value for value in outputs.values()):
            return None
        return outputs

    async def _sync_batch_channel_asset_manifests(
        self,
        *,
        batch: Batch,
        settings: dict[str, Any],
    ) -> None:
        source_mode = self._normalize_image_source_mode(settings)
        role_disambiguate = self._batch_roles_share_run_dir(batch)
        for profile_id, channel_role in (
            (batch.ok_profile_id, ChannelRole.OK),
            (batch.alt_profile_id, ChannelRole.ALT),
        ):
            if profile_id is None:
                continue
            run_dir = self._resolve_batch_run_dir(batch, channel_role)
            if not run_dir:
                continue
            asset = build_batch_channel_assets(
                batch_id=batch.id,
                user_id=batch.user_id,
                profile_id=profile_id,
                role=channel_role,
                run_dir=run_dir,
                source_mode=source_mode,
                role_disambiguate=role_disambiguate,
            )
            await self._batch_repo.upsert_batch_channel_assets(asset)

    def _build_manual_jobs_for_profile(
        self,
        *,
        song: Song,
        batch: Batch,
        profile_id: UUID,
        channel_role: ChannelRole,
        image_config: dict[str, Any],
        kinds: list[ImageKind],
        settings: dict[str, Any],
    ) -> list[ImageJob]:
        run_dir = self._resolve_batch_run_dir(batch, channel_role)
        outputs = self._resolve_manual_asset_outputs(
            run_dir=run_dir,
            kinds=kinds,
            channel_role=channel_role,
            role_disambiguate=self._batch_roles_share_run_dir(batch),
        )
        if not outputs:
            return []

        jobs: list[ImageJob] = []
        for kind in kinds:
            profile_prompt = image_config.get(
                "background_prompt" if kind == ImageKind.BACKGROUND else "thumbnail_prompt",
                "",
            )
            ui_prompt = self._get_user_image_prompt(settings, kind)
            prompt = self._compose_image_prompt(
                song=song,
                batch=batch,
                channel_role=channel_role,
                profile_prompt=profile_prompt,
                user_prompt=ui_prompt,
            )
            jobs.append(
                ImageJob(
                    id=uuid4(),
                    song_id=song.id,
                    user_id=batch.user_id,
                    batch_id=batch.id,
                    profile_id=profile_id,
                    kind=kind,
                    channel_role=channel_role,
                    prompt=prompt or None,
                    provider="manual",
                    resolution=image_config.get("resolution", "1920x1080"),
                    style_strength=float(image_config.get("style_strength", 0.6)),
                    status=TaskStatus.SUCCESS,
                    attempt_count=0,
                    output_image_path=outputs[kind],
                )
            )
        return jobs

    @staticmethod
    def _normalize_prompt_tokens(template: str, song: Song, *, album_label: str = "") -> str:
        value = str(template or "").strip()
        if not value:
            return ""
        album = str(album_label or song.album or "").strip()
        return value.replace("{title}", song.title or "").replace("{album}", album)

    def _compose_image_prompt(
        self,
        *,
        song: Song,
        batch: Batch | None = None,
        channel_role: ChannelRole | None = None,
        profile_prompt: Any,
        user_prompt: str,
    ) -> str:
        album_label = ""
        if batch is not None and channel_role is not None:
            album_label = self._channel_album_label(batch, channel_role)
        parts = [
            self._normalize_prompt_tokens(
                str(profile_prompt or ""),
                song,
                album_label=album_label,
            ),
            self._normalize_prompt_tokens(user_prompt, song, album_label=album_label),
        ]
        return "\n\n".join(part for part in parts if part).strip()

    @staticmethod
    def _get_user_image_prompt(settings: dict[str, Any], kind: ImageKind) -> str:
        if kind == ImageKind.BACKGROUND:
            prompt = settings.get("imageBackgroundPrompt", settings.get("imagePrompt", ""))
        else:
            prompt = settings.get("imageThumbnailPrompt", "")
        return str(prompt or "").strip()

    @staticmethod
    def _coerce_setting_paths(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item or "").strip() for item in value if str(item or "").strip()]

    @staticmethod
    def _list_directory_images(directory: str) -> list[str]:
        base = Path(str(directory or "").strip()).expanduser()
        if not base.exists() or not base.is_dir():
            return []
        supported = {".png", ".jpg", ".jpeg", ".webp"}
        return sorted(
            str(path)
            for path in base.iterdir()
            if path.is_file() and path.suffix.lower() in supported
        )

    async def _resolve_sample_reference_path(
        self,
        *,
        settings: dict[str, Any],
        kind: ImageKind,
        exclude: list[str] | None = None,
    ) -> str | None:
        from platform_api.services.image_source_mode import (
            is_personal_reference_source,
            is_prompt_only_source,
            personal_reference_not_ready_message,
        )
        from platform_api.exceptions import ValidationError

        if is_prompt_only_source(settings, kind):
            return None
        if is_personal_reference_source(settings, kind):
            raise ValidationError(
                personal_reference_not_ready_message(kind),
                details={"kind": str(getattr(kind, "value", kind))},
            )
        if self._image_sample_rotation is None:
            return None
        chosen = await self._image_sample_rotation.pick_sample_path(
            settings=settings,
            kind=kind,
            exclude=exclude,
        )
        if chosen:
            return chosen
        kind_label = "Background" if kind == ImageKind.BACKGROUND else "Thumbnail"
        raise ValidationError(
            f"{kind_label}: No Category sample packs are available on the server. "
            "Upload admin sample packs, or switch source to Prompt only.",
            details={"kind": str(getattr(kind, "value", kind)), "source": "category"},
        )
