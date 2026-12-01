"""Consumer music-web generation: quota, submit, list, download proxy."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time

import httpx
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID, uuid4
from urllib.parse import quote, urlparse


def _callback_base_is_public(url: str) -> bool:
    """True when the Studio callback base is an absolute, publicly reachable URL.

    Suno rejects callbacks targeting a local or private host, and the Suno
    client silently falls back to ``https://localhost`` when nothing is
    configured. A non-empty value is therefore not enough: a localhost value is
    exactly as broken as an unset one and must not be reported as ready.
    """
    from ipaddress import ip_address

    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ip = ip_address(host)
    except ValueError:
        return True
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    )

from fastapi.responses import Response, StreamingResponse

from platform_api.ai.purposes.vocal_profile import truncate_suno_style
from platform_api.ai.registry import DEFAULT_SUNO_MUSIC_MODEL, SUNO_MUSIC_MODEL_IDS
from platform_api.exceptions import (
    ConflictError,
    ExternalServiceError,
    ForbiddenError,
    NotFoundError,
    PlatformAPIError,
    QuotaExceededError,
    RateLimitedError,
    ValidationError,
)
from platform_api.models.enums import TaskStatus
from platform_api.models.products import (
    SUNO_TASK_SOURCE_WEB_MUSIC,
    WEB_MUSIC_CREDITS_PER_SONG,
)
from platform_api.ports.generation_port import SunoRequest
from platform_api.services.billing_calendar import billing_month_start, billing_today, billing_usage_date
from platform_api.services.audio_preview_trim import PreviewTrimError, trim_audio_bytes
from platform_api.services.web_music_previews import (
    PREVIEW_PER_MODEL_LIMIT,
    PREVIEW_SECONDS,
    is_preview_model,
    model_label,
    preview_quota_payload,
)
from platform_api.services.content_pool_service import (
    ClaimedPoolItem,
    build_forced_opening_text,
    claim_pool_item,
    finalize_pool_item,
    release_claimed_items,
)
from platform_api.services.generation_service import GenerationService
from platform_api.services.suno_audio_resolver import (
    download_suno_mp3_bytes,
    download_suno_wav_bytes,
    fetch_timestamped_lrc_with_pool,
    recover_suno_task_download_urls,
    refresh_suno_task_download_urls,
    urls_from_generate_poll,
    validate_mp3_bytes,
    validate_wav_bytes,
    variant_url_candidates,
)
from platform_api.services.streaming_upload_service import StreamingUploadService
from platform_api.services.audio_origin_proxy import (
    bounded_mp3_response,
    is_camxora_audio_proxy_url,
    is_initial_play_range,
    proxy_origin_audio,
)
from platform_api.services.storage_service import StorageServiceError
from platform_api.http_paths import canonical_api_path
from platform_api.services.web_music_play_tokens import (
    create_play_token,
    play_url_for_token,
    resolve_play_token,
)
from platform_api.services.suno_lrc import lrc_to_srt, looks_like_lrc
from platform_api.services.suno_status_messages import (
    SUNO_PENDING_STATUSES,
    normalize_suno_status,
)

logger = logging.getLogger(__name__)

_DEFAULT_SLIDER_VALUE = 0.5

# Read-path provider polls are only a fallback for a missing callback. Every
# `GET /web-music/generations/{id}` used to poll Suno inline across *all* pool
# keys (up to PLATFORM_SUNO_TIMEOUT_SECONDS each), and the browser polls that
# route every few seconds. Under load those requests piled up for minutes and
# starved the API: production auth refresh took 13-90s and returned 499/502.
# Coalesce them process-wide: at most one bounded poll per task per window.
_PENDING_POLL_TTL_SECONDS = 5.0
_PENDING_POLL_TIMEOUT_SECONDS = 12.0
_PENDING_POLL_CACHE_MAX = 5000
_pending_poll_results: dict[str, tuple[float, Any]] = {}
_pending_poll_inflight: set[str] = set()


def reset_pending_poll_cache() -> None:
    """Test hook: clear the read-path poll coalescer."""
    _pending_poll_results.clear()
    _pending_poll_inflight.clear()


def _b2_key_is_task_scoped(storage_key: str | None, task_id: UUID) -> bool:
    """True when the object path contains this task id (not a shared untitled-ok.mp3)."""
    parts = [part for part in str(storage_key or "").replace("\\", "/").split("/") if part]
    return str(task_id) in parts


def _usable_web_music_b2_key(storage_key: Any, task_id: UUID) -> str | None:
    key = str(storage_key or "").strip()
    if key and _b2_key_is_task_scoped(key, task_id):
        return key
    return None


def _clip_is_playable(row: Any, *, variant: str, task_id: UUID) -> bool:
    """True when this clip can stream from our B2 (encrypted or legacy plaintext)."""
    variant_key = "alt" if str(variant or "ok").strip().lower() == "alt" else "ok"
    pkg = str(_row_value(row, "package_status_ok" if variant_key == "ok" else "package_status_alt") or "")
    if pkg == "ready":
        return True
    packaged = _row_value(
        row, "packaged_storage_key_ok" if variant_key == "ok" else "packaged_storage_key_alt"
    )
    if packaged:
        return True
    b2_col = "b2_storage_key_ok" if variant_key == "ok" else "b2_storage_key_alt"
    return bool(_usable_web_music_b2_key(_row_value(row, b2_col), task_id))


def _normalize_slider(value: float | None, *, default: float = _DEFAULT_SLIDER_VALUE) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if 0 <= parsed <= 1:
        return parsed
    return default

_VALID_MODELS = frozenset(SUNO_MUSIC_MODEL_IDS)

# Studio edits that produce a new song. Suno surfaces these in the workspace
# feed as a pending song the moment the edit is requested, then flips that
# same row to the finished audio — never as a separate "queue" screen.
_STUDIO_SONG_OPERATION_TYPES = frozenset(
    {
        "cover",
        "remaster",
        "mashup",
        "extend",
        "add_vocals",
        "add_instrumental",
        "replace_section",
    }
)

_STUDIO_SONG_TITLE_SUFFIX = {
    "cover": "Cover",
    "remaster": "Remaster",
    "mashup": "Mashup",
    "extend": "Extended",
    "add_vocals": "Vocals",
    "add_instrumental": "Instrumental",
    "replace_section": "Edit",
}

# Automatic snapshots (§25): at most one per project per this many seconds.
AUTO_VERSION_MIN_SECONDS = 20


def _studio_song_request_hash(operation_id: Any) -> str:
    """Idempotency key that links a feed row to its studio operation."""
    return f"studio:{operation_id}"


def _clip_field(clip: Any, *names: str) -> Any:
    if not isinstance(clip, dict):
        return None
    for name in names:
        value = clip.get(name)
        if value not in (None, ""):
            return value
    return None


_STYLE_STOPWORDS = frozenset(
    {
        "and",
        "the",
        "with",
        "for",
        "that",
        "this",
        "from",
        "into",
        "over",
        "very",
        "like",
        "song",
        "music",
        "style",
    }
)


def _style_tokens(value: Any) -> set[str]:
    """Words of a style prompt, used to rank Song Radio neighbours."""
    return {
        word
        for word in re.split(r"[^a-z0-9]+", str(value or "").lower())
        if len(word) > 2 and word not in _STYLE_STOPWORDS
    }

_WEB_MUSIC_STYLE_SYSTEM_PROMPT = (
    "You are a Suno AI music production prompt engineer.\n"
    "Turn the user's notes into ONE Suno-ready style string for the style field.\n\n"
    "Rules:\n"
    "- START from the user's Styles field text. Preserve their genres, instruments, mood, and BPM when present.\n"
    "- EXPAND sparse input (e.g. \"pop\", \"sad\") into specific production detail: subgenre, tempo/BPM, "
    "instrumentation, mix texture, energy, and vocal character.\n"
    "- REFINE messy input: dedupe tags, tighten wording, use clear comma-separated descriptors.\n"
    "- If title, lyrics, or song description are provided, align mood/genre with them but do NOT quote lyrics.\n"
    "- Output ONLY the final style string — no labels, quotes, markdown, numbering, or explanation.\n"
    "- Format like Suno examples: \"urbano, electric guitar, upbeat rock, 128 BPM, eurodance, crisp drums, warm bass\"\n"
    "- Include tempo/BPM when helpful. Mention key instruments and vocal tone when relevant.\n"
    "- Do NOT include negative tags or \"avoid/no\" language (the user sets those separately).\n"
    "- Stay under 1000 characters."
)


def build_web_music_style_user_prompt(
    *,
    style: str = "",
    lyrics: str = "",
    title: str = "",
    description: str = "",
    prompt: str = "",
) -> str:
    """Build the LLM user message for Suno style enhancement."""
    style_text = str(style or prompt or "").strip()
    lyrics_text = str(lyrics or "").strip()
    title_text = str(title or "").strip()
    description_text = str(description or "").strip()

    parts: list[str] = []
    if style_text:
        parts.append(
            "User's current Styles field (expand, refine, and turn this into a proper Suno style prompt):\n"
            f"{style_text}"
        )
    if title_text:
        parts.append(f"Song title (for mood/genre context only):\n{title_text}")
    if description_text:
        parts.append(f"Song description (for mood/genre context only):\n{description_text}")
    if lyrics_text:
        excerpt = lyrics_text[:400] + ("…" if len(lyrics_text) > 400 else "")
        parts.append(f"Lyrics excerpt (for mood/genre context only — do not quote lyrics in output):\n{excerpt}")

    if not parts:
        raise ValidationError(
            "Add style tags or a song description before generating styles.",
            details={"field": "style"},
        )
    return "\n\n".join(parts)


_AI_ASSIST_UNAVAILABLE = "AI assist is temporarily unavailable. Please try again in a moment."


def reraise_text_assist_failure(exc: BaseException) -> None:
    """Map LLM/provider failures to a user-facing 502 after credits are refunded."""
    if isinstance(exc, (ValidationError, QuotaExceededError)):
        raise exc
    logger.exception("text-assist LLM failed: %s", type(exc).__name__)
    details = getattr(exc, "details", None)
    raise ExternalServiceError(
        _AI_ASSIST_UNAVAILABLE,
        is_retryable=True,
        details=details if isinstance(details, dict) else None,
    ) from exc


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, TypeError):
        return default


def _clip_display_title(row: Any, *, variant: str, fallback: str) -> str:
    key = "title_ok" if str(variant or "ok").strip().lower() != "alt" else "title_alt"
    custom = str(_row_value(row, key) or "").strip()
    return custom or fallback


def _duration_seconds(row: Any, key: str) -> float | None:
    raw = _row_value(row, key)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


# Suno's lyrics endpoint truncates its prompt at 200 characters.
_WEB_LYRICS_PROMPT_MAX = 200
_WEB_RECENT_TITLE_LIMIT = 80
_WEB_SONG_PLAN_MAX = 20
# Placeholder while the worker writes the real title from the lyrics.
_WEB_SIMPLE_TITLE_FALLBACK = "Untitled"

_PLAN_STOPWORDS = frozenset(
    {
        "a", "an", "and", "as", "at", "be", "by", "for", "from", "in", "into",
        "is", "it", "of", "on", "or", "that", "the", "this", "to", "with",
        "song", "songs", "music", "track", "tracks", "style", "sound", "vibe",
    }
)
_ROMAN = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")


def _compact_ws(value: str, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())[:limit]


# Suno refuses a lyrics prompt that reads like an artist/producer reference and
# answers with a finished job and no text: "Your prompt contains producer tag
# lowlight - we don't reference specific artists on Suno". Surface that instead
# of a generic failure, but never echo the raw provider frame.
_LYRICS_ARTIST_REFUSAL_HINTS = (
    "producer tag",
    "reference specific artists",
    "references specific artists",
)
_SUNO_FAILED_PREFIX = re.compile(r"^suno failed \([^)]*\):\s*", re.IGNORECASE)


def lyrics_failure_user_message(exc: BaseException | str) -> str:
    """Turn a lyric-generation failure into something the listener can act on."""
    raw = str(exc or "").strip()
    raw = _SUNO_FAILED_PREFIX.sub("", raw)
    lowered = raw.lower()
    if any(hint in lowered for hint in _LYRICS_ARTIST_REFUSAL_HINTS):
        return (
            "Suno refused this prompt because it reads like an artist or producer "
            "reference. Change the description and try again. Credits were refunded."
        )
    detail = _compact_ws(raw.split("\n", 1)[0], 240)
    if detail:
        return f"Suno could not write this song: {detail} Credits were refunded."
    return "This song could not be written. Credits were refunded."


def build_web_simple_lyrics_prompt(
    *,
    prompt: str = "",
    theme: str = "",
    forced_opening: str = "",
    structure_hint: str = "",
    avoid_titles: list[str] | tuple[str, ...] = (),
) -> str:
    """Compose the (max 200 char) Suno lyrics prompt for Simple mode.

    Simple mode used to forward the whole production description, which Suno
    truncates to the same 200 characters every time — identical lyrics and
    titles on every song of a batch. Keep the parts that actually differentiate
    a song (theme, forced opening line, section layout, titles to avoid) and
    drop production notes, which belong in the Suno style field.
    """
    topic = _compact_ws(theme, 60) or _compact_ws(prompt, 90)
    parts: list[str] = []
    if topic:
        parts.append(f"Lyrics: {topic}")
    opening = _compact_ws(forced_opening, 40)
    if opening:
        parts.append(f"Open: {opening}")
    cleaned = [str(item).strip()[:22] for item in avoid_titles if str(item).strip()][:2]
    if cleaned:
        parts.append("Avoid: " + ", ".join(cleaned))
    hint = _compact_ws(structure_hint, 24)
    if hint:
        parts.append(f"Sections: {hint}")
    # Add in priority order and drop whatever no longer fits Suno's limit.
    kept: list[str] = []
    for part in parts:
        candidate = " | ".join([*kept, part])
        if len(candidate) <= _WEB_LYRICS_PROMPT_MAX:
            kept.append(part)
    return " | ".join(kept)[:_WEB_LYRICS_PROMPT_MAX]


def build_web_simple_description(brief: dict[str, Any]) -> str:
    """Compose the single description Suno receives in Simple mode.

    Suno writes the title and the lyrics from this; we only keep the planned
    angle (theme + section order + an optional listener title) so a batch of ten
    songs from one description is still ten different songs.
    """
    prompt = _compact_ws(str(brief.get("prompt") or ""), 1200)
    theme = _compact_ws(str(brief.get("theme") or ""), 200)
    structure = _compact_ws(str(brief.get("structure") or ""), 120)
    title = _compact_ws(str(brief.get("title") or ""), 80)
    parts = [prompt or "An original song"]
    if theme:
        parts.append(f"The song is about {theme}")
    if structure:
        parts.append(f"Use the section order {structure}")
    if title:
        parts.append(f"Title it \"{title}\"")
    return ". ".join(part.rstrip(".") for part in parts if part)[:2000]


def ensure_lyrics_opening(lyrics: str, forced_opening: str) -> str:
    """Guarantee a content-pool opening line opens the generated lyrics."""
    opening = "\n".join(
        line.strip() for line in str(forced_opening or "").splitlines() if line.strip()
    )
    if not opening:
        return lyrics
    body = str(lyrics or "").strip()
    if not body:
        return opening
    first_line = opening.splitlines()[0].strip().lower()
    lines = body.splitlines()
    if first_line and first_line in " ".join(lines[:2]).lower():
        return body
    if lines and lines[0].strip().startswith("["):
        return lines[0] + "\n" + opening + "\n" + "\n".join(lines[1:])
    return opening + "\n" + body


def _structure_hint(headers: tuple[str, ...] | list[str]) -> str:
    labels = [re.sub(r"[\[\]]", "", str(header)).strip() for header in headers]
    return ", ".join(label for label in labels if label)[:60]


def _fallback_plan_title(prompt: str, theme: str, index: int, taken: set[str]) -> str:
    """Build a readable title when the planner returned nothing usable."""
    words = [
        word
        for word in re.findall(r"[A-Za-z0-9']+", f"{theme} {prompt}")
        if word.lower() not in _PLAN_STOPWORDS
    ]
    base = " ".join(words[:4]).title() or "New Song"
    suffix = _ROMAN[index % len(_ROMAN)]
    candidate = f"{base} {suffix}"
    if candidate.lower() in taken:
        candidate = f"{base} {index + 1}"
    return candidate[:80]


def _sanitize_song_plan(
    raw: str,
    *,
    prompt: str,
    count: int,
    avoid_titles: list[str] | tuple[str, ...] = (),
) -> list[dict[str, str]]:
    """Coerce an LLM plan into exactly ``count`` usable, distinct song ideas."""
    from platform_api.ai.parsing.response_parser import parse_json_array
    from platform_api.services.web_music_suno_guard import (
        is_valid_web_music_title,
        prepare_web_music_title,
    )

    parsed = parse_json_array(raw)
    if parsed is None:
        parsed = []
    avoid = {
        prepare_web_music_title(title=str(item), lyrics="").lower()
        for item in avoid_titles
        if str(item or "").strip()
    }
    ideas: list[dict[str, str]] = []
    taken: set[str] = set()
    for index in range(count):
        entry = parsed[index] if index < len(parsed) and isinstance(parsed[index], dict) else {}
        theme = _compact_ws(str(entry.get("theme") or ""), 220)
        structure = _compact_ws(str(entry.get("structure") or ""), 120)
        raw_title = _compact_ws(str(entry.get("title") or ""), 120)
        title = prepare_web_music_title(title=raw_title, lyrics="")
        if (
            not title
            or not is_valid_web_music_title(title)
            or title.lower() in taken
            or title.lower() in avoid
        ):
            title = _fallback_plan_title(prompt, theme, index, taken | avoid)
        taken.add(title.lower())
        ideas.append(
            {
                "title": title[:80],
                "theme": theme,
                "structure": structure,
            }
        )
    return ideas


class WebMusicService:
    def __init__(
        self,
        pool: Any,
        generation_service: GenerationService,
        credit_service: Any | None = None,
        ai_routing_service: Any | None = None,
        pricing_service: Any | None = None,
        redis: Any | None = None,
        v3_billing: Any | None = None,
        v3_grant: Any | None = None,
        v3_store: Any | None = None,
        credit_repo: Any | None = None,
        settings_repo: Any | None = None,
    ) -> None:
        self._pool = pool
        self._generation = generation_service
        self._credit_service = credit_service
        self._ai_routing = ai_routing_service
        self._pricing = pricing_service
        self._redis = redis
        self._v3_billing = v3_billing
        self._v3_grant = v3_grant
        self._v3_store = v3_store
        self._credit_repo = credit_repo
        self._settings_repo = settings_repo
        self._upload_service = StreamingUploadService(pool)
        self._open_charges: dict[str, Any] = {}

    async def usage_today(self, user_id: UUID, *, usage_date: date | None = None) -> dict[str, Any]:
        """Return credit-based quota for the create UI (credits-only)."""
        del usage_date
        return await self._usage_today_v3(user_id)

    async def has_generation_credits(self, user_id: UUID) -> bool:
        """True when the user can pay for a generation from their own balance.

        Paid plans and any positive available balance count, including the
        free daily credit grant. Used to exempt credit-funded users from the
        per-IP daily generation farm cap (abuse_detection); their credits are
        then the only gate on how many songs they generate per day.
        """
        try:
            if await self._has_pro(user_id):
                return True

            if await self._credits_only_v3_enabled():
                spendable, _music_credits, paid_web = (
                    await self._web_music_charge_bridge().spendable_credits(user_id)
                )
                return paid_web or spendable > 0

            if self._credit_service is None:
                return False
            balance = await self._credit_service.get_detailed_balance(str(user_id))
            return bool(balance.has_subscription) or int(balance.total_available) > 0
        except Exception:
            logger.debug(
                "Credit check for generation cap failed for %s", user_id, exc_info=True
            )
            return False

    async def _is_paid_queue_user(self, user_id: UUID) -> bool:
        if self._credit_service is not None:
            try:
                balance = await self._credit_service.get_detailed_balance(str(user_id))
                if bool(getattr(balance, "has_subscription", False)):
                    return True
            except Exception:
                logger.debug("Paid-queue balance check failed for %s", user_id, exc_info=True)
        if await self._credits_only_v3_enabled():
            _, _, paid_web = await self._web_music_charge_bridge().spendable_credits(user_id)
            if paid_web:
                return True
        return await self._has_pro(user_id)

    async def _queue_cap_for_user(self, user_id: UUID) -> int:
        from platform_api.services.job_types import (
            WEB_MUSIC_GENERATE_QUEUE_CAP_FREE,
            WEB_MUSIC_GENERATE_QUEUE_CAP_PAID,
        )

        if await self._is_paid_queue_user(user_id):
            return WEB_MUSIC_GENERATE_QUEUE_CAP_PAID
        return WEB_MUSIC_GENERATE_QUEUE_CAP_FREE

    async def _active_generate_queue_count(self, user_id: UUID) -> int:
        from platform_api.dependencies import get_job_queue_repo
        from platform_api.services.job_types import JOB_WEB_MUSIC_GENERATE

        try:
            return await get_job_queue_repo().count_active_for_user(
                user_id, JOB_WEB_MUSIC_GENERATE
            )
        except Exception:
            logger.debug("Generate queue count failed for %s", user_id, exc_info=True)
            return 0

    async def _with_queue_fields(self, user_id: UUID, quota: dict[str, Any]) -> dict[str, Any]:
        payload = dict(quota)
        payload["queue_limit"] = await self._queue_cap_for_user(user_id)
        payload["queue_used"] = await self._active_generate_queue_count(user_id)
        if await self._is_preview_eligible(user_id):
            payload["previews"] = await self._preview_quota_payload(user_id, eligible=True)
        return payload

    async def _is_preview_eligible(self, user_id: UUID) -> bool:
        """True for a Free-plan user whose premium models are still locked.

        ``premium_unlocked`` is the single source of truth added with the
        Free-plan model scope: it is true for paid plans, a completed pack
        purchase this month, or a wallet larger than the monthly grant. Preview
        only applies while that flag is false.
        """
        try:
            return not await self._web_music_charge_bridge().premium_unlocked(user_id)
        except Exception:
            logger.debug(
                "Preview eligibility check failed for %s", user_id, exc_info=True
            )
            # Never downgrade a possibly-paying user to a preview on an error.
            return False

    async def _preview_usage(self, user_id: UUID, period_start: date) -> dict[str, int]:
        rows = await self._pool.fetch(
            """
            SELECT model, used
            FROM web_music_preview_entitlements
            WHERE user_id = $1 AND period_start = $2
            """,
            user_id,
            period_start,
        )
        return {str(row["model"]): int(row["used"] or 0) for row in rows}

    async def _preview_quota_payload(
        self,
        user_id: UUID,
        *,
        eligible: bool,
    ) -> dict[str, Any]:
        used = await self._preview_usage(user_id, billing_month_start())
        return preview_quota_payload(used, eligible=eligible)

    async def _reserve_preview(
        self,
        user_id: UUID,
        period_start: date,
        model: str,
    ) -> bool:
        """Atomically claim this month's preview for ``model``. False = used up."""
        row = await self._pool.fetchrow(
            """
            INSERT INTO web_music_preview_entitlements (
                user_id, period_start, model, used
            )
            VALUES ($1, $2, $3, 1)
            ON CONFLICT (user_id, period_start, model) DO UPDATE
              SET used = web_music_preview_entitlements.used + 1
              WHERE web_music_preview_entitlements.used < $4
            RETURNING used
            """,
            user_id,
            period_start,
            model,
            PREVIEW_PER_MODEL_LIMIT,
        )
        return row is not None

    async def _release_preview(
        self,
        user_id: UUID,
        period_start: date,
        model: str,
    ) -> None:
        await self._pool.execute(
            """
            UPDATE web_music_preview_entitlements
            SET used = GREATEST(0, used - 1)
            WHERE user_id = $1 AND period_start = $2 AND model = $3
            """,
            user_id,
            period_start,
            model,
        )

    async def _release_preview_for_task(
        self,
        user_id: UUID,
        *,
        task_id: str | UUID | None,
    ) -> None:
        """Release a preview slot when a queued generation fails upstream.

        ``preview_released`` makes this idempotent across worker retries.
        """
        if not task_id:
            return
        try:
            parsed = UUID(str(task_id))
        except (TypeError, ValueError):
            return
        row = await self._pool.fetchrow(
            """
            UPDATE suno_tasks
            SET preview_released = TRUE
            WHERE id = $1 AND user_id = $2 AND is_preview = TRUE AND preview_released = FALSE
            RETURNING model, created_at
            """,
            parsed,
            user_id,
        )
        if row is None:
            return
        period_start = billing_month_start(billing_usage_date(row["created_at"]))
        await self._release_preview(user_id, period_start, str(row["model"] or "").strip().upper())

    async def _has_pro(self, user_id: UUID) -> bool:
        from platform_api.services.tier_service import is_pro

        return await is_pro(self._pool, user_id)

    async def _has_web_subscription(self, user_id: UUID) -> bool:
        """Web subscriptions are retired; packs are the only entitlement."""
        return False

    async def _has_paid_web_subscription(self, user_id: UUID) -> bool:
        return False

    @staticmethod
    def _legacy_pack_unlocked(balance: Any) -> bool:
        """Packs-only entitlement for the pre-v3 credit ledger.

        The Free plan's monthly grant is single-song only, so premium models and
        batch generation stay locked until a pack is bought (or the account is a
        grandfathered paid plan). Mirrors
        ``WebMusicChargeBridge.premium_unlocked`` on the v3 wallet.
        """
        return bool(getattr(balance, "has_subscription", False)) or int(
            getattr(balance, "topup_balance", 0) or 0
        ) > 0

    async def _credits_only_v3_enabled(self) -> bool:
        from platform_api.services.v3.generate_charge import (
            CREDITS_ONLY_V3_CHARGE_SETTING_KEY,
            credits_only_v3_charge_enabled,
            parse_bool_flag,
        )

        if self._settings_repo is not None:
            return await credits_only_v3_charge_enabled(self._settings_repo)
        try:
            row = await self._pool.fetchrow(
                "SELECT value FROM system_settings WHERE key = $1",
                CREDITS_ONLY_V3_CHARGE_SETTING_KEY,
            )
            raw = row["value"] if row is not None else None
            parsed = parse_bool_flag(raw)
            if parsed is not None:
                return parsed
        except Exception:
            logger.debug("credits_only_v3_charge lookup failed; using env default", exc_info=True)
        return await credits_only_v3_charge_enabled(None)

    def _web_music_charge_bridge(self) -> Any:
        from platform_api.services.v3.web_music_charge import WebMusicChargeBridge

        return WebMusicChargeBridge(
            v3_billing=self._v3_billing_service(),
            v3_grant=self._v3_grant_service(),
            v3_store=self._v3_store_service(),
            credit_repo=self._credit_repo_service(),
            credit_service=self._credit_service,
            has_paid_web_subscription=self._has_paid_web_subscription,
        )

    def _v3_billing_service(self) -> Any:
        if self._v3_billing is not None:
            return self._v3_billing
        from platform_api.dependencies import get_v3_billing_service

        return get_v3_billing_service()

    def _v3_grant_service(self) -> Any:
        if self._v3_grant is not None:
            return self._v3_grant
        from platform_api.dependencies import get_v3_grant_service

        return get_v3_grant_service()

    def _v3_store_service(self) -> Any:
        if self._v3_store is not None:
            return self._v3_store
        from platform_api.dependencies import get_v3_store

        return get_v3_store()

    def _credit_repo_service(self) -> Any:
        if self._credit_repo is not None:
            return self._credit_repo
        from platform_api.dependencies import get_credit_repo

        return get_credit_repo()

    def _public_quota(
        self,
        *,
        credits_remaining: int,
        credits_per_song: int,
        is_pro: bool,
        has_subscription: bool,
        daily_free_remaining: int = 0,
        daily_free_limit: int = 0,
        limit: int = 0,
        used: int = 0,
        premium_unlocked: bool = True,
        free_model: str = "V6-MINI",
    ) -> dict[str, Any]:
        per_song = max(1, int(credits_per_song or WEB_MUSIC_CREDITS_PER_SONG))
        remaining_songs = max(0, int(credits_remaining)) // per_song
        return {
            "limit": limit,
            "used": used,
            "remaining": remaining_songs,
            "is_pro": is_pro,
            "requires_upgrade": int(credits_remaining) < per_song,
            "credits_remaining": int(credits_remaining),
            "credits_per_song": per_song,
            "has_subscription": has_subscription,
            "can_download": True,
            "daily_free_remaining": daily_free_remaining,
            "daily_free_limit": daily_free_limit,
            "premium_unlocked": premium_unlocked,
            "free_model": free_model,
        }

    async def _usage_today_v3(self, user_id: UUID) -> dict[str, Any]:
        spendable, music_credits, paid_web = await self._web_music_charge_bridge().spendable_credits(
            user_id
        )
        is_pro = await self._has_pro(user_id)
        has_subscription = paid_web or await self._has_web_subscription(user_id)
        premium_unlocked = await self._web_music_charge_bridge().premium_unlocked(user_id)
        daily_limit = 0
        daily_remaining = 0
        if not is_pro and not paid_web:
            daily_remaining = spendable
        return await self._with_queue_fields(
            user_id,
            self._public_quota(
                credits_remaining=spendable,
                credits_per_song=music_credits or WEB_MUSIC_CREDITS_PER_SONG,
                is_pro=is_pro,
                has_subscription=has_subscription,
                daily_free_remaining=daily_remaining,
                daily_free_limit=daily_limit,
                limit=daily_limit if not paid_web and not is_pro else spendable,
                used=max(0, daily_limit - daily_remaining) if daily_limit else 0,
                premium_unlocked=premium_unlocked,
            ),
        )

    async def _can_download(self, user_id: UUID) -> bool:
        if await self._has_pro(user_id):
            return True
        return await self._has_web_subscription(user_id)

    async def _require_download_access(self, user_id: UUID) -> None:
        # Free users are allowed to download the tracks they generated.
        # Ownership is enforced per-row inside every download path
        # (WHERE user_id = ...), so no subscription/pro gate applies here.
        del user_id
        return

    def _quota_payload(
        self,
        *,
        limit: int,
        used: int,
        is_pro: bool,
    ) -> dict[str, Any]:
        remaining = 0 if is_pro else max(0, limit - used)
        requires_upgrade = (not is_pro) and remaining <= 0
        return {
            "limit": limit,
            "used": used,
            "remaining": remaining,
            "is_pro": is_pro,
            "requires_upgrade": requires_upgrade,
        }

    async def _charge_for_text_operation(
        self,
        user_id: UUID,
        *,
        operation: str,
        consume_source: str,
    ) -> tuple[Any, Any, int]:
        """Resolve routing, charge display credits, return (routing, chain, charged_amount)."""
        import math

        from platform_api.services.credit_units import units_to_credits
        from platform_api.exceptions import InsufficientCreditsError

        if self._ai_routing is None or self._pricing is None:
            raise ValidationError(
                "AI assist is not configured.",
                details={"reason": "missing_routing_or_pricing"},
            )
        if self._credit_service is None and not await self._credits_only_v3_enabled():
            raise ValidationError(
                "AI assist is not configured.",
                details={"reason": "missing_routing_or_pricing"},
            )

        routing = await self._ai_routing.resolve(operation)
        chain = await self._ai_routing.resolve_text_chain(operation)

        if await self._credits_only_v3_enabled():
            reservation_id = str(uuid4())
            charged = await self._web_music_charge_bridge().charge(
                user_id,
                operation,
                ref_id=reservation_id,
            )
            self._open_charges[reservation_id] = charged
            self._open_charges[f"text:{user_id}:{operation}"] = charged
            return routing, chain, charged.amount_credits

        if self._credit_service is None:
            raise ValidationError(
                "AI assist is not configured.",
                details={"reason": "missing_routing_or_pricing"},
            )

        provider = str(routing.provider)
        sub_model = str(routing.sub_model or "").strip() or None
        price_units = int(await self._pricing.get_price(provider, operation, sub_model))
        if price_units <= 0:
            raise ValidationError(
                f"Pricing is not configured for {operation}. Add it in Admin → Credits.",
                details={"operation": operation, "provider": provider},
            )

        display_price = units_to_credits(price_units)
        charge_amount = max(1, int(math.ceil(display_price))) if display_price > 0 else 1
        balance = await self._credit_service.get_total_balance(str(user_id))
        if balance < charge_amount:
            raise QuotaExceededError(
                f"This action needs {charge_amount} credits. You have {balance}.",
                details={
                    "credits_required": charge_amount,
                    "credits_available": balance,
                    "requires_upgrade": True,
                },
            )
        try:
            await self._credit_service.consume_credits(str(user_id), charge_amount, consume_source)
        except InsufficientCreditsError as exc:
            raise QuotaExceededError(
                "Subscribe or top up to use AI assist.",
                details={"requires_upgrade": True},
            ) from exc
        return routing, chain, charge_amount

    async def _settle_text_operation(self, user_id: UUID, operation: str, routing: Any) -> None:
        """Reconcile a v3 web-music text charge with the executed model.

        Pops the open charge so a later failure path cannot refund it after the
        debit has already been settled to the model that produced the text.
        """
        if not await self._credits_only_v3_enabled():
            return
        charge = self._open_charges.pop(f"text:{user_id}:{operation}", None)
        if charge is None:
            return
        try:
            from platform_api.ai.providers.text.gateway import get_executed_text
            from platform_api.services.credit_units import credits_to_units

            executed = get_executed_text()
            if executed is None:
                return
            await self._web_music_charge_bridge().settle_text(
                user_id=user_id,
                operation=operation,
                charged_units=credits_to_units(int(charge.amount_credits)),
                routed_provider=str(getattr(routing, "provider", "") or "") or None,
                routed_model=str(getattr(routing, "sub_model", "") or "") or None,
                executed_provider=executed[0],
                executed_model=executed[1] or None,
            )
        except Exception:
            logger.debug("Web music text settle failed", exc_info=True)

    async def _refund_text_operation(self, user_id: UUID, amount: int, source: str) -> None:
        if await self._credits_only_v3_enabled():
            operation = "lyric" if "lyric" in source else "style" if "style" in source else source
            charge = self._open_charges.pop(f"text:{user_id}:{operation}", None)
            if charge is None and "lyric" in source:
                charge = self._open_charges.pop(f"text:{user_id}:web_music_lyrics", None)
            if charge is None and "style" in source:
                charge = self._open_charges.pop(f"text:{user_id}:web_music_style", None)
            if charge is not None:
                await self._web_music_charge_bridge().refund(user_id, charge)
            return
        if self._credit_service is None or amount <= 0:
            return
        await self._credit_service.refund_credits(str(user_id), amount, source)

    async def _recent_web_titles(self, user_id: UUID, *, limit: int = _WEB_RECENT_TITLE_LIMIT) -> list[str]:
        """Titles this listener already generated, newest first, de-duplicated."""
        try:
            rows = await self._pool.fetch(
                """
                SELECT title
                FROM suno_tasks
                WHERE user_id = $1
                  AND source = $2
                  AND title IS NOT NULL
                  AND BTRIM(title) <> ''
                ORDER BY created_at DESC
                LIMIT $3
                """,
                user_id,
                SUNO_TASK_SOURCE_WEB_MUSIC,
                max(1, int(limit)),
            )
        except Exception:
            # Diversity is an enhancement: never fail a generation over it.
            logger.warning(
                "web-music recent title lookup failed user=%s", user_id, exc_info=True
            )
            return []
        titles: list[str] = []
        seen: set[str] = set()
        for row in rows:
            title = str(_row_value(row, "title") or "").strip()
            key = title.lower()
            if not title or key in seen:
                continue
            seen.add(key)
            titles.append(title)
        return titles

    async def generate_song_plan(
        self,
        user_id: UUID,
        *,
        prompt: str,
        count: int = _WEB_SONG_PLAN_MAX,
    ) -> dict[str, Any]:
        """Plan a batch of distinct songs (title + theme + layout) in one LLM call.

        Simple mode used to send the same prompt for every song of a batch, so
        Suno returned the same title and lyrics each time. One planning call is
        cheaper than N lyric calls and gives every song its own angle.
        """
        safe_prompt = str(prompt or "").strip()
        if not safe_prompt:
            raise ValidationError(
                "Describe the songs you want to create.", details={"field": "prompt"}
            )
        safe_count = max(1, min(int(count or 1), _WEB_SONG_PLAN_MAX))
        recent_titles = await self._recent_web_titles(user_id, limit=40)

        routing, chain, charged = await self._charge_for_text_operation(
            user_id,
            operation="web_music_lyrics",
            consume_source="web_music_lyrics",
        )
        provider = str(routing.provider)
        provider_chain = [
            (str(item.provider), str(item.sub_model or ""))
            for item in chain
            if str(item.sub_model or "").strip()
        ]
        system_prompt = (
            "You plan a batch of DISTINCT songs for AI music generation. "
            f"Return ONLY a JSON array of exactly {safe_count} objects, no markdown. "
            'Each object has exactly these keys: "title" (original 2-5 word song title), '
            '"theme" (one concrete sentence, max 20 words, naming a specific situation, '
            'image or point of view), "structure" (comma-separated section list, e.g. '
            '"Chorus, Verse, Chorus, Bridge, Chorus"). '
            "Rules: every title must be unique and differently worded; every theme must "
            "use a different subject, character, setting and imagery; never reuse or "
            "paraphrase a title from the avoid list; titles use only letters, numbers, "
            "spaces, apostrophes and hyphens; JSON only, no commentary."
        )
        user_parts = [f"Song description / style brief:\n{safe_prompt[:4000]}"]
        if recent_titles:
            user_parts.append(
                "Titles this listener already used (do not reuse):\n"
                + "; ".join(recent_titles[:40])
            )
        user_parts.append(f"Plan exactly {safe_count} distinct songs.")
        try:
            raw = await self._generation.generate_text(
                system_prompt=system_prompt,
                user_prompt="\n\n".join(user_parts),
                provider=provider,
                model=str(routing.sub_model or ""),
                temperature=0.95,
                max_tokens=min(2600, 140 * safe_count + 200),
                prefer_json=True,
                provider_chain=provider_chain or None,
            )
        except Exception as exc:
            await self._refund_text_operation(user_id, charged, "web_music_plan_refund")
            reraise_text_assist_failure(exc)

        await self._settle_text_operation(user_id, "web_music_lyrics", routing)
        self._open_charges.pop(f"text:{user_id}:web_music_lyrics", None)
        return {
            "ideas": _sanitize_song_plan(
                raw,
                prompt=safe_prompt,
                count=safe_count,
                avoid_titles=recent_titles,
            ),
            "credits_charged": int(charged or 0),
        }

    async def generate_draft(self, user_id: UUID, prompt: str) -> tuple[str, str]:
        """Generate lyrics and title via configured text LLM (credit-priced)."""
        safe_prompt = str(prompt or "").strip()
        if not safe_prompt:
            raise ValidationError("Describe the song for lyric generation.", details={"field": "prompt"})

        routing, chain, charged = await self._charge_for_text_operation(
            user_id,
            operation="web_music_lyrics",
            consume_source="web_music_lyrics",
        )
        provider = str(routing.provider)
        provider_chain = [
            (str(item.provider), str(item.sub_model or ""))
            for item in chain
            if str(item.sub_model or "").strip()
        ]
        system_prompt = (
            "Write original song lyrics for AI music generation. "
            "Return exactly in this format:\n"
            "TITLE: <short song title>\n"
            "---\n"
            "<lyrics with verses and chorus, no markdown>"
        )
        try:
            raw = await self._generation.generate_text(
                system_prompt=system_prompt,
                user_prompt=safe_prompt[:5000],
                provider=provider,
                model=str(routing.sub_model or ""),
                temperature=0.9,
                max_tokens=900,
                provider_chain=provider_chain or None,
            )
        except Exception as exc:
            await self._refund_text_operation(user_id, charged, "web_music_lyrics_refund")
            reraise_text_assist_failure(exc)

        await self._settle_text_operation(user_id, "web_music_lyrics", routing)

        text = str(raw or "").strip()
        title = "Untitled"
        lyrics = text
        if "TITLE:" in text.upper():
            head, _, body = text.partition("\n")
            title = head.split(":", 1)[1].strip() or title
            lyrics = body.strip()
        if lyrics.startswith("---"):
            lyrics = lyrics[3:].strip()
        if not lyrics:
            lyrics = text
        if not title or title == "Untitled":
            first_line = next((line.strip() for line in lyrics.splitlines() if line.strip()), "")
            title = first_line[:80] or safe_prompt[:80] or "Untitled"
        self._open_charges.pop(f"text:{user_id}:web_music_lyrics", None)
        return lyrics[:5000], title[:200]

    async def generate_styles(
        self,
        user_id: UUID,
        *,
        style: str = "",
        lyrics: str = "",
        title: str = "",
        description: str = "",
        prompt: str = "",
    ) -> str:
        """Generate a Suno-ready style string via configured text LLM (credit-priced)."""
        user_prompt = build_web_music_style_user_prompt(
            style=style,
            lyrics=lyrics,
            title=title,
            description=description,
            prompt=prompt,
        )

        routing, chain, charged = await self._charge_for_text_operation(
            user_id,
            operation="web_music_style",
            consume_source="web_music_style",
        )
        provider = str(routing.provider)
        provider_chain = [
            (str(item.provider), str(item.sub_model or ""))
            for item in chain
            if str(item.sub_model or "").strip()
        ]
        try:
            raw = await self._generation.generate_text(
                system_prompt=_WEB_MUSIC_STYLE_SYSTEM_PROMPT,
                user_prompt=user_prompt[:2000],
                provider=provider,
                model=str(routing.sub_model or ""),
                temperature=0.75,
                max_tokens=320,
                provider_chain=provider_chain or None,
            )
        except Exception as exc:
            await self._refund_text_operation(user_id, charged, "web_music_style_refund")
            reraise_text_assist_failure(exc)

        await self._settle_text_operation(user_id, "web_music_style", routing)

        cleaned = str(raw or "").strip().strip('"').strip("'")
        if cleaned.lower().startswith("style:"):
            cleaned = cleaned.split(":", 1)[1].strip()
        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        if len(lines) > 1:
            cleaned = ", ".join(lines)
        self._open_charges.pop(f"text:{user_id}:web_music_style", None)
        return truncate_suno_style(cleaned)
    
    async def _reserve_via_credits(self, user_id: UUID, *, reservation_id: str) -> dict[str, Any]:
        """Reserve a song slot by consuming credits (subscription or daily free pool)."""
        from platform_api.exceptions import InsufficientCreditsError

        if self._credit_service is None:
            logger.error("Credit service not available for user %s", user_id)
            raise QuotaExceededError(
                "Credit system unavailable. Please try again later.",
                details={"requires_upgrade": True},
            )

        user_key = str(user_id)
        balance = await self._credit_service.get_detailed_balance(user_key)

        if balance.total_available < WEB_MUSIC_CREDITS_PER_SONG:
            songs_remaining = balance.total_available // WEB_MUSIC_CREDITS_PER_SONG
            raise QuotaExceededError(
                f"Insufficient credits. You need {WEB_MUSIC_CREDITS_PER_SONG} credits per song. "
                f"You have {balance.total_available} credits ({songs_remaining} songs remaining).",
                details={
                    "credits_required": WEB_MUSIC_CREDITS_PER_SONG,
                    "credits_available": balance.total_available,
                    "songs_remaining": songs_remaining,
                    "requires_upgrade": True,
                },
            )

        try:
            await self._credit_service.consume_credits(
                user_id=user_key,
                amount=WEB_MUSIC_CREDITS_PER_SONG,
                source="web_music_generation",
                reference_id=reservation_id,
            )
        except InsufficientCreditsError as exc:
            raise QuotaExceededError(
                str(exc),
                details={"requires_upgrade": True},
            ) from exc

        updated = await self._credit_service.get_detailed_balance(user_key)
        songs_remaining = updated.total_available // WEB_MUSIC_CREDITS_PER_SONG

        logger.info(
            "User %s consumed %s credits for music generation. Remaining: %s credits (%s songs)",
            user_id,
            WEB_MUSIC_CREDITS_PER_SONG,
            updated.total_available,
            songs_remaining,
        )

        return {
            "limit": updated.daily_free_limit if not updated.has_subscription else updated.monthly_granted,
            "used": updated.daily_free_used if not updated.has_subscription else updated.monthly_used,
            "remaining": songs_remaining,
            "is_pro": updated.has_subscription or await self._has_pro(user_id),
            "requires_upgrade": False,
            "credits_remaining": updated.total_available,
            "credits_per_song": WEB_MUSIC_CREDITS_PER_SONG,
            "has_subscription": updated.has_subscription,
            "daily_free_remaining": updated.daily_free_remaining,
            "daily_free_limit": updated.daily_free_limit,
            "premium_unlocked": self._legacy_pack_unlocked(updated),
        }

    async def _reserve_daily_slot(
        self,
        user_id: UUID,
        *,
        reservation_id: str,
        model: str | None = None,
        allow_free_preview: bool = False,
    ) -> dict[str, Any]:
        if await self._credits_only_v3_enabled():
            charged = await self._web_music_charge_bridge().charge(
                user_id,
                "music",
                ref_id=reservation_id,
                model=model,
                allow_free_preview=allow_free_preview,
            )
            self._open_charges[reservation_id] = charged
            spendable, music_credits, paid_web = await self._web_music_charge_bridge().spendable_credits(
                user_id
            )
            is_pro = await self._has_pro(user_id)
            return self._public_quota(
                credits_remaining=spendable,
                credits_per_song=charged.amount_credits or music_credits or WEB_MUSIC_CREDITS_PER_SONG,
                is_pro=is_pro,
                has_subscription=paid_web or await self._has_web_subscription(user_id),
                premium_unlocked=await self._web_music_charge_bridge().premium_unlocked(user_id),
            )

        if await self._has_pro(user_id):
            logger.info("Desktop Pro user %s creating on web music without credit charge", user_id)
            return self._quota_payload(limit=999, used=0, is_pro=True)

        return await self._reserve_via_credits(user_id, reservation_id=reservation_id)

    async def _release_daily_slot(
        self,
        user_id: UUID,
        *,
        reference_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        # A failed preview must free its monthly slot, not only its credits.
        await self._release_preview_for_task(user_id, task_id=task_id)
        if await self._credits_only_v3_enabled():
            charge = self._open_charges.pop(reference_id, None) if reference_id else None
            if charge is not None:
                await self._web_music_charge_bridge().refund(user_id, charge)
                return
            # The charge lives in the API process's ``_open_charges``; a worker
            # process (or a restarted API) never has it. Reverse the recorded
            # debit instead, idempotently, so a failed song is really refunded.
            await self._refund_v3_music_by_reference(
                user_id,
                reference_id=reference_id,
                task_id=task_id,
            )
            return
        if await self._has_pro(user_id) or self._credit_service is None:
            return
        await self._credit_service.refund_credits(
            str(user_id),
            WEB_MUSIC_CREDITS_PER_SONG,
            "web_music_generation",
            reference_id=reference_id,
        )

    async def _refund_v3_music_by_reference(
        self,
        user_id: UUID,
        *,
        reference_id: str | None,
        task_id: str | None,
    ) -> None:
        """Reverse a v3 ``music`` debit when the in-memory charge is gone.

        The charge is written to ``credit_transactions`` (reason ``v3_music``)
        keyed by the reservation id, which ``_link_generation_debit_reference``
        rewrites to the task id once the job is queued. Either id can be present
        by the time a failed submit is refunded, so match on both. The refund is
        keyed on the debit row id, making worker re-attempts no-ops.
        """
        refs = [ref for ref in (reference_id, task_id) if ref]
        if not refs:
            return
        row = await self._pool.fetchrow(
            """
            SELECT id, amount
            FROM credit_transactions
            WHERE user_id = $1
              AND direction = 'debit'
              AND reason = 'v3_music'
              AND ref_id = ANY($2::text[])
            ORDER BY created_at DESC
            LIMIT 1
            """,
            user_id,
            refs,
        )
        if row is None:
            logger.warning(
                "No v3_music debit to refund user=%s refs=%s", user_id, refs
            )
            return
        amount_units = int(row["amount"] or 0)
        if amount_units <= 0:
            return
        from platform_api.services.credit_units import units_to_credits

        await self._v3_refund_billing().refund(
            user_id=user_id,
            op="music",
            amount_credits=units_to_credits(amount_units),
            ref_id=str(row["id"]),
        )

    def _v3_refund_billing(self) -> Any:
        """A refund-only v3 billing service.

        The worker process may not have Redis/usage-enforcement wired (it
        tolerates ``get_redis`` failing), so the durable refund builds the
        credits-only service without the enforcement collaborator rather than
        going through ``get_v3_billing_service``.
        """
        from platform_api.dependencies import (
            get_credit_pricing_service,
            get_credit_repo,
            get_v3_store,
        )
        from platform_api.services.v3.credits_only_billing_service import (
            CreditsOnlyBillingService,
        )

        return CreditsOnlyBillingService(
            store=get_v3_store(),
            credit_repo=get_credit_repo(),
            pricing_service=get_credit_pricing_service(),
            enforcement=None,
        )

    async def _link_generation_debit_reference(
        self,
        user_id: UUID,
        reservation_id: str,
        task_id: str,
    ) -> None:
        await self._pool.execute(
            """
            UPDATE credit_transactions
            SET ref_id = $3
            WHERE user_id = $1
              AND ref_id = $2
              AND direction = 'debit'
              AND reason IN (
                    'consumed_web_music_generation',
                    'consumed_web_music_music',
                    'v3_music'
              )
            """,
            user_id,
            reservation_id,
            task_id,
        )

    async def generate(
        self,
        user_id: UUID,
        *,
        mode: str,
        lyrics: str,
        style: str,
        title: str,
        instrumental: bool,
        model: str,
        prompt: str,
        theme: str = "",
        structure: str = "",
        negative_tags: str | None = None,
        vocal_gender: str | None = None,
        style_weight: float | None = None,
        weirdness_constraint: float | None = None,
        audio_weight: float | None = None,
        image_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
        persona_id: str | None = None,
        workspace_id: UUID | None = None,
        sample_task_id: UUID | None = None,
        sample_variant: str = "ok",
    ) -> dict[str, Any]:
        logger.info(
            "service.generate enter user=%s mode=%r instr=%s model=%r title_len=%s lyrics_len=%s style_len=%s prompt_len=%s workspace=%s",
            user_id, mode, instrumental, model, len(title or ""), len(lyrics or ""), len(style or ""), len(prompt or ""), workspace_id,
        )
        normalized_model = str(model or DEFAULT_SUNO_MUSIC_MODEL).strip().upper()
        if normalized_model not in _VALID_MODELS:
            raise ValidationError(
                "model must be one of V6, V6_MINI, V6_WILD.",
                details={"field": "model"},
            )
        mode_key = str(mode or "advanced").strip().lower()
        if mode_key not in ("simple", "advanced"):
            raise ValidationError("mode must be simple or advanced.", details={"field": "mode"})

        safe_lyrics = str(lyrics or "").strip()
        safe_prompt = str(prompt or "").strip()
        safe_theme = str(theme or "").strip()
        safe_structure = _compact_ws(structure, 60)
        safe_negative = str(negative_tags or "").strip()
        raw_title = str(title or "").strip()
        safe_style = str(style or "").strip()
        safe_image_urls = [
            str(url).strip()
            for url in (image_urls or [])
            if str(url).strip().lower().startswith(("http://", "https://"))
        ][:4]
        safe_video_urls = [
            str(url).strip()
            for url in (video_urls or [])
            if str(url).strip().lower().startswith(("http://", "https://"))
        ][:1]
        safe_persona_id = str(persona_id or "").strip()[:128] or None
        if safe_persona_id:
            persona_row = await self._pool.fetchrow(
                """
                SELECT 1 FROM studio_personas
                WHERE user_id = $1
                  AND provider_persona_id = $2
                  AND lower(status) IN ('complete', 'completed', 'success')
                """,
                user_id,
                safe_persona_id,
            )
            if persona_row is None:
                raise ValidationError(
                    "The selected voice is not available.",
                    details={"field": "persona_id"},
                )

        reference_audio_urls: list[str] = []
        if sample_task_id is not None:
            # "Sample this song": the source clip's durable audio becomes the
            # generation's reference. Ownership and readiness are checked here,
            # so the browser never passes a raw provider URL.
            reference_row = await self._pool.fetchrow(
                """
                SELECT status, audio_url_ok, audio_url_alt
                FROM suno_tasks
                WHERE id = $1 AND user_id = $2
                """,
                sample_task_id,
                user_id,
            )
            if reference_row is None:
                raise ValidationError(
                    "The reference song was not found.",
                    details={"field": "sample_task_id"},
                )
            if str(reference_row["status"] or "").lower() != "success":
                raise ValidationError(
                    "The reference song is not ready yet.",
                    details={"field": "sample_task_id"},
                )
            raw_reference_url = (
                reference_row["audio_url_alt"]
                if str(sample_variant).lower() == "alt"
                else reference_row["audio_url_ok"]
            )
            reference_url = str(raw_reference_url or "").strip()
            if not reference_url:
                raise ValidationError(
                    "The reference song has no playable audio yet.",
                    details={"field": "sample_task_id"},
                )
            reference_audio_urls = [reference_url]

        if mode_key == "simple":
            if not safe_prompt:
                raise ValidationError(
                    "Describe the song you want to create.",
                    details={"field": "prompt"},
                )
            if not safe_style:
                safe_style = truncate_suno_style(safe_prompt) or "Contemporary pop"
        else:
            if not instrumental and not safe_lyrics:
                raise ValidationError("Lyrics are required.", details={"field": "lyrics"})
            if not safe_style:
                safe_style = "Contemporary pop"

        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.web_music_suno_guard import (
            is_valid_web_music_title,
            prepare_web_music_title,
            raise_if_suno_blocklisted,
        )

        logger.info("service.generate step blocklist_load user=%s", user_id)
        runtime_config = await get_suno_blocklist_service().get_runtime_config()
        safe_title = prepare_web_music_title(title=raw_title, lyrics=safe_lyrics)
        logger.info("service.generate step title_ready user=%s safe_title=%r", user_id, safe_title[:120])
        if mode_key != "simple":
            if not is_valid_web_music_title(safe_title):
                raise ValidationError(
                    "Enter a song title (at least 2 letters, no URLs or empty brackets).",
                    details={"field": "title", "title": raw_title[:160]},
                )
            logger.info("service.generate step blocklist_check user=%s", user_id)
            raise_if_suno_blocklisted(
                runtime_config,
                title=safe_title,
                lyrics=safe_lyrics if not instrumental else "",
                style=safe_style,
                negative_tags=safe_negative,
            )

        queue_limit = await self._queue_cap_for_user(user_id)
        queue_used = await self._active_generate_queue_count(user_id)
        if queue_used >= queue_limit:
            raise RateLimitedError(
                f"You already have {queue_used} songs waiting. Wait until one starts at Suno.",
                retry_after=5,
                details={"queue_used": queue_used, "queue_limit": queue_limit},
            )

        reservation_id = str(uuid4())
        logger.info("service.generate step reserve user=%s reservation=%s", user_id, reservation_id)
        # Free-tier premium previews: reserve the per-model monthly slot before
        # charging, so two concurrent requests cannot both claim the last one.
        is_preview = False
        preview_period: date | None = None
        preview_seconds: int | None = None
        if is_preview_model(normalized_model):
            eligible = await self._is_preview_eligible(user_id)
            if eligible:
                preview_period = billing_month_start()
                reserved = await self._reserve_preview(
                    user_id, preview_period, normalized_model
                )
                if not reserved:
                    label = model_label(normalized_model)
                    raise QuotaExceededError(
                        f"Your free {label} preview is used for this month. "
                        f"Your remaining free credits only cover V6 Mini. "
                        f"Buy a credit pack to generate full-length {label} tracks.",
                        details={
                            "code": "preview_exhausted",
                            "model": normalized_model,
                            "requires_upgrade": True,
                        },
                    )
                is_preview = True
                preview_seconds = PREVIEW_SECONDS

        async def release_reservation(task_id: str | None = None) -> None:
            """Refund the reservation without ever raising.

            The debit is written before the task row exists, so any failure
            between the charge and the enqueue must reverse it. ``except
            Exception`` is not enough here: a client that double-clicks moves
            on and Starlette cancels the request, and ``asyncio.CancelledError``
            derives from ``BaseException``. ``asyncio.shield`` lets the refund
            finish after the outer task is cancelled, so a cancelled request
            cannot keep the credits.
            """
            try:
                await asyncio.shield(
                    self._release_daily_slot(
                        user_id,
                        reference_id=reservation_id,
                        task_id=task_id,
                    )
                )
            except BaseException:
                logger.exception(
                    "release_reservation failed user=%s reservation=%s task=%s",
                    user_id,
                    reservation_id,
                    task_id,
                )
            # Before the task row exists there is nothing for
            # _release_preview_for_task to find, so release it directly.
            if is_preview and preview_period is not None and not task_id:
                try:
                    await asyncio.shield(
                        self._release_preview(user_id, preview_period, normalized_model)
                    )
                except BaseException:
                    logger.exception(
                        "release_preview failed user=%s reservation=%s",
                        user_id,
                        reservation_id,
                    )

        # Charge only after title/blocklist checks so 422s do not burn credits.
        try:
            quota = await self._reserve_daily_slot(
                user_id,
                reservation_id=reservation_id,
                model=normalized_model,
                allow_free_preview=is_preview,
            )
        except BaseException:
            # A cancellation can land after the debit but before the charge is
            # tracked in _open_charges, so attempt the refund on every failure.
            await release_reservation()
            raise
        logger.info("service.generate step reserved_ok user=%s reservation=%s", user_id, reservation_id)

        # Simple mode has no lyrics yet: Suno writes them, and that task polls
        # for up to two minutes. Doing it here put the edge proxy's 100s
        # response limit (Cloudflare 524) in the middle of every batch — the
        # first song landed and the rest died — so the row is queued now and
        # the worker writes the lyrics in fulfill_queued_generate().
        lyrics_brief: dict[str, str] | None = None
        if mode_key == "simple":
            lyrics_brief = {
                "prompt": safe_prompt,
                "theme": safe_theme,
                "structure": safe_structure,
                "title": raw_title,
            }
            safe_lyrics = ""
            safe_title = prepare_web_music_title(title=raw_title, lyrics="")
            if not is_valid_web_music_title(safe_title):
                # Only the listener's own title survives queueing. The prompt is
                # a production description: using it as the placeholder put a
                # 60-character slab of style text in every card of a batch until
                # the worker wrote the real title (and left it there on failure).
                # The list shows "Writing lyrics…" until the title exists.
                safe_title = _WEB_SIMPLE_TITLE_FALLBACK

        if not instrumental and safe_lyrics.strip().lower() == "[instrumental]":
            instrumental = True

        stored_style_weight = _normalize_slider(style_weight)
        stored_weirdness = _normalize_slider(weirdness_constraint)
        stored_audio_weight = _normalize_slider(audio_weight)
        stored_vocal_gender = (
            vocal_gender.lower()
            if not instrumental and vocal_gender and vocal_gender.lower() in ("m", "f", "both")
            else None
        )
        task_id: UUID | None = None
        try:
            logger.info("service.generate step submit_suno user=%s reservation=%s", user_id, reservation_id)
            task_id = await self._enqueue_web_generate(
                user_id,
                reservation_id=reservation_id,
                model=normalized_model,
                title=safe_title,
                lyrics=(
                    ""
                    if lyrics_brief is not None
                    else safe_lyrics if not instrumental else (safe_lyrics or "Instrumental")
                ),
                lyrics_brief=lyrics_brief,
                style=safe_style,
                instrumental=instrumental,
                negative_tags=safe_negative or None,
                vocal_gender=stored_vocal_gender,
                style_weight=stored_style_weight,
                weirdness_constraint=stored_weirdness,
                audio_weight=stored_audio_weight,
                image_urls=safe_image_urls,
                video_urls=safe_video_urls,
                persona_id=safe_persona_id,
                workspace_id=workspace_id,
                is_preview=is_preview,
                preview_seconds=preview_seconds,
                reference_audio_urls=reference_audio_urls,
            )
            logger.info("service.generate step submitted_ok user=%s reservation=%s task=%s", user_id, reservation_id, task_id)
        except BaseException:
            await release_reservation(task_id=str(task_id) if task_id else None)
            raise

        await self._link_generation_debit_reference(user_id, reservation_id, str(task_id))
        self._open_charges.pop(reservation_id, None)

        resolved_workspace_id = await self._resolve_workspace_id(user_id, workspace_id)
        return {
            "task_id": str(task_id),
            "status": "QUEUED",
            "title": safe_title,
            "style": safe_style,
            "model": normalized_model,
            "is_preview": is_preview,
            "preview_seconds": preview_seconds,
            "quota": await self._with_queue_fields(user_id, quota),
            "workspace_id": str(resolved_workspace_id),
        }

    async def retry_failed_generation(
        self,
        user_id: UUID,
        task_id: UUID,
    ) -> dict[str, Any]:
        """Re-run one failed Simple-mode song, keeping its saved description.

        The desktop Create page has always offered "Retry this song". The web
        dropped the request instead: the failed row only kept the refund. The
        brief is stored on the row now, so the retry can rebuild the song.

        This is a **new** generation: the failed one was refunded, so the retry
        is charged like any create. Refunded means the listener chose it, not
        that the app silently spends their credits.
        """
        from platform_api.dependencies import get_job_queue_repo
        from platform_api.services.job_types import (
            JOB_WEB_MUSIC_GENERATE,
            PRI_WEB_MUSIC_FREE,
            PRI_WEB_MUSIC_PAID,
        )

        row = await self._pool.fetchrow(
            """
            SELECT id, status, model, title, style, instrumental, is_preview,
                   workspace_id, kind, lyrics_brief,
                   COALESCE(cardinality(trashed_variants), 0) AS trashed
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Song not found.")
        if str(row["status"] or "").strip().lower() != TaskStatus.FAILED.value:
            raise ValidationError(
                "Only a failed song can be retried.",
                details={"field": "status"},
            )
        if int(row["trashed"] or 0) > 0:
            raise ValidationError(
                "Restore this song before retrying it.",
                details={"field": "status"},
            )
        brief = row["lyrics_brief"]
        if isinstance(brief, str):
            try:
                brief = json.loads(brief or "{}")
            except ValueError:
                brief = {}
        if not isinstance(brief, dict) or not str(brief.get("prompt") or "").strip():
            # Advanced-mode songs and sounds carry no brief: the listener still
            # has the form, so re-create from there instead of guessing.
            raise ValidationError(
                "This song has no saved description to retry. Create it again from the form.",
                details={"field": "prompt"},
            )

        queue_limit = await self._queue_cap_for_user(user_id)
        queue_used = await self._active_generate_queue_count(user_id)
        if queue_used >= queue_limit:
            raise RateLimitedError(
                f"You already have {queue_used} songs waiting. Wait until one starts.",
                retry_after=5,
                details={"queue_used": queue_used, "queue_limit": queue_limit},
            )

        normalized_model = str(row["model"] or DEFAULT_SUNO_MUSIC_MODEL).strip().upper()
        is_preview = bool(row["is_preview"])
        reservation_id = str(uuid4())
        try:
            quota = await self._reserve_daily_slot(
                user_id,
                reservation_id=reservation_id,
                model=normalized_model,
                allow_free_preview=is_preview,
            )
        except BaseException:
            await self._release_daily_slot(user_id, reference_id=reservation_id)
            raise

        try:
            claimed = await self._pool.fetchval(
                """
                UPDATE suno_tasks
                SET status = $3, error_message = NULL, external_task_id = NULL,
                    lyrics = '', audio_url_ok = NULL, audio_url_alt = NULL,
                    audio_id_ok = NULL, audio_id_alt = NULL, updated_at = NOW()
                WHERE id = $1 AND user_id = $2 AND lower(status) = $4
                RETURNING id
                """,
                task_id,
                user_id,
                TaskStatus.PENDING.value,
                TaskStatus.FAILED.value,
            )
            if claimed is None:
                # Another tab already reset it between the read and this write.
                raise ValidationError(
                    "This song is already being retried.", details={"field": "status"}
                )
            paid = await self._is_paid_queue_user(user_id)
            await get_job_queue_repo().enqueue(
                user_id=user_id,
                job_type=JOB_WEB_MUSIC_GENERATE,
                payload={
                    "user_id": str(user_id),
                    "task_id": str(task_id),
                    "reservation_id": reservation_id,
                    "lyrics_brief": brief,
                },
                priority=PRI_WEB_MUSIC_PAID if paid else PRI_WEB_MUSIC_FREE,
                max_attempts=3,
            )
        except BaseException:
            # The charge must not survive a retry that never started, and a row
            # left pending without a job would look queued forever.
            await self._release_daily_slot(
                user_id, reference_id=reservation_id, task_id=str(task_id)
            )
            await self._pool.execute(
                """
                UPDATE suno_tasks SET status = $3, updated_at = NOW()
                WHERE id = $1 AND user_id = $2 AND lower(status) = $4
                """,
                task_id,
                user_id,
                TaskStatus.FAILED.value,
                TaskStatus.PENDING.value,
            )
            raise

        await self._link_generation_debit_reference(user_id, reservation_id, str(task_id))
        self._open_charges.pop(reservation_id, None)
        return {
            "task_id": str(task_id),
            "status": "QUEUED",
            "title": str(row["title"] or ""),
            "style": str(row["style"] or ""),
            "model": normalized_model,
            "is_preview": is_preview,
            "quota": await self._with_queue_fields(user_id, quota),
            "workspace_id": str(row["workspace_id"]) if row["workspace_id"] else None,
        }

    async def generate_sounds(
        self,
        user_id: UUID,
        *,
        prompt: str,
        model: str | None = None,
        workspace_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Queue one sound-effect generation.

        Sounds share the music queue, charge and poll loop; only the submit call
        differs (`POST /v1/sounds`). The prompt is stored as the row's `style` so
        the library row and the retry path have everything they need.
        """
        safe_prompt = str(prompt or "").strip()
        if len(safe_prompt) < 3:
            raise ValidationError(
                "Describe the sound you want to create.",
                details={"field": "prompt"},
            )
        safe_prompt = safe_prompt[:500]
        safe_model = str(model or "").strip()[:32]
        queue_limit = await self._queue_cap_for_user(user_id)
        queue_used = await self._active_generate_queue_count(user_id)
        if queue_used >= queue_limit:
            raise RateLimitedError(
                f"You already have {queue_used} sounds waiting. Wait until one starts.",
                retry_after=5,
                details={"queue_used": queue_used, "queue_limit": queue_limit},
            )

        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.web_music_suno_guard import raise_if_suno_blocklisted

        runtime_config = await get_suno_blocklist_service().get_runtime_config()
        title = safe_prompt[:60].strip() or "Sound"
        raise_if_suno_blocklisted(
            runtime_config,
            title=title,
            lyrics="",
            style=safe_prompt,
        )

        reservation_id = str(uuid4())
        try:
            quota = await self._reserve_daily_slot(user_id, reservation_id=reservation_id)
        except BaseException:
            await self._release_daily_slot(user_id, reference_id=reservation_id)
            raise

        task_id: UUID | None = None
        try:
            task_id = await self._enqueue_web_generate(
                user_id,
                reservation_id=reservation_id,
                model=safe_model or DEFAULT_SUNO_MUSIC_MODEL,
                title=title,
                lyrics="",
                style=safe_prompt,
                instrumental=True,
                negative_tags=None,
                vocal_gender=None,
                style_weight=0,
                weirdness_constraint=0,
                audio_weight=0,
                workspace_id=workspace_id,
                kind="sounds",
            )
        except BaseException:
            await self._release_daily_slot(
                user_id,
                reference_id=reservation_id,
                task_id=str(task_id) if task_id else None,
            )
            raise

        await self._link_generation_debit_reference(user_id, reservation_id, str(task_id))
        self._open_charges.pop(reservation_id, None)
        resolved_workspace_id = await self._resolve_workspace_id(user_id, workspace_id)
        return {
            "task_id": str(task_id),
            "status": "QUEUED",
            "title": title,
            "style": safe_prompt,
            "model": safe_model or DEFAULT_SUNO_MUSIC_MODEL,
            "is_preview": False,
            "preview_seconds": None,
            "quota": await self._with_queue_fields(user_id, quota),
            "workspace_id": str(resolved_workspace_id),
        }

    async def _enqueue_web_generate(
        self,
        user_id: UUID,
        *,
        reservation_id: str,
        model: str,
        title: str,
        lyrics: str,
        style: str,
        instrumental: bool,
        negative_tags: str | None,
        vocal_gender: str | None,
        style_weight: float,
        weirdness_constraint: float,
        audio_weight: float,
        image_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
        persona_id: str | None = None,
        workspace_id: UUID | None,
        is_preview: bool = False,
        preview_seconds: int | None = None,
        lyrics_brief: dict[str, str] | None = None,
        kind: str = "music",
        reference_audio_urls: list[str] | None = None,
    ) -> UUID:
        from platform_api.dependencies import get_job_queue_repo
        from platform_api.services.generation_service import compute_suno_request_hash
        from platform_api.services.job_types import (
            JOB_WEB_MUSIC_GENERATE,
            PRI_WEB_MUSIC_FREE,
            PRI_WEB_MUSIC_PAID,
        )

        task_id = uuid4()
        if lyrics_brief is not None:
            # Simple mode has no lyrics yet, so a content hash would be
            # identical for every song of a batch and violate
            # UNIQUE(user_id, request_hash). Keep it per-task and replace it
            # in fulfill_queued_generate() once the lyrics exist.
            request_hash = hashlib.sha256(
                f"pending-lyrics:{task_id}:{model}".encode()
            ).hexdigest()
        else:
            request_hash = compute_suno_request_hash(
                model=model,
                title=title,
                lyrics=lyrics,
                style=style,
                instrumental=instrumental,
            )
        safe_kind = "sounds" if str(kind) == "sounds" else "music"
        resolved_workspace_id = await self._resolve_workspace_id(user_id, workspace_id)
        await self._pool.execute(
            """
            INSERT INTO suno_tasks (
                id, user_id, request_hash, model, title, lyrics, style,
                instrumental, external_task_id, status, source, workspace_id,
                negative_tags, vocal_gender, style_weight, weirdness_constraint,
                audio_weight, reference_image_urls, reference_video_urls, reference_audio_urls,
                persona_id, is_preview, preview_seconds, kind, created_at, updated_at,
                lyrics_brief
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7,
                $8, NULL, $9, $10, $11,
                $12, $13, $14, $15,
                $16, $17::jsonb, $18::jsonb, $19::jsonb,
                $20, $21, $22, $23, NOW(), NOW(), $24::jsonb
            )
            """,
            task_id,
            user_id,
            request_hash,
            model,
            title,
            lyrics,
            style,
            instrumental,
            TaskStatus.PENDING.value,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            resolved_workspace_id,
            str(negative_tags).strip() if negative_tags else None,
            vocal_gender,
            style_weight,
            weirdness_constraint,
            audio_weight,
            json.dumps(list(image_urls or [])),
            json.dumps(list(video_urls or [])),
            json.dumps(list(reference_audio_urls or [])),
            persona_id,
            is_preview,
            preview_seconds,
            safe_kind,
            json.dumps(lyrics_brief) if lyrics_brief else None,
        )
        paid = await self._is_paid_queue_user(user_id)
        await get_job_queue_repo().enqueue(
            user_id=user_id,
            job_type=JOB_WEB_MUSIC_GENERATE,
            payload={
                "user_id": str(user_id),
                "task_id": str(task_id),
                "reservation_id": reservation_id,
                "lyrics_brief": lyrics_brief,
            },
            priority=PRI_WEB_MUSIC_PAID if paid else PRI_WEB_MUSIC_FREE,
            max_attempts=3,
        )
        return task_id

    async def fulfill_queued_generate(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        reservation_id: str,
    ) -> None:
        """Send one queued web song to Suno. Refunds if it never gets there."""
        row = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, external_task_id,
                   negative_tags, vocal_gender, style_weight, weirdness_constraint,
                   audio_weight, reference_image_urls, reference_video_urls,
                   reference_audio_urls, persona_id, lyrics_brief,
                   COALESCE(kind, 'music') AS kind,
                   status
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Queued song was not found.")
        if str(row["external_task_id"] or "").strip():
            return
        if str(_row_value(row, "status", "") or "").strip().lower() == TaskStatus.FAILED.value:
            # It was already refunded; a retried job must not deliver it free.
            return

        raw_images = row["reference_image_urls"]
        if isinstance(raw_images, str):
            try:
                reference_images = json.loads(raw_images) or []
            except Exception:
                reference_images = []
        else:
            reference_images = list(raw_images or [])

        raw_videos = row["reference_video_urls"]
        if isinstance(raw_videos, str):
            try:
                reference_videos = json.loads(raw_videos) or []
            except Exception:
                reference_videos = []
        else:
            reference_videos = list(raw_videos or [])

        try:
            raw_audio = row["reference_audio_urls"]
        except (KeyError, IndexError):
            # A database that has not run migration 201 yet.
            raw_audio = []
        if isinstance(raw_audio, str):
            try:
                reference_audio = json.loads(raw_audio) or []
            except Exception:
                reference_audio = []
        else:
            reference_audio = list(raw_audio or [])

        raw_brief = _row_value(row, "lyrics_brief")
        if isinstance(raw_brief, str):
            try:
                raw_brief = json.loads(raw_brief or "{}")
            except ValueError:
                raw_brief = {}
        # Simple mode: one description, and Suno writes both the title and the
        # lyrics. No second provider call, nothing of ours in the lyrics.
        description = (
            build_web_simple_description(raw_brief)
            if isinstance(raw_brief, dict) and not str(row["lyrics"] or "").strip()
            else ""
        )

        request = SunoRequest(
            model=str(row["model"] or DEFAULT_SUNO_MUSIC_MODEL),
            title=str(row["title"] or ""),
            lyrics=str(row["lyrics"] or "Instrumental"),
            style=str(row["style"] or "Contemporary pop"),
            instrumental=bool(row["instrumental"]),
            negative_tags=str(row["negative_tags"] or "").strip() or None,
            vocal_gender=str(row["vocal_gender"] or "").strip() or None,
            style_weight=row["style_weight"],
            weirdness_constraint=row["weirdness_constraint"],
            audio_weight=row["audio_weight"],
            image_urls=reference_images,
            video_urls=reference_videos,
            audio_urls=reference_audio,
            persona_id=str(row["persona_id"] or "").strip() or None,
            description=description,
        )
        try:
            kind = str(row["kind"] or "music")
        except (KeyError, IndexError):
            # A database that has not run migration 200 yet: every row is a song.
            kind = "music"
        try:
            if kind == "sounds":
                external_task_id = await self._generation.submit_suno_sounds(
                    prompt=str(row["style"] or "").strip(),
                    model=str(row["model"] or "").strip() or None,
                )
            else:
                external_task_id = await self._generation.submit_suno_external_id(request)
        except Exception:
            await self._fail_queued_generate(
                user_id,
                task_id,
                reservation_id=reservation_id,
                message=(
                    "Could not start this sound. Credits were refunded."
                    if kind == "sounds"
                    else "Could not start this song. Credits were refunded."
                ),
            )
            raise

        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET external_task_id = $3, status = $4, error_message = NULL, updated_at = NOW()
            WHERE id = $1 AND user_id = $2
            """,
            task_id,
            user_id,
            external_task_id,
            TaskStatus.PENDING.value,
        )
        await self._link_generation_debit_reference(user_id, reservation_id, str(task_id))
        self._open_charges.pop(reservation_id, None)

    async def write_queued_lyrics(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        brief: dict[str, Any],
        reservation_id: str,
        final_attempt: bool = True,
    ) -> None:
        """Write a Simple-mode song's title and lyrics before it is submitted.

        Runs before the worker takes the Suno submit lock, so the songs of a
        batch write their lyrics in parallel and only the provider submit stays
        serialized. Idempotent: a retried job finds the lyrics already stored.

        ``final_attempt`` is False while the job queue still has attempts left:
        a *retryable* provider failure then propagates without a refund, so a
        slow lyrics task costs the listener a wait instead of their song. A
        content rejection fails immediately either way — retrying it cannot
        help.
        """
        row = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, external_task_id,
                   negative_tags, status
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Queued song was not found.")
        if str(row["external_task_id"] or "").strip():
            return
        if str(_row_value(row, "status", "") or "").strip().lower() == TaskStatus.FAILED.value:
            # Already refunded by an earlier attempt; do not resurrect it.
            return
        if str(row["lyrics"] or "").strip():
            return

        instrumental = bool(row["instrumental"])
        try:
            title, lyrics, claimed_items = await self._write_simple_song(
                user_id,
                task_id=task_id,
                brief=brief,
                # The row still carries a provisional title; the listener's own
                # title (if any) travels in the brief.
                requested_title=str(brief.get("title") or ""),
                instrumental=instrumental,
                style=str(row["style"] or "Contemporary pop"),
                negative_tags=str(row["negative_tags"] or "").strip() or None,
            )
        except BaseException as exc:
            if not final_attempt and getattr(exc, "is_retryable", False):
                # Transient (timeout, 5xx, rate limit): leave the row pending and
                # let the job queue try again. Refunding here is what turned a
                # slow lyrics task into "your song could not be written".
                logger.warning(
                    "web-music lyrics will retry user=%s task=%s reason=%s",
                    user_id,
                    task_id,
                    exc,
                )
                raise
            await self._fail_queued_generate(
                user_id,
                task_id,
                reservation_id=reservation_id,
                message=lyrics_failure_user_message(exc),
            )
            raise
        await self._persist_written_song(
            user_id,
            task_id,
            model=str(row["model"] or DEFAULT_SUNO_MUSIC_MODEL),
            title=title,
            lyrics=lyrics,
            style=str(row["style"] or "Contemporary pop"),
            instrumental=instrumental,
        )
        for item in claimed_items:
            try:
                await finalize_pool_item(item=item)
            except Exception:
                logger.warning(
                    "web-music content-pool finalize failed user=%s kind=%s item=%s",
                    user_id,
                    item.kind,
                    item.item_id,
                    exc_info=True,
                )

    async def _fail_queued_generate(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        reservation_id: str,
        message: str,
    ) -> None:
        """Refund a queued song that never reached Suno and mark it failed."""
        await self._release_daily_slot(
            user_id,
            reference_id=reservation_id,
            task_id=str(task_id),
        )
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET status = $3, error_message = $4, updated_at = NOW()
            WHERE id = $1 AND user_id = $2
            """,
            task_id,
            user_id,
            TaskStatus.FAILED.value,
            message,
        )

    async def _persist_written_song(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        model: str,
        title: str,
        lyrics: str,
        style: str,
        instrumental: bool,
    ) -> None:
        """Store the lyrics the worker wrote and refresh the request hash.

        The row was inserted with a per-task placeholder hash because
        ``suno_tasks`` is ``UNIQUE(user_id, request_hash)`` and Simple-mode
        songs have no lyrics to hash yet. Keep the placeholder if the real
        hash collides with another task instead of failing the song.
        """
        from platform_api.services.generation_service import compute_suno_request_hash

        request_hash = compute_suno_request_hash(
            model=str(model or DEFAULT_SUNO_MUSIC_MODEL),
            title=title,
            lyrics=lyrics,
            style=style,
            instrumental=instrumental,
        )
        try:
            await self._pool.execute(
                """
                UPDATE suno_tasks
                SET title = $3, lyrics = $4, request_hash = $5, updated_at = NOW()
                WHERE id = $1 AND user_id = $2
                """,
                task_id,
                user_id,
                title,
                lyrics,
                request_hash,
            )
        except Exception:
            logger.info(
                "web-music request hash kept pending (collision?) user=%s task=%s",
                user_id,
                task_id,
            )
            await self._pool.execute(
                """
                UPDATE suno_tasks
                SET title = $3, lyrics = $4, updated_at = NOW()
                WHERE id = $1 AND user_id = $2
                """,
                task_id,
                user_id,
                title,
                lyrics,
            )

    async def _write_simple_song(
        self,
        user_id: UUID,
        *,
        task_id: UUID,
        brief: dict[str, Any],
        requested_title: str,
        instrumental: bool,
        style: str,
        negative_tags: str | None,
    ) -> tuple[str, str, list[ClaimedPoolItem]]:
        """Write one Simple-mode song's title and lyrics, worker side.

        Content-pool seeds are claimed here and returned unfinalized so the
        caller can release them if the Suno submit never happens.
        """
        from platform_api.dependencies import get_suno_blocklist_service
        from platform_api.services.ai_structure_diversity import choose_ai_structure_seed
        from platform_api.services.web_music_suno_guard import (
            is_valid_web_music_title,
            prepare_web_music_title,
            raise_if_suno_blocklisted,
            sanitize_text_for_suno,
        )

        prompt = str(brief.get("prompt") or "").strip()
        theme = str(brief.get("theme") or "").strip()
        structure = _compact_ws(str(brief.get("structure") or ""), 60)
        recent_titles = await self._recent_web_titles(user_id)
        runtime_config = await get_suno_blocklist_service().get_runtime_config()
        claimed_items: list[ClaimedPoolItem] = []
        pool_token = str(uuid4())
        pool_owner = f"web-music:{user_id}:{task_id}"
        pool_title = ""
        forced_opening = ""
        generated_title = ""
        lyrics = "Instrumental"
        try:
            if not str(requested_title or "").strip():
                try:
                    title_item = await claim_pool_item(
                        kind="titles",
                        reservation_owner=pool_owner,
                        reservation_token=pool_token,
                        avoid_texts=recent_titles,
                    )
                    claimed_items.append(title_item)
                    pool_title = sanitize_text_for_suno(
                        title_item.text, runtime_config=runtime_config
                    )
                except Exception as exc:
                    # Pools are an enhancement: an empty/exhausted pool or a DB
                    # hiccup must never block a user's paid generation.
                    logger.info(
                        "web-music title-pool seed unavailable user=%s task=%s reason=%s",
                        user_id,
                        task_id,
                        exc,
                    )
            if not instrumental:
                opening_item: ClaimedPoolItem | None = None
                try:
                    opening_item = await claim_pool_item(
                        kind="openings",
                        reservation_owner=pool_owner,
                        reservation_token=pool_token,
                    )
                    claimed_items.append(opening_item)
                    # Admin-blocked words in a seed would be refused by Suno and
                    # then rejected by our own guard; replace them before the
                    # opening reaches the lyrics prompt.
                    forced_opening = sanitize_text_for_suno(
                        build_forced_opening_text(
                            line1=opening_item.text,
                            line2=opening_item.secondary_text,
                        ),
                        runtime_config=runtime_config,
                    )
                except Exception as exc:
                    logger.info(
                        "web-music opening-pool seed unavailable user=%s task=%s reason=%s",
                        user_id,
                        task_id,
                        exc,
                    )
                structure_hint = structure
                if not structure_hint:
                    structure_hint = _structure_hint(
                        choose_ai_structure_seed(
                            batch_index=int(task_id.int % 64),
                        ).headers
                    )

                def _lyrics_prompt(opening: str) -> str:
                    return build_web_simple_lyrics_prompt(
                        prompt=prompt,
                        theme=theme,
                        forced_opening=opening,
                        structure_hint=structure_hint,
                        avoid_titles=recent_titles,
                    )

                logger.info(
                    "web-music simple lyrics start user=%s task=%s", user_id, task_id
                )
                try:
                    generated_lyrics, generated_title = await self._generation.generate_suno_lyrics(
                        _lyrics_prompt(forced_opening)
                    )
                except ExternalServiceError as exc:
                    if opening_item is None:
                        raise
                    # The pooled opening line is decorative, and Suno's artist
                    # filter can read it as a producer tag ("low-light" →
                    # "lowlight"). Drop it and try once without it before
                    # failing a song the listener already paid for.
                    logger.warning(
                        "web-music forced opening rejected; retrying without it "
                        "user=%s task=%s reason=%s",
                        user_id,
                        task_id,
                        exc,
                    )
                    claimed_items = [item for item in claimed_items if item is not opening_item]
                    try:
                        await release_claimed_items([opening_item])
                    except Exception:  # noqa: BLE001 - releasing a seed is best effort
                        logger.info(
                            "web-music opening seed release failed user=%s task=%s",
                            user_id,
                            task_id,
                            exc_info=True,
                        )
                    forced_opening = ""
                    generated_lyrics, generated_title = await self._generation.generate_suno_lyrics(
                        _lyrics_prompt("")
                    )
                lyrics = ensure_lyrics_opening(
                    str(generated_lyrics or "").strip() or prompt,
                    forced_opening,
                )

            title = ""
            for candidate in (
                requested_title,
                pool_title,
                str(generated_title or "").strip(),
                prompt,
            ):
                cleaned = prepare_web_music_title(title=candidate, lyrics="")
                if is_valid_web_music_title(cleaned):
                    title = cleaned
                    break
            if not title:
                raise ValidationError(
                    "Could not name this song. Describe the song you want in a few words.",
                    details={"field": "prompt"},
                )
            runtime_config = runtime_config or await get_suno_blocklist_service().get_runtime_config()
            # Simple mode writes its own lyrics and seeds, so a blocked token here
            # is ours, not the listener's. Replace it (the admin blocklist carries
            # a replacement for each term, e.g. lowlight -> afterglow) instead of
            # refunding a song because a pool opening line contained it.
            sanitized_lyrics = (
                lyrics
                if instrumental
                else sanitize_text_for_suno(str(lyrics or ""), runtime_config=runtime_config)
            )
            sanitized_title = sanitize_text_for_suno(
                str(title or ""), runtime_config=runtime_config
            )
            if sanitized_lyrics != lyrics or sanitized_title != title:
                logger.info(
                    "web-music sanitized generated words user=%s task=%s title_changed=%s",
                    user_id,
                    task_id,
                    sanitized_title != title,
                )
                title = sanitized_title
                lyrics = sanitized_lyrics
            raise_if_suno_blocklisted(
                runtime_config,
                title=title,
                lyrics="" if instrumental else lyrics,
                style=style,
                negative_tags=negative_tags or "",
            )
            return title, lyrics, claimed_items
        except BaseException:
            await release_claimed_items(claimed_items)
            raise

    async def _resolve_workspace_id(
        self,
        user_id: UUID,
        workspace_id: UUID | None,
    ) -> UUID:
        if workspace_id is not None:
            row = await self._pool.fetchrow(
                """
                SELECT id FROM web_music_workspaces
                WHERE id = $1 AND user_id = $2
                """,
                workspace_id,
                user_id,
            )
            if row is None:
                raise NotFoundError(
                    "Workspace not found.",
                    details={"workspace_id": str(workspace_id)},
                )
            return UUID(str(row["id"]))
        return await self.ensure_default_workspace(user_id)

    async def ensure_default_workspace(self, user_id: UUID) -> UUID:
        row = await self._pool.fetchrow(
            """
            SELECT id FROM web_music_workspaces
            WHERE user_id = $1 AND is_default = true
            LIMIT 1
            """,
            user_id,
        )
        if row is not None:
            return UUID(str(row["id"]))
        row = await self._pool.fetchrow(
            """
            WITH inserted AS (
                INSERT INTO web_music_workspaces (user_id, name, is_default)
                VALUES ($1, 'My Workspace', true)
                ON CONFLICT (user_id) WHERE is_default DO NOTHING
                RETURNING id
            )
            SELECT id FROM inserted
            UNION ALL
            SELECT id FROM web_music_workspaces
            WHERE user_id = $1 AND is_default = true
            LIMIT 1
            """,
            user_id,
        )
        return UUID(str(row["id"]))

    async def list_workspaces(self, user_id: UUID) -> list[dict[str, Any]]:
        await self.ensure_default_workspace(user_id)
        # Song counts come from one grouped pass over the user's generations; the
        # library panel shows them next to each workspace (spec §19.1). A LEFT JOIN
        # keeps a freshly created workspace at 0 instead of dropping it.
        rows = await self._pool.fetch(
            """
            SELECT w.id, w.name, w.is_default, w.created_at,
                   COALESCE(counts.song_count, 0) AS song_count
            FROM web_music_workspaces w
            LEFT JOIN (
                SELECT workspace_id, COUNT(*) AS song_count
                FROM suno_tasks
                WHERE user_id = $1 AND source = $2
                GROUP BY workspace_id
            ) counts ON counts.workspace_id = w.id
            WHERE w.user_id = $1
            ORDER BY w.is_default DESC, w.created_at ASC
            """,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        return [
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "is_default": bool(row["is_default"]),
                "song_count": int(row.get("song_count") or 0),
                "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
            }
            for row in rows
        ]

    async def create_workspace(self, user_id: UUID, *, name: str) -> dict[str, Any]:
        safe_name = str(name or "").strip()
        if not safe_name:
            raise ValidationError("Workspace name is required.", details={"field": "name"})
        if len(safe_name) > 120:
            raise ValidationError(
                "Workspace name must be 120 characters or fewer.",
                details={"field": "name"},
            )
        row = await self._pool.fetchrow(
            """
            INSERT INTO web_music_workspaces (user_id, name, is_default)
            VALUES ($1, $2, false)
            RETURNING id, name, is_default, created_at
            """,
            user_id,
            safe_name,
        )
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "is_default": bool(row["is_default"]),
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }

    async def update_workspace(
        self,
        user_id: UUID,
        workspace_id: UUID,
        *,
        name: str,
    ) -> dict[str, Any]:
        safe_name = str(name or "").strip()
        if not safe_name:
            raise ValidationError("Workspace name is required.", details={"field": "name"})
        if len(safe_name) > 120:
            raise ValidationError(
                "Workspace name must be 120 characters or fewer.",
                details={"field": "name"},
            )
        row = await self._pool.fetchrow(
            """
            UPDATE web_music_workspaces
            SET name = $3
            WHERE id = $1 AND user_id = $2
            RETURNING id, name, is_default, created_at
            """,
            workspace_id,
            user_id,
            safe_name,
        )
        if row is None:
            raise NotFoundError(
                "Workspace not found.",
                details={"workspace_id": str(workspace_id)},
            )
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "is_default": bool(row["is_default"]),
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }

    async def list_studio_projects(
        self,
        user_id: UUID,
        *,
        limit: int = 40,
        offset: int = 0,
        include_archived: bool = False,
        deleted: bool = False,
    ) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 100))
        safe_offset = max(0, int(offset))
        # S04 "Recently Deleted": the tab lists soft-deleted projects, every other list
        # hides them. One flag keeps both branches in one query.
        rows = await self._pool.fetch(
            """
            SELECT p.id, p.title, p.major_version, p.bpm, p.time_signature,
                   p.pinned, p.tags, p.archived, p.created_at, p.updated_at, p.data,
                   p.deleted_at,
                   COALESCE(c.comment_count, 0) AS comment_count,
                   c.last_comment_at
            FROM studio_projects p
            LEFT JOIN (
                SELECT project_id,
                       count(*)::int AS comment_count,
                       max(created_at) AS last_comment_at
                FROM studio_project_comments
                GROUP BY project_id
            ) c ON c.project_id = p.id
            WHERE p.user_id = $1
              AND ($4::boolean OR p.archived = false)
              AND (($5::boolean AND p.deleted_at IS NOT NULL)
                   OR (NOT $5::boolean AND p.deleted_at IS NULL))
            ORDER BY p.pinned DESC, p.updated_at DESC
            LIMIT $2 OFFSET $3
            """,
            user_id,
            safe_limit,
            safe_offset,
            bool(include_archived),
            bool(deleted),
        )
        total = await self._pool.fetchval(
            """
            SELECT count(*) FROM studio_projects
            WHERE user_id = $1 AND ($2::boolean OR archived = false)
              AND (($3::boolean AND deleted_at IS NOT NULL)
                   OR (NOT $3::boolean AND deleted_at IS NULL))
            """,
            user_id,
            bool(include_archived),
            bool(deleted),
        )
        items = [self._studio_project_payload(row, include_data=False) for row in rows]
        statuses = await self._studio_batch_sync_statuses(
            str(user_id), [str(row["id"]) for row in rows]
        )
        if statuses:
            for item in items:
                status = statuses.get(item["id"])
                item["sync"] = {"status": status} if status else None
        return {
            "items": items,
            "total": int(total or 0),
            "limit": safe_limit,
            "offset": safe_offset,
        }

    async def backfill_studio_mirror(self, limit: int = 20) -> dict[str, int]:
        """Queue links for projects created before the mirror existed.

        Bounded and idempotent: only projects without a link are queued, and
        repeated calls make progress because linked projects gain a status.
        """
        if self._studio_sync_endpoint() is None:
            return {"scanned": 0, "queued": 0}
        safe = max(1, min(int(limit), 50))
        rows = await self._pool.fetch(
            """
            SELECT id, user_id, title, major_version, bpm, time_signature, data
            FROM studio_projects
            WHERE deleted_at IS NULL
            ORDER BY updated_at ASC
            LIMIT $1
            """,
            safe,
        )
        if not rows:
            return {"scanned": 0, "queued": 0}
        by_user: dict[str, list[Any]] = {}
        for row in rows:
            by_user.setdefault(str(row["user_id"]), []).append(row)
        queued = 0
        for user_id, user_rows in by_user.items():
            statuses = await self._studio_batch_sync_statuses(
                user_id, [str(row["id"]) for row in user_rows]
            )
            for row in user_rows:
                if str(row["id"]) in statuses:
                    continue
                self.queue_studio_mirror(row)
                queued += 1
        return {"scanned": len(rows), "queued": queued}

    async def _studio_batch_sync_statuses(        self, user_id: str, project_ids: list[str]
    ) -> dict[str, str]:
        """Mirror status per project for the list; best-effort and never blocking."""
        endpoint = self._studio_sync_endpoint()
        if endpoint is None or not project_ids:
            return {}
        base, token = endpoint
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    f"{base}/internal/studio/projects/status",
                    headers={"x-internal-token": token},
                    json={"user_id": user_id, "project_ids": project_ids},
                )
            if response.status_code >= 400:
                return {}
            payload = response.json() or {}
            statuses = payload.get("statuses")
            if not isinstance(statuses, dict):
                return {}
            return {
                str(key): str(value)
                for key, value in statuses.items()
                if isinstance(value, str)
            }
        except Exception as exc:  # noqa: BLE001 - the list must render regardless
            logger.info("studio batch status failed: %s", exc)
            return {}

    @staticmethod
    def _studio_project_payload(row: Any, *, include_data: bool = True) -> dict[str, Any]:
        data = row.get("data") if hasattr(row, "get") else row["data"]
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = {}
        payload = {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "major_version": int(row["major_version"]),
            "bpm": int(row["bpm"]),
            "time_signature": str(row["time_signature"]),
            "pinned": bool(row.get("pinned")),
            "archived": bool(row.get("archived")),
            "tags": list(row.get("tags") or []),
            "comment_count": int(row.get("comment_count") or 0),
            "last_comment_at": (
                row["last_comment_at"].isoformat()
                if row.get("last_comment_at")
                else None
            ),
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
            "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
            "deleted_at": row["deleted_at"].isoformat() if row.get("deleted_at") else None,
        }
        if include_data:
            payload["data"] = data if isinstance(data, dict) else {}
        else:
            payload["thumb"] = WebMusicService._studio_thumb(
                data if isinstance(data, dict) else {}
            )
        return payload

    @staticmethod
    def _studio_thumb(data: dict[str, Any]) -> dict[str, Any]:
        """Compact arrangement preview for the project cards (S04).

        Only what a thumbnail needs: per-track colour and clip spans, capped so a large
        project cannot bloat the list response. The card scales bars to `end`.
        """
        lanes_raw = data.get("lanes")
        tracks_raw = data.get("tracks")
        lanes = lanes_raw if isinstance(lanes_raw, list) else []
        tracks = tracks_raw if isinstance(tracks_raw, list) else []
        by_id = {
            str(clip.get("id")): clip
            for clip in lanes
            if isinstance(clip, dict) and clip.get("id") is not None
        }
        rows: list[dict[str, Any]] = []
        end = 0.0
        for track in tracks[:12]:
            if not isinstance(track, dict):
                continue
            spans: list[dict[str, float]] = []
            for clip_id in (track.get("clipIds") or [])[:24]:
                clip = by_id.get(str(clip_id))
                if not isinstance(clip, dict):
                    continue
                try:
                    start = max(0.0, float(clip.get("start") or 0))
                    duration = max(0.0, float(clip.get("duration") or 0))
                except (TypeError, ValueError):
                    continue
                if duration <= 0:
                    continue
                spans.append({"s": round(start, 3), "d": round(duration, 3)})
                end = max(end, start + duration)
            rows.append({"c": str(track.get("color") or "#6b7280"), "clips": spans})
        return {"tracks": rows, "end": round(end, 3)}

    async def create_studio_project(
        self,
        user_id: UUID,
        *,
        title: str,
        major_version: int = 2,
        bpm: int = 120,
        time_signature: str = "4/4",
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_title = str(title or "Untitled Project").strip()[:120] or "Untitled Project"
        safe_bpm = max(20, min(int(bpm), 300))
        payload = data if isinstance(data, dict) else {"tracks": [], "clips": []}
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_projects
                (user_id, title, major_version, bpm, time_signature, data)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            RETURNING *
            """,
            user_id,
            safe_title,
            max(1, min(int(major_version), 10)),
            safe_bpm,
            str(time_signature or "4/4"),
            json.dumps(payload),
        )
        self.queue_studio_mirror(row)
        return self._studio_project_payload(row)

    async def get_studio_project(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL",
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        return self._studio_project_payload(row)

    async def studio_project_for_song(self, user_id: UUID, song_id: str) -> dict[str, Any]:
        """Find the existing Studio project that already contains this song.

        "Open in Studio" must load the project it created before, not create a
        duplicate on every click (the reference's create-or-load behavior).
        """
        safe_song = str(song_id or "").strip()[:128]
        if not safe_song:
            raise ValidationError("A song id is required.", details={"field": "song_id"})
        row = await self._pool.fetchrow(
            """
            SELECT id
            FROM studio_projects
            WHERE user_id = $1
              AND deleted_at IS NULL
              AND data ? 'lanes'
              AND EXISTS (
                SELECT 1
                FROM jsonb_array_elements(data->'lanes') AS lane
                WHERE lane->>'songId' = $2
              )
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            user_id,
            safe_song,
        )
        return {"id": str(row["id"]) if row else None}

    # --- Suno Studio mirror -------------------------------------------------
    # The mirror itself lives in musicapi (it owns the Suno accounts and the
    # pinned project mapping). platform_api only forwards the authoritative
    # document; it never stores a Suno id, cookie or JWT in the platform DB.

    @staticmethod
    def _studio_sync_document(row: Any) -> dict[str, Any] | None:
        """Serialise one platform project row for the mirror service."""
        if row is None:
            return None
        data = row["data"]
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (TypeError, ValueError):
                data = None
        if not isinstance(data, dict):
            data = {}
        try:
            major_version = int(row["major_version"] or 2)
        except (TypeError, ValueError):
            major_version = 2
        try:
            bpm = int(row["bpm"] or 120)
        except (TypeError, ValueError):
            bpm = 120
        return {
            "user_id": str(row["user_id"]),
            "title": str(row["title"] or "Untitled Project"),
            "major_version": major_version,
            "bpm": bpm,
            "time_signature": str(row["time_signature"] or "4/4"),
            "data": data,
        }

    def _studio_sync_endpoint(self) -> tuple[str, str] | None:
        from platform_api.config import get_settings

        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        base = str(settings.suno_api_base_url or "").rstrip("/")
        if not token or not base:
            return None
        return base, token

    def queue_studio_mirror(self, row: Any) -> None:
        """Queue a mirror push without making the user's save wait for Suno."""
        document = self._studio_sync_document(row)
        if document is None or self._studio_sync_endpoint() is None:
            return
        project_id = str(row["id"])
        try:
            asyncio.create_task(
                self._studio_enqueue_with_retry(str(row["user_id"]), project_id, document)
            )
        except RuntimeError:
            logger.debug("no event loop for studio mirror enqueue")

    async def _studio_enqueue_with_retry(
        self, user_id: str, project_id: str, document: dict[str, Any]
    ) -> None:
        """Retry the initial enqueue so a provider outage cannot drop it.

        If musicapi itself is unreachable the request never reaches its outbox, so
        the platform retries a few times; a periodic `refresh` re-arms it later if
        every attempt fails.
        """
        for attempt in range(3):
            result = await self._studio_sync_request(user_id, project_id, "enqueue", document)
            if result is not None:
                return
            await asyncio.sleep(2**attempt)

    def _schedule_studio_request(
        self,
        user_id: str,
        project_id: str,
        action: str,
        document: dict[str, Any] | None = None,
    ) -> None:
        """Run a mirror call in the background; never block the user's request."""
        try:
            asyncio.create_task(
                self._studio_sync_request(user_id, project_id, action, document)
            )
        except RuntimeError:
            # No running loop (a sync caller or a unit test): skip the mirror
            # rather than failing the write that triggered it.
            logger.debug("no event loop for studio mirror %s", action)

    async def _enrich_studio_assets(
        self, user_id: str, document: dict[str, Any]
    ) -> dict[str, Any]:
        """Attach the Suno clip id to audio clips that came from a generation.

        The editor stores the generation id (`songId`) and the variant, because
        the provider clip id is not exposed to the browser. The mirror needs the
        provider id to reference the audio asset, so resolve it here — one query
        for the whole document. Clips that cannot be resolved stay local and are
        reported by the mirror.
        """
        data = document.get("data")
        lanes = data.get("lanes") if isinstance(data, dict) else None
        if not isinstance(lanes, list):
            return document
        pending: list[str] = []
        for clip in lanes:
            if not isinstance(clip, dict) or clip.get("sunoAssetId"):
                continue
            song_id = str(clip.get("songId") or "").strip()
            variant = str(clip.get("songVariant") or "").strip()
            if not song_id or variant not in ("ok", "alt"):
                continue
            try:
                UUID(song_id)
            except ValueError:
                continue
            pending.append(song_id)
        if pending:
            try:
                rows = await self._pool.fetch(
                    """
                    SELECT id, audio_id_ok, audio_id_alt
                    FROM suno_tasks
                    WHERE user_id = $1 AND id = ANY($2::uuid[])
                    """,
                    UUID(user_id),
                    [UUID(value) for value in dict.fromkeys(pending)],
                )
            except Exception as exc:  # noqa: BLE001 - enrichment is best-effort
                logger.info("studio asset enrichment failed: %s", exc)
                rows = []
            assets: dict[str, str] = {}
            for row in rows:
                assets[str(row["id"]) + ":ok"] = str(row["audio_id_ok"] or "")
                assets[str(row["id"]) + ":alt"] = str(row["audio_id_alt"] or "")
            for clip in lanes:
                if not isinstance(clip, dict) or clip.get("sunoAssetId"):
                    continue
                key = f"{clip.get('songId')}:{clip.get('songVariant')}"
                asset = assets.get(key)
                if asset:
                    clip["sunoAssetId"] = asset
        await self._attach_upload_assets(user_id, lanes)
        return document

    async def _attach_upload_assets(
        self, user_id: str, lanes: list[Any]
    ) -> None:
        """Give studio uploads a Suno asset on the pinned account.

        Uploads live in our storage, which Suno cannot reference. The first sync
        imports each upload into Suno (recording the resulting clip id); later
        saves reuse the cached id. A failed import leaves the clip local, which
        the mirror reports as skipped.
        """
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        upload_ids = []
        for clip in lanes:
            if not isinstance(clip, dict) or clip.get("sunoAssetId"):
                continue
            value = str(clip.get("uploadId") or "").strip()
            if value:
                upload_ids.append(value)
        if not upload_ids:
            return
        try:
            rows = await self._pool.fetch(
                """
                SELECT id, filename, storage_key, suno_clip_id
                FROM studio_uploads
                WHERE user_id = $1 AND id = ANY($2::uuid[])
                """,
                UUID(user_id),
                [UUID(value) for value in dict.fromkeys(upload_ids)],
            )
        except Exception as exc:  # noqa: BLE001 - enrichment is best-effort
            logger.info("studio upload lookup failed: %s", exc)
            return
        if not rows:
            return
        endpoint = self._studio_sync_endpoint()
        if endpoint is None:
            return
        base, token = endpoint
        needs_import = any(
            not str(row["suno_clip_id"] or "").strip() for row in rows
        )
        storage = None
        if needs_import:
            try:
                storage_config = await resolve_streaming_storage_config(self._pool)
            except Exception as exc:  # noqa: BLE001
                logger.info("studio upload storage lookup failed: %s", exc)
                return
            if not storage_config.configured:
                return
            storage = StorageService.from_config(storage_config)

        for row in rows:
            clip_id = str(row["suno_clip_id"] or "").strip()
            if not clip_id and storage is not None:
                try:
                    url = await storage.get_signed_get_url(str(row["storage_key"]))
                    async with httpx.AsyncClient(timeout=120) as client:
                        response = await client.post(
                            f"{base}/internal/studio/assets/import",
                            headers={"x-internal-token": token},
                            json={
                                "user_id": user_id,
                                "url": url,
                                "filename": str(row["filename"] or "upload.mp3"),
                            },
                        )
                    if response.status_code >= 400:
                        logger.info(
                            "studio upload import rejected for %s: %s",
                            row["id"],
                            response.status_code,
                        )
                        continue
                    clip_id = str((response.json() or {}).get("clip_id") or "")
                except Exception as exc:  # noqa: BLE001
                    logger.info("studio upload import failed for %s: %s", row["id"], exc)
                    continue
                if clip_id:
                    await self._pool.execute(
                        "UPDATE studio_uploads SET suno_clip_id = $2 WHERE id = $1",
                        row["id"],
                        clip_id,
                    )
            if not clip_id:
                continue
            for clip in lanes:
                if (
                    isinstance(clip, dict)
                    and str(clip.get("uploadId") or "") == str(row["id"])
                ):
                    clip["sunoAssetId"] = clip_id

    async def _studio_sync_request(
        self,
        user_id: str,
        project_id: str,
        action: str,
        document: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        endpoint = self._studio_sync_endpoint()
        if endpoint is None:
            return None
        base, token = endpoint
        if document is not None and action in ("enqueue", "sync"):
            document = await self._enrich_studio_assets(user_id, document)
        # A status read backs the editor chip and must fail fast; a push may wait
        # for a slow provider save.
        timeout = 10 if action in ("status", "refresh") else 90
        if action == "plugins/author/job":
            timeout = 60
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                if action == "status":
                    response = await client.get(
                        f"{base}/internal/studio/projects/{project_id}/status",
                        headers={"x-internal-token": token},
                        params={"user_id": user_id},
                    )
                elif action == "plugins/author/job":
                    job_id = str((document or {}).get("job_id") or "")
                    response = await client.get(
                        f"{base}/internal/studio/projects/{project_id}/plugins/author/{job_id}",
                        headers={"x-internal-token": token},
                        params={"user_id": user_id},
                    )
                else:
                    response = await client.post(
                        f"{base}/internal/studio/projects/{project_id}/{action}",
                        headers={"x-internal-token": token},
                        json=document or {"user_id": user_id},
                    )
        except Exception as exc:  # provider outage must not break the editor
            logger.info("studio mirror %s failed for %s: %s", action, project_id, exc)
            return None
        if response.status_code >= 400:
            logger.info(
                "studio mirror %s rejected for %s: %s",
                action,
                project_id,
                response.status_code,
            )
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def load_studio_suno_version(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        """Replace the local document with Suno's, keeping local-only clips."""
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        document = self._studio_sync_document(row)
        if document is None:
            raise ValidationError("This project cannot be mirrored.")
        if self._studio_sync_endpoint() is None:
            raise ExternalServiceError(
                "The Suno Studio mirror is not configured.", is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        merged = await self._studio_sync_request(str(user_id), str(project_id), "merge", document)
        if not merged or not isinstance(merged.get("data"), dict):
            raise ExternalServiceError("Suno has no document to load for this project.", is_retryable=True)
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET
                bpm = $3,
                time_signature = $4,
                data = $5::jsonb,
                updated_at = now()
            WHERE id = $1 AND user_id = $2
            RETURNING *
            """,
            project_id,
            user_id,
            max(20, min(int(merged.get("bpm") or 120), 300)),
            str(merged.get("time_signature") or "4/4"),
            json.dumps(merged["data"]),
        )
        if updated is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        # Record the applied version so the next autosave does not re-push it.
        await self._studio_sync_request(
            str(user_id),
            str(project_id),
            "resolve",
            {
                **document,
                "resolution": "theirs",
                "version": merged.get("suno_version_id"),
                "data": merged["data"],
            },
        )
        return self._studio_project_payload(updated, include_data=True)

    async def keep_studio_local_version(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        """Rebase the conflict onto Suno's version and push the local document."""
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        document = self._studio_sync_document(row)
        if document is None:
            raise ValidationError("This project cannot be mirrored.")
        if self._studio_sync_endpoint() is None:
            raise ExternalServiceError(
                "The Suno Studio mirror is not configured.", is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        view = await self._studio_sync_request(
            str(user_id), str(project_id), "refresh", {"user_id": str(user_id)}
        )
        version = (view or {}).get("suno_remote_version_id")
        resolved = await self._studio_sync_request(
            str(user_id),
            str(project_id),
            "resolve",
            {**document, "resolution": "mine", "version": version},
        )
        pushed = await self._studio_sync_request(str(user_id), str(project_id), "sync", document)
        return pushed or resolved or {
            "status": "pending",
            "suno_project_id": None,
            "suno_version_id": None,
            "suno_remote_version_id": None,
            "last_error": None,
            "synced_at": None,
            "skipped_clips": [],
            "state_sync": True,
        }

    async def author_studio_plugin(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        instruction: str,
        required_controls: list[str] | None = None,
    ) -> dict[str, Any]:
        """Start a Suno agent plugin-authoring job for this project.

        The plugin library and the authoring agent live behind the pinned Suno
        account, so the work happens in musicapi; this method only forwards the
        instruction and returns the job the editor polls.
        """
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        document = self._studio_sync_document(row)
        if document is None:
            raise ValidationError("This project cannot be mirrored.")
        if self._studio_sync_endpoint() is None:
            raise ExternalServiceError(
                "The Suno Studio mirror is not configured.", is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        result = await self._studio_sync_request(
            str(user_id),
            str(project_id),
            "plugins/author",
            {
                **document,
                "instruction": instruction.strip()[:2000],
                "required_controls": [
                    str(control).strip()[:80]
                    for control in (required_controls or [])
                    if str(control).strip()
                ][:32],
            },
        )
        if not result or not result.get("job_id"):
            raise ExternalServiceError(
                "The plugin authoring agent could not start.", is_retryable=True
            )
        return result

    async def studio_plugin_authoring_job(
        self, user_id: UUID, project_id: UUID, job_id: str
    ) -> dict[str, Any]:
        """Read one plugin-authoring job; the editor polls this until ready."""
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        if self._studio_sync_endpoint() is None:
            raise ExternalServiceError(
                "The Suno Studio mirror is not configured.", is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        result = await self._studio_sync_request(
            str(user_id), str(project_id), "plugins/author/job", {"job_id": job_id}
        )
        if not result:
            raise ExternalServiceError(
                "The plugin authoring job is unavailable.", is_retryable=True
            )
        return result

    async def studio_sync_status(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        view = await self._studio_sync_request(str(user_id), str(project_id), "status")
        return view or {
            "status": "pending",
            "suno_project_id": None,
            "suno_version_id": None,
            "suno_remote_version_id": None,
            "last_error": None,
            "synced_at": None,
            "skipped_clips": [],
            "state_sync": False,
        }

    async def refresh_studio_project(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        """Ask Suno whether it moved ahead; never touches the local document.

        An unlinked project used to re-arm its mirror here. The editor calls this on open
        and every 15 s, and an enqueue may wait up to 90 s on a slow provider — with a
        mirror that cannot link, every poll became a fresh 40 s push and the API drowned
        in its own retries (QA follow-up). Healing now belongs to saves (which queue the
        mirror) and to the explicit Send to Suno Sync action.
        """
        project = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        view = await self._studio_sync_request(str(user_id), str(project_id), "refresh")
        return view or {
            "status": "pending",
            "suno_project_id": None,
            "suno_version_id": None,
            "suno_remote_version_id": None,
            "last_error": None,
            "synced_at": None,
            "skipped_clips": [],
            "state_sync": False,
        }

    async def sync_studio_project(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        document = self._studio_sync_document(row)
        if document is None:
            raise ValidationError("This project cannot be mirrored.")
        if self._studio_sync_endpoint() is None:
            raise ExternalServiceError(
                "The Suno Studio mirror is not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        result = await self._studio_sync_request(str(user_id), str(project_id), "sync", document)
        if result is None:
            raise ExternalServiceError(
                "The Suno Studio mirror did not accept this project.",
                is_retryable=True,
            )
        return result

    async def touch_studio_presence(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        client_id: str = "",
        display_name: str = "",
        color: str = "#38bdf8",
        cursor_time: float = 0,
        playhead: float = 0,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        session_id = str(client_id or user_id)[:200]
        await self._pool.execute(
            """
            INSERT INTO studio_editor_presence
                (project_id, client_id, user_id, display_name, color, cursor_time, playhead, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, now())
            ON CONFLICT (project_id, client_id) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                display_name = EXCLUDED.display_name,
                color = EXCLUDED.color,
                cursor_time = EXCLUDED.cursor_time,
                playhead = EXCLUDED.playhead,
                updated_at = now()
            """,
            project_id,
            session_id,
            user_id,
            str(display_name or "").strip()[:120],
            str(color or "#38bdf8")[:16],
            float(cursor_time or 0),
            float(playhead or 0),
        )
        return {"ok": True}

    async def list_studio_presence(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        client_id: str = "",
        lease_seconds: int = 30,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        lease = max(5, min(int(lease_seconds), 300))
        rows = await self._pool.fetch(
            """
            SELECT client_id, user_id, display_name, color, cursor_time, playhead, updated_at
            FROM studio_editor_presence
            WHERE project_id = $1
              AND ($2 = '' OR client_id <> $2)
              AND updated_at > now() - ($3 * interval '1 second')
            ORDER BY updated_at DESC
            """,
            project_id,
            str(client_id or ""),
            lease,
        )
        return {
            "items": [
                {
                    "client_id": str(row["client_id"]),
                    "user_id": str(row["user_id"]),
                    "display_name": str(row["display_name"] or ""),
                    "color": str(row["color"] or "#38bdf8"),
                    "cursor_time": float(row["cursor_time"] or 0),
                    "playhead": float(row["playhead"] or 0),
                    "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
                }
                for row in rows
            ]
        }

    async def update_studio_project(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        title: str | None = None,
        major_version: int | None = None,
        bpm: int | None = None,
        time_signature: str | None = None,
        data: dict[str, Any] | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        tags: list[str] | None = None,
        expected_updated_at: datetime | None = None,
    ) -> dict[str, Any]:
        # Optimistic concurrency: a write carrying the version it was based on must
        # fail if another writer (a second tab, a fork, a version restore) moved it.
        if expected_updated_at is not None:
            current = await self._pool.fetchrow(
                "SELECT updated_at FROM studio_projects WHERE id = $1 AND user_id = $2",
                project_id,
                user_id,
            )
            if current is not None and current["updated_at"] is not None:
                if abs((current["updated_at"] - expected_updated_at).total_seconds()) > 0.001:
                    raise ConflictError(
                        "This project changed since you loaded it. Reload before saving.",
                        details={"project_id": str(project_id)},
                    )

        safe_tags = None
        if tags is not None:
            safe_tags = sorted(
                {
                    str(tag).strip()[:32]
                    for tag in tags
                    if str(tag).strip()
                }
            )[:12]
        row = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET
                title = COALESCE($3, title),
                major_version = COALESCE($4, major_version),
                bpm = COALESCE($5, bpm),
                time_signature = COALESCE($6, time_signature),
                data = COALESCE($7::jsonb, data),
                pinned = COALESCE($8, pinned),
                tags = COALESCE($9::text[], tags),
                archived = COALESCE($10, archived),
                updated_at = now()
            WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
            RETURNING *
            """,
            project_id,
            user_id,
            str(title).strip()[:120] if title is not None and str(title).strip() else None,
            max(1, min(int(major_version), 10)) if major_version is not None else None,
            max(20, min(int(bpm), 300)) if bpm is not None else None,
            str(time_signature) if time_signature is not None else None,
            json.dumps(data) if isinstance(data, dict) else None,
            bool(pinned) if pinned is not None else None,
            safe_tags,
            bool(archived) if archived is not None else None,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        self.queue_studio_mirror(row)
        return self._studio_project_payload(row)

    async def delete_studio_project(self, user_id: UUID, project_id: UUID) -> None:
        """Soft delete (S04): the row stays so "Recently Deleted" can restore it."""
        row = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET deleted_at = now(), updated_at = now()
            WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
            RETURNING id, user_id, data
            """,
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        # Never delete the Suno copy: archive it so the user's reference account
        # keeps the project instead of silently losing it. Fire-and-forget: a
        # slow provider must not hold the delete request open.
        if self._studio_sync_endpoint() is not None:
            self._schedule_studio_request(
                str(row["user_id"]),
                str(row["id"]),
                "archive",
                {"user_id": str(row["user_id"]), "archived": True},
            )

    async def restore_studio_project(self, user_id: UUID, project_id: UUID) -> dict[str, Any]:
        """S04: put a soft-deleted project back in the Projects tab."""
        row = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET deleted_at = NULL, updated_at = now()
            WHERE id = $1 AND user_id = $2 AND deleted_at IS NOT NULL
            RETURNING *
            """,
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError(
                "Deleted Studio project not found.",
                details={"project_id": str(project_id)},
            )
        return self._studio_project_payload(row, include_data=False)

    async def fork_studio_project(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        title: str | None = None,
    ) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_projects
                (user_id, title, major_version, bpm, time_signature, data)
            SELECT $2, COALESCE($3, title || ' copy'), major_version, bpm, time_signature, data
            FROM studio_projects WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
            RETURNING *
            """,
            project_id,
            user_id,
            str(title).strip()[:120] if title and str(title).strip() else None,
        )
        if row is None:
            raise NotFoundError("Studio project not found.", details={"project_id": str(project_id)})
        self.queue_studio_mirror(row)
        return self._studio_project_payload(row)

    @staticmethod
    def _studio_version_payload(row: Any, *, include_data: bool = False) -> dict[str, Any]:
        data = row["data"] if hasattr(row, "get") else row["data"]
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = {}
        payload = {
            "id": str(row["id"]),
            "project_id": str(row["project_id"]),
            "label": row["label"],
            "title": str(row["title"]),
            "bpm": int(row["bpm"]),
            "time_signature": str(row["time_signature"]),
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        }
        if include_data:
            payload["data"] = data if isinstance(data, dict) else {}
        return payload

    async def create_studio_project_version(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        label: str | None = None,
        auto: bool = False,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        if auto:
            # Versions are automatic in the reference (§25) and cluster seconds apart.
            # Throttle server-side so several tabs cannot multiply snapshots, and so a
            # burst of edits cannot fill the (bounded) list.
            newest = await self._pool.fetchrow(
                """
                SELECT * FROM studio_project_versions
                WHERE project_id = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                project_id,
            )
            if newest is not None and newest["created_at"] is not None:
                age = (datetime.now(timezone.utc) - newest["created_at"]).total_seconds()
                if age < AUTO_VERSION_MIN_SECONDS:
                    return self._studio_version_payload(newest)
        safe_label = str(label).strip()[:120] if label and str(label).strip() else None
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_project_versions
                (project_id, user_id, label, title, bpm, time_signature, data)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
            RETURNING *
            """,
            project_id,
            user_id,
            safe_label,
            str(project["title"]),
            int(project["bpm"]),
            str(project["time_signature"]),
            json.dumps(project["data"]) if isinstance(project["data"], dict) else project["data"],
        )
        await self._pool.execute(
            """
            DELETE FROM studio_project_versions
            WHERE project_id = $1
              AND id NOT IN (
                SELECT id FROM studio_project_versions
                WHERE project_id = $1
                ORDER BY created_at DESC
                LIMIT 50
              )
            """,
            project_id,
        )
        return self._studio_version_payload(row)

    async def list_studio_project_versions(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        limit: int = 30,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        safe_limit = max(1, min(int(limit), 100))
        rows = await self._pool.fetch(
            """
            SELECT * FROM studio_project_versions
            WHERE project_id = $1 AND user_id = $2
            ORDER BY created_at DESC
            LIMIT $3
            """,
            project_id,
            user_id,
            safe_limit,
        )
        return {
            "items": [self._studio_version_payload(row) for row in rows],
            "total": len(rows),
        }

    async def restore_studio_project_version(
        self,
        user_id: UUID,
        project_id: UUID,
        version_id: UUID,
    ) -> dict[str, Any]:
        version = await self._pool.fetchrow(
            """
            SELECT * FROM studio_project_versions
            WHERE id = $1 AND project_id = $2 AND user_id = $3
            """,
            version_id,
            project_id,
            user_id,
        )
        if version is None:
            raise NotFoundError(
                "Studio project version not found.",
                details={"version_id": str(version_id)},
            )
        row = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET
                title = $3,
                bpm = $4,
                time_signature = $5,
                data = $6::jsonb,
                updated_at = now()
            WHERE id = $1 AND user_id = $2
            RETURNING *
            """,
            project_id,
            user_id,
            str(version["title"]),
            int(version["bpm"]),
            str(version["time_signature"]),
            json.dumps(version["data"])
            if isinstance(version["data"], dict)
            else version["data"],
        )
        if row is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        self.queue_studio_mirror(row)
        return self._studio_project_payload(row)

    async def create_studio_project_share(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        expires_days: int = 7,
        permission: str = "view",
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        safe_permission = str(permission or "view").strip().lower()
        if safe_permission not in ("view", "edit"):
            raise ValidationError(
                "Share permission must be view or edit.",
                details={"field": "permission"},
            )
        token = secrets.token_urlsafe(24)
        expires_at = datetime.now(timezone.utc) + timedelta(
            days=max(1, min(int(expires_days), 90))
        )
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_project_shares
                (project_id, user_id, token, expires_at, permission)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING *
            """,
            project_id,
            user_id,
            token,
            expires_at,
            safe_permission,
        )
        return {
            "id": str(row["id"]),
            "token": token,
            "path": f"/studio/shared/{token}",
            "expires_at": expires_at.isoformat(),
            "permission": safe_permission,
        }

    async def revoke_studio_project_share(
        self,
        user_id: UUID,
        project_id: UUID,
        share_id: UUID,
    ) -> None:
        row = await self._pool.fetchrow(
            """
            UPDATE studio_project_shares
            SET revoked_at = now()
            WHERE id = $1 AND project_id = $2 AND user_id = $3
            RETURNING id
            """,
            share_id,
            project_id,
            user_id,
        )
        if row is None:
            raise NotFoundError(
                "Studio share not found.",
                details={"share_id": str(share_id)},
            )

    async def list_studio_project_shares(
        self,
        user_id: UUID,
        project_id: UUID,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        rows = await self._pool.fetch(
            """
            SELECT id, token, permission, expires_at, revoked_at, created_at
            FROM studio_project_shares
            WHERE project_id = $1 AND user_id = $2
            ORDER BY created_at DESC
            LIMIT 50
            """,
            project_id,
            user_id,
        )
        now = datetime.now(timezone.utc)
        return {
            "items": [
                {
                    "id": str(row["id"]),
                    "token": str(row["token"]),
                    "path": f"/studio/shared/{row['token']}",
                    "permission": str(row["permission"]),
                    "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
                    "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
                    "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                    "active": bool(
                        row["revoked_at"] is None
                        and (row["expires_at"] is None or row["expires_at"] > now)
                    ),
                }
                for row in rows
            ]
        }

    async def get_studio_shared_project(self, token: str) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            """
            SELECT
                p.id AS project_id,
                p.title,
                p.major_version,
                p.bpm,
                p.time_signature,
                p.data,
                s.permission,
                p.created_at AS project_created_at,
                p.updated_at AS project_updated_at
            FROM studio_project_shares s
            JOIN studio_projects p ON p.id = s.project_id
            WHERE s.token = $1
              AND s.revoked_at IS NULL
              AND (s.expires_at IS NULL OR s.expires_at > now())
            """,
            str(token or "").strip(),
        )
        if row is None:
            raise NotFoundError("Shared Studio project not found or expired.")
        # The join exposes share and project columns; build from the project
        # fields without returning the share token in the project payload.
        project_row = {
            "id": row["project_id"],
            "title": row["title"],
            "major_version": row["major_version"],
            "bpm": row["bpm"],
            "time_signature": row["time_signature"],
            "data": row["data"],
            "created_at": row["project_created_at"],
            "updated_at": row["project_updated_at"],
        }
        payload = self._studio_project_payload(project_row)
        payload["permission"] = str(row["permission"] or "view")
        payload["read_only"] = str(row["permission"] or "view") != "edit"
        return payload

    async def update_studio_shared_project(
        self,
        token: str,
        user_id: UUID,
        *,
        title: str | None = None,
        bpm: int | None = None,
        time_signature: str | None = None,
        data: dict[str, Any] | None = None,
        expected_updated_at: datetime | None = None,
    ) -> dict[str, Any]:
        share = await self._pool.fetchrow(
            """
            SELECT project_id, permission
            FROM studio_project_shares
            WHERE token = $1
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > now())
            """,
            str(token or "").strip(),
        )
        if share is None:
            raise NotFoundError("Shared Studio project not found or expired.")
        if str(share["permission"] or "view") != "edit":
            raise ForbiddenError("This share link is view-only.")
        if expected_updated_at is not None:
            current = await self._pool.fetchrow(
                "SELECT updated_at FROM studio_projects WHERE id = $1",
                UUID(str(share["project_id"])),
            )
            if (
                current is not None
                and current["updated_at"] is not None
                and abs((current["updated_at"] - expected_updated_at).total_seconds()) > 0.001
            ):
                raise ConflictError(
                    "This project changed since you loaded it. Reload before saving.",
                    details={"project_id": str(share["project_id"])},
                )
        row = await self._pool.fetchrow(
            """
            UPDATE studio_projects SET
                title = COALESCE($2, title),
                bpm = COALESCE($3, bpm),
                time_signature = COALESCE($4, time_signature),
                data = COALESCE($5::jsonb, data),
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            UUID(str(share["project_id"])),
            str(title).strip()[:120] if title is not None and str(title).strip() else None,
            max(20, min(int(bpm), 300)) if bpm is not None else None,
            str(time_signature) if time_signature is not None else None,
            json.dumps(data) if isinstance(data, dict) else None,
        )
        if row is None:
            raise NotFoundError("Shared Studio project not found.")
        payload = self._studio_project_payload(row)
        payload["permission"] = "edit"
        payload["read_only"] = False
        payload["edited_by"] = str(user_id)
        return payload

    @staticmethod
    def _studio_comment_payload(row: Any) -> dict[str, Any]:
        try:
            clip_id = row["clip_id"]
        except (KeyError, IndexError):
            clip_id = None
        return {
            "id": str(row["id"]),
            "clip_id": str(clip_id) if clip_id else None,
            "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
            "author_name": str(row["author_name"]),
            "body": str(row["body"]),
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        }

    async def _active_share_project_id(self, token: str) -> UUID:
        row = await self._pool.fetchrow(
            """
            SELECT project_id FROM studio_project_shares
            WHERE token = $1
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > now())
            """,
            str(token or "").strip(),
        )
        if row is None:
            raise NotFoundError("Shared Studio project not found or expired.")
        return UUID(str(row["project_id"]))

    async def wait_studio_share_update(
        self,
        token: str,
        *,
        since: datetime | None = None,
        timeout_seconds: int = 20,
    ) -> dict[str, Any]:
        project_id = await self._active_share_project_id(token)
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        deadline = time.monotonic() + max(1, min(int(timeout_seconds), 25))
        while True:
            row = await self._pool.fetchrow(
                "SELECT updated_at FROM studio_projects WHERE id = $1",
                project_id,
            )
            if row is None:
                raise NotFoundError("Studio project not found.")
            updated_at = row["updated_at"]
            updated_iso = updated_at.isoformat() if updated_at else None
            if since is None:
                return {"changed": False, "updated_at": updated_iso}
            if updated_at is not None and updated_at > since:
                return {"changed": True, "updated_at": updated_iso}
            if time.monotonic() >= deadline:
                return {"changed": False, "updated_at": updated_iso}
            await asyncio.sleep(1)

    async def fork_studio_shared_project(
        self,
        user_id: UUID,
        token: str,
    ) -> dict[str, Any]:
        project_id = await self._active_share_project_id(token)
        project = await self._pool.fetchrow(
            "SELECT * FROM studio_projects WHERE id = $1",
            project_id,
        )
        if project is None:
            raise NotFoundError("Shared Studio project not found.")
        title = f"{str(project['title'])[:105]} (shared copy)"
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_projects
                (user_id, title, major_version, bpm, time_signature, data)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            RETURNING *
            """,
            user_id,
            title,
            int(project["major_version"]),
            int(project["bpm"]),
            str(project["time_signature"]),
            json.dumps(project["data"])
            if isinstance(project["data"], dict)
            else project["data"],
        )
        return self._studio_project_payload(row)

    async def touch_studio_shared_presence(
        self,
        token: str,
        user_id: UUID,
        *,
        display_name: str,
        playhead_seconds: float | None = None,
        selected_lane_id: str | None = None,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        share = await self._pool.fetchrow(
            """
            SELECT project_id, permission
            FROM studio_project_shares
            WHERE token = $1
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > now())
            """,
            str(token or "").strip(),
        )
        if share is None:
            raise NotFoundError("Shared Studio project not found or expired.")
        if str(share["permission"] or "view") != "edit":
            raise ForbiddenError("This share link is view-only.")
        project_id = UUID(str(share["project_id"]))
        name = str(display_name or "").strip()[:80] or "Collaborator"
        # One row per editor session; without an explicit client id the share page keeps
        # one row per user, which is what the previous (pre-client-id) contract implied.
        client = str(client_id or "").strip()[:120] or f"share-{user_id}"
        playhead = max(0.0, float(playhead_seconds)) if playhead_seconds is not None else 0.0
        await self._pool.execute(
            """
            INSERT INTO studio_editor_presence
                (project_id, client_id, user_id, display_name, cursor_time, playhead, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, now())
            ON CONFLICT (project_id, client_id)
            DO UPDATE SET
                display_name = EXCLUDED.display_name,
                user_id = EXCLUDED.user_id,
                playhead = EXCLUDED.playhead,
                updated_at = now()
            """,
            project_id,
            client,
            user_id,
            name,
            0.0,
            playhead,
        )
        await self._pool.execute(
            "DELETE FROM studio_editor_presence WHERE project_id = $1 AND updated_at < now() - interval '90 seconds'",
            project_id,
        )
        rows = await self._pool.fetch(
            """
            SELECT user_id, display_name, playhead, updated_at
            FROM studio_editor_presence
            WHERE project_id = $1 AND updated_at >= now() - interval '90 seconds'
            ORDER BY updated_at DESC
            """,
            project_id,
        )
        return {
            "items": [
                {
                    "user_id": str(row["user_id"]),
                    "display_name": str(row["display_name"]),
                    "last_seen": row["updated_at"].isoformat() if row["updated_at"] else None,
                    "playhead_seconds": (
                        float(row["playhead"]) if row["playhead"] is not None else None
                    ),
                    "selected_lane_id": None,
                }

                for row in rows
            ]
        }

    async def add_studio_share_comment(
        self,
        token: str,
        *,
        author_name: str,
        body: str,
        parent_id: UUID | None = None,
    ) -> dict[str, Any]:
        project_id = await self._active_share_project_id(token)
        safe_name = str(author_name or "").strip()[:80] or "Guest"
        safe_body = str(body or "").strip()
        if not safe_body:
            raise ValidationError("Comment cannot be empty.", details={"field": "body"})
        if len(safe_body) > 2000:
            raise ValidationError(
                "Comment must be 2000 characters or fewer.",
                details={"field": "body"},
            )
        if parent_id is not None:
            parent = await self._pool.fetchrow(
                """
                SELECT id FROM studio_project_comments
                WHERE id = $1 AND project_id = $2
                """,
                parent_id,
                project_id,
            )
            if parent is None:
                raise ValidationError(
                    "Reply target was not found.",
                    details={"field": "parent_id"},
                )
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_project_comments
                (project_id, author_name, body, parent_id)
            VALUES ($1, $2, $3, $4)
            RETURNING *
            """,
            project_id,
            safe_name,
            safe_body,
            parent_id,
        )
        return self._studio_comment_payload(row)

    async def list_studio_share_comments(
        self,
        token: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        project_id = await self._active_share_project_id(token)
        safe_limit = max(1, min(int(limit), 100))
        rows = await self._pool.fetch(
            """
            SELECT * FROM studio_project_comments
            WHERE project_id = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            project_id,
            safe_limit,
        )
        return {"items": [self._studio_comment_payload(row) for row in rows]}

    async def list_studio_project_comments(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        limit: int = 100,
        clip_id: str | None = None,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        safe_limit = max(1, min(int(limit), 100))
        safe_clip = str(clip_id or "").strip()[:128] or None
        rows = await self._pool.fetch(
            """
            SELECT * FROM studio_project_comments
            WHERE project_id = $1
              AND ($3::text IS NULL OR clip_id = $3)
            ORDER BY created_at DESC
            LIMIT $2
            """,
            project_id,
            safe_limit,
            safe_clip,
        )
        return {"items": [self._studio_comment_payload(row) for row in rows]}

    async def add_studio_project_comment(
        self,
        user_id: UUID,
        project_id: UUID,
        *,
        author_name: str,
        body: str,
        parent_id: UUID | None = None,
        clip_id: str | None = None,
    ) -> dict[str, Any]:
        project = await self._pool.fetchrow(
            "SELECT id FROM studio_projects WHERE id = $1 AND user_id = $2",
            project_id,
            user_id,
        )
        if project is None:
            raise NotFoundError(
                "Studio project not found.",
                details={"project_id": str(project_id)},
            )
        safe_name = str(author_name or "").strip()[:80] or "You"
        safe_body = str(body or "").strip()
        if not safe_body:
            raise ValidationError("Comment cannot be empty.", details={"field": "body"})
        if len(safe_body) > 2000:
            raise ValidationError(
                "Comment must be 2000 characters or fewer.",
                details={"field": "body"},
            )
        if parent_id is not None:
            parent = await self._pool.fetchrow(
                "SELECT id FROM studio_project_comments WHERE id = $1 AND project_id = $2",
                parent_id,
                project_id,
            )
            if parent is None:
                raise ValidationError(
                    "Reply target was not found.",
                    details={"field": "parent_id"},
                )
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_project_comments
                (project_id, user_id, author_name, body, parent_id, clip_id)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING *
            """,
            project_id,
            user_id,
            safe_name,
            safe_body,
            parent_id,
            str(clip_id or "").strip()[:128] or None,
        )
        return self._studio_comment_payload(row)

    def _studio_upload_payload(self, row: Any, url: str) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "filename": str(row["filename"]),
            "content_type": str(row["content_type"]),
            "size_bytes": int(row["size_bytes"] or 0),
            "duration_seconds": (
                float(row["duration_seconds"])
                if row["duration_seconds"] is not None
                else None
            ),
            "url": url,
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        }

    async def _store_voice_audio(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
    ) -> str:
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        if not data:
            raise ValidationError("The audio sample is empty.")
        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ExternalServiceError(
                "Voice sample uploads are not configured.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        base_type = str(content_type or "").split(";")[0].strip().lower()
        safe_ext = {
            "audio/webm": "webm",
            "audio/ogg": "ogg",
            "audio/wav": "wav",
            "audio/x-wav": "wav",
            "audio/mp4": "m4a",
            "audio/mpeg": "mp3",
            "audio/mp3": "mp3",
        }.get(base_type, "webm")
        key = f"studio/voice/{user_id}/{uuid4()}.{safe_ext}"
        try:
            storage = StorageService.from_config(config)
            await storage.upload_bytes(
                key=key,
                data=data,
                content_type=content_type or "audio/webm",
            )
            return await storage.get_signed_get_url(key)
        except Exception as exc:
            logger.exception("Voice sample upload failed for user %s", user_id)
            raise ExternalServiceError(
                "Could not store the voice sample.",
                is_retryable=True,
                details={"provider": "storage"},
            ) from exc

    async def create_voice_sample(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        if len(data) > 25 * 1024 * 1024:
            raise ValidationError("Voice samples are limited to 25 MB.")
        audio_url = await self._store_voice_audio(
            user_id, filename=filename, content_type=content_type, data=data
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                response = await client.post(
                    f"{base}/internal/studio/voice/sample",
                    headers={"x-internal-token": token},
                    json={"audio_url": audio_url},
                )
                if response.status_code >= 400:
                    detail = "Voice sample processing failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    raise ExternalServiceError(detail, is_retryable=False)
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(
                "Could not reach the voice sample service.",
                is_retryable=True,
            ) from exc
        return {
            "sample_id": str(payload.get("voice_recording_id") or ""),
            "voice_recording_id": str(payload.get("voice_recording_id") or ""),
            "upload_id": payload.get("upload_id"),
            "processed_id": payload.get("processed_id"),
            "audio_url": audio_url,
            "filename": filename[:240],
        }

    async def get_voice_phrase(self) -> dict[str, Any]:
        from platform_api.config import get_settings

        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        base = str(settings.suno_api_base_url or "").rstrip("/")
        if not token:
            raise ExternalServiceError("Studio operations are not configured.", is_retryable=False)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(
                    f"{base}/internal/studio/voice/phrase",
                    headers={"x-internal-token": token},
                )
                response.raise_for_status()
                return response.json()
        except Exception as exc:
            raise ExternalServiceError("Could not load the voice verification phrase.", is_retryable=True) from exc

    async def verify_voice_sample(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
        phrase_id: str,
        source_voice_recording_id: str,
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        if not phrase_id.strip() or not source_voice_recording_id.strip():
            raise ValidationError("The voice verification session is incomplete.")
        audio_url = await self._store_voice_audio(
            user_id, filename=filename, content_type=content_type, data=data
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        base = str(settings.suno_api_base_url or "").rstrip("/")
        if not token:
            raise ExternalServiceError("Studio operations are not configured.", is_retryable=False)
        try:
            async with httpx.AsyncClient(timeout=240) as client:
                response = await client.post(
                    f"{base}/internal/studio/voice/verify",
                    headers={"x-internal-token": token},
                    json={
                        "audio_url": audio_url,
                        "phrase_id": phrase_id,
                        "source_voice_recording_id": source_voice_recording_id,
                    },
                )
                if response.status_code >= 400:
                    detail = "Voice verification failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    raise ExternalServiceError(detail, is_retryable=False)
                return response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError("Could not verify the voice sample.", is_retryable=True) from exc

    async def create_voice_persona(
        self,
        user_id: UUID,
        *,
        name: str,
        styles: str,
        voice_id: str,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()[:80]
        clean_voice = str(voice_id or "").strip()
        if not clean_name:
            raise ValidationError("name is required.", details={"field": "name"})
        if not clean_voice:
            raise ValidationError("Voice verification is not complete.", details={"field": "voice_id"})
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_personas
                (user_id, name, styles, description, source_clip_id, provider_persona_id, status)
            VALUES ($1, $2, $3, NULL, NULL, $4, 'complete')
            RETURNING *
            """,
            user_id,
            clean_name,
            str(styles or "").strip() or None,
            clean_voice,
        )
        return self._studio_persona_payload(row)

    async def create_studio_image(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
    ) -> dict[str, Any]:
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        if not data:
            raise ValidationError("The uploaded image is empty.")
        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ExternalServiceError(
                "Image uploads are not configured.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        safe_ext = {
            "image/jpeg": "jpg",
            "image/jpg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
            "image/gif": "gif",
        }.get(str(content_type or "").split(";")[0].strip().lower(), "jpg")
        key = f"studio/images/{user_id}/{uuid4()}.{safe_ext}"
        try:
            storage = StorageService.from_config(config)
            await storage.upload_bytes(
                key=key,
                data=data,
                content_type=content_type or "image/jpeg",
            )
            url = await storage.get_signed_get_url(key, expires_seconds=24 * 60 * 60)
        except Exception as exc:
            logger.exception("Studio image upload failed for user %s", user_id)
            raise ExternalServiceError(
                "Could not store the uploaded image.",
                is_retryable=True,
                details={"provider": "storage"},
            ) from exc
        return {
            "url": url,
            "filename": filename[:240] or f"image.{safe_ext}",
            "content_type": content_type or "image/jpeg",
            "size_bytes": len(data),
        }

    async def create_studio_video_file(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
    ) -> dict[str, Any]:
        """Store one reference clip for the create composer (Suno: max 1)."""
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        if not data:
            raise ValidationError("The uploaded video is empty.")
        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ExternalServiceError(
                "Video uploads are not configured.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        safe_ext = {
            "video/mp4": "mp4",
            "video/quicktime": "mov",
            "video/webm": "webm",
        }.get(str(content_type or "").split(";")[0].strip().lower())
        if safe_ext is None:
            raise ValidationError(
                "Attach an MP4, MOV, or WebM clip.",
                details={"field": "file"},
            )
        key = f"studio/videos/{user_id}/{uuid4()}.{safe_ext}"
        try:
            storage = StorageService.from_config(config)
            await storage.upload_bytes(
                key=key,
                data=data,
                content_type=content_type or "video/mp4",
            )
            url = await storage.get_signed_get_url(key, expires_seconds=24 * 60 * 60)
        except Exception as exc:
            logger.exception("Studio video upload failed for user %s", user_id)
            raise ExternalServiceError(
                "Could not store the uploaded video.",
                is_retryable=True,
                details={"provider": "storage"},
            ) from exc
        return {
            "url": url,
            "filename": filename[:240] or f"video.{safe_ext}",
            "content_type": content_type or "video/mp4",
            "size_bytes": len(data),
        }

    async def list_studio_uploads(
        self,
        user_id: UUID,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        safe_limit = max(1, min(int(limit), 100))
        rows = await self._pool.fetch(
            """
            SELECT id, filename, content_type, size_bytes, duration_seconds,
                   storage_key, created_at
            FROM studio_uploads
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            user_id,
            safe_limit,
        )
        config = await resolve_streaming_storage_config(self._pool)
        storage = StorageService.from_config(config) if config.configured else None
        items: list[dict[str, Any]] = []
        for row in rows:
            url = ""
            if storage is not None:
                try:
                    url = await storage.get_signed_get_url(str(row["storage_key"]))
                except Exception:
                    logger.exception("Could not sign studio upload %s", row["id"])
            items.append(self._studio_upload_payload(row, url))
        return {"items": items}

    async def create_studio_upload(
        self,
        user_id: UUID,
        *,
        filename: str,
        content_type: str,
        data: bytes,
        duration_seconds: float | None = None,
    ) -> dict[str, Any]:
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        if not data:
            raise ValidationError("The uploaded audio file is empty.")
        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ExternalServiceError(
                "Studio uploads are not configured.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        safe_ext = {
            "audio/mpeg": "mp3",
            "audio/mp3": "mp3",
            "audio/wav": "wav",
            "audio/x-wav": "wav",
            "audio/webm": "webm",
            "audio/ogg": "ogg",
            "audio/mp4": "m4a",
            "audio/x-m4a": "m4a",
        }.get(str(content_type or "").split(";")[0].strip().lower(), "audio")
        upload_id = uuid4()
        key = f"studio/uploads/{user_id}/{upload_id}.{safe_ext}"
        try:
            storage = StorageService.from_config(config)
            await storage.upload_bytes(
                key=key,
                data=data,
                content_type=content_type or "application/octet-stream",
            )
            url = await storage.get_signed_get_url(key)
        except Exception as exc:
            logger.exception("Studio upload failed for user %s", user_id)
            raise ExternalServiceError(
                "Could not store the uploaded audio.",
                is_retryable=True,
                details={"provider": "storage"},
            ) from exc
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_uploads
                (id, user_id, storage_key, filename, content_type, size_bytes, duration_seconds)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING *
            """,
            upload_id,
            user_id,
            key,
            filename[:240] or f"upload.{safe_ext}",
            content_type or "application/octet-stream",
            len(data),
            duration_seconds,
        )
        return self._studio_upload_payload(row, url)

    async def get_studio_upload(self, user_id: UUID, upload_id: UUID) -> dict[str, Any]:
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        row = await self._pool.fetchrow(
            "SELECT * FROM studio_uploads WHERE id = $1 AND user_id = $2",
            upload_id,
            user_id,
        )
        if row is None:
            raise NotFoundError(
                "Studio upload not found.",
                details={"upload_id": str(upload_id)},
            )
        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ExternalServiceError(
                "Studio uploads are not configured.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        url = await StorageService.from_config(config).get_signed_get_url(
            str(row["storage_key"])
        )
        return self._studio_upload_payload(row, url)

    @staticmethod
    def _extract_provider_persona_id(value: Any) -> str | None:
        if isinstance(value, dict):
            for key in ("persona_id", "personaId", "voice_id", "voiceId", "id"):
                candidate = value.get(key)
                if isinstance(candidate, (str, int)) and str(candidate).strip():
                    return str(candidate).strip()
            for item in value.values():
                found = WebMusicService._extract_provider_persona_id(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = WebMusicService._extract_provider_persona_id(item)
                if found:
                    return found
        return None

    def _studio_persona_payload(self, row: Any) -> dict[str, Any]:
        result = row["result_json"] if hasattr(row, "get") else row["result_json"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:
                result = None
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "styles": row["styles"],
            "description": row["description"],
            "source_task_id": str(row["source_task_id"]) if row["source_task_id"] else None,
            "source_clip_id": row["source_clip_id"],
            "provider_persona_id": row["provider_persona_id"],
            "status": str(row["status"]),
            "musicapi_job_id": row["musicapi_job_id"],
            "error_message": row["error_message"],
            "result": result,
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }

    async def _refresh_studio_persona(self, row: Any) -> Any:
        from platform_api.config import get_settings

        status = str(row["status"] or "").lower()
        job_id = str(row["musicapi_job_id"] or "").strip()
        if status in ("complete", "error", "failed") or not job_id:
            return row
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            return row
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(
                    f"{base}/internal/studio/jobs/{job_id}",
                    headers={"x-internal-token": token},
                )
                response.raise_for_status()
                payload = response.json()
        except Exception:
            return row
        next_status = str(payload.get("status") or status).lower()
        result = payload.get("result")
        provider_id = self._extract_provider_persona_id(result)
        error = payload.get("error")
        return await self._pool.fetchrow(
            """
            UPDATE studio_personas
            SET status=$2,
                provider_persona_id=COALESCE($3, provider_persona_id),
                result_json=$4::jsonb,
                error_message=$5,
                updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            row["id"],
            next_status,
            provider_id,
            json.dumps(result) if result is not None else None,
            str(error) if error else None,
        )

    async def create_studio_persona(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        name: str,
        styles: str = "",
        description: str = "",
        vocal_start_s: float | None = None,
        vocal_end_s: float | None = None,
        variant: str = "ok",
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        clean_name = str(name or "").strip()[:80]
        if not clean_name:
            raise ValidationError("name is required.", details={"field": "name"})
        provider_clip_id = await self._studio_source_clip(
            user_id, task_id, variant=variant
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        row = await self._pool.fetchrow(
            """
            INSERT INTO studio_personas
                (user_id, name, styles, description, source_task_id, source_clip_id, status)
            VALUES ($1, $2, $3, $4, $5, $6, 'queued')
            RETURNING *
            """,
            user_id,
            clean_name,
            str(styles or "").strip() or None,
            str(description or "").strip() or None,
            task_id,
            provider_clip_id,
        )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        body: dict[str, Any] = {
            "clip_id": provider_clip_id,
            "name": clean_name,
            "styles": str(styles or "").strip(),
            "description": str(description or "").strip(),
        }
        if vocal_start_s is not None:
            body["vocal_start_s"] = max(0.0, float(vocal_start_s))
        if vocal_end_s is not None:
            body["vocal_end_s"] = max(0.0, float(vocal_end_s))
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    f"{base}/internal/studio/persona",
                    headers={"x-internal-token": token},
                    json=body,
                )
                if response.status_code >= 400:
                    detail = "Studio persona request failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    await self._pool.execute(
                        "UPDATE studio_personas SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                        row["id"],
                        detail,
                    )
                    raise ExternalServiceError(
                        detail,
                        is_retryable=False,
                        details={"provider": "musicapi", "operation": "persona"},
                    )
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_personas SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                row["id"],
                str(exc),
            )
            raise ExternalServiceError(
                "Could not reach the Studio persona service.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": "persona"},
            ) from exc
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_personas
            SET musicapi_job_id=$2, status=$3, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            row["id"],
            str(payload.get("job_id") or "") or None,
            str(payload.get("status") or "queued").lower(),
        )
        return self._studio_persona_payload(updated)

    @staticmethod
    def _saved_lyrics_payload(row: Any) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "content": str(row["content"]),
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }

    async def list_saved_lyrics(self, user_id: UUID, *, limit: int = 50) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 100))
        rows = await self._pool.fetch(
            """
            SELECT id, title, content, created_at, updated_at
            FROM studio_lyrics
            WHERE user_id = $1
            ORDER BY updated_at DESC
            LIMIT $2
            """,
            user_id,
            safe_limit,
        )
        return {"items": [self._saved_lyrics_payload(row) for row in rows]}

    async def save_saved_lyrics(
        self,
        user_id: UUID,
        *,
        title: str,
        content: str,
        lyrics_id: UUID | None = None,
    ) -> dict[str, Any]:
        clean_content = str(content or "").strip()
        if not clean_content:
            raise ValidationError("Lyrics are empty.", details={"field": "content"})
        if len(clean_content) > 5000:
            clean_content = clean_content[:5000]
        first_line = next(
            (line.strip() for line in clean_content.splitlines() if line.strip()),
            "Untitled lyrics",
        )
        clean_title = str(title or "").strip()[:120] or first_line[:120]
        if lyrics_id is None:
            row = await self._pool.fetchrow(
                """
                INSERT INTO studio_lyrics (user_id, title, content)
                VALUES ($1, $2, $3)
                RETURNING id, title, content, created_at, updated_at
                """,
                user_id,
                clean_title,
                clean_content,
            )
        else:
            row = await self._pool.fetchrow(
                """
                UPDATE studio_lyrics
                SET title = $3, content = $4, updated_at = NOW()
                WHERE id = $1 AND user_id = $2
                RETURNING id, title, content, created_at, updated_at
                """,
                lyrics_id,
                user_id,
                clean_title,
                clean_content,
            )
            if row is None:
                # The draft may have been deleted in another tab. Never lose
                # the user's current lyrics: save a fresh draft instead.
                row = await self._pool.fetchrow(
                    """
                    INSERT INTO studio_lyrics (user_id, title, content)
                    VALUES ($1, $2, $3)
                    RETURNING id, title, content, created_at, updated_at
                    """,
                    user_id,
                    clean_title,
                    clean_content,
                )
        return self._saved_lyrics_payload(row)

    async def delete_saved_lyrics(self, user_id: UUID, lyrics_id: UUID) -> None:
        row = await self._pool.fetchrow(
            """
            DELETE FROM studio_lyrics
            WHERE id = $1 AND user_id = $2
            RETURNING id
            """,
            lyrics_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Saved lyrics not found.", details={"id": str(lyrics_id)})

    async def list_studio_personas(self, user_id: UUID) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            """
            SELECT * FROM studio_personas
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT 100
            """,
            user_id,
        )
        refreshed: list[Any] = []
        for row in rows:
            try:
                refreshed.append(await self._refresh_studio_persona(row))
            except Exception:
                logger.exception("Studio persona refresh failed for %s", row["id"])
                refreshed.append(row)
        return [self._studio_persona_payload(row) for row in refreshed]

    async def get_studio_lyrics(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        provider_clip_id = await self._studio_source_clip(
            user_id, task_id, variant=variant
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.get(
                    f"{base}/internal/studio/lyrics/{provider_clip_id}",
                    headers={"x-internal-token": token},
                )
                if response.status_code >= 400:
                    detail = "Studio lyrics request failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    raise ExternalServiceError(
                        detail,
                        is_retryable=False,
                        details={"provider": "musicapi", "operation": "lyrics"},
                    )
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(
                "Could not load Studio lyrics.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": "lyrics"},
            ) from exc
        return {
            "clip_id": str(payload.get("clip_id") or provider_clip_id),
            "lyrics": str(payload.get("lyrics") or ""),
            "aligned_words": payload.get("aligned_words") or [],
        }

    async def request_studio_remaster(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        model: str | None = None,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if model:
            body["model"] = model
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="remaster",
            variant=variant,
            mode="remaster",
            project_id=project_id,
            internal_path="/internal/studio/remaster",
            internal_body=body,
            label="remaster",
        )

    async def request_studio_cover_image(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        prompt: str,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if not str(prompt or "").strip():
            raise ValidationError("prompt is required.", details={"field": "prompt"})
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="cover_image",
            variant=variant,
            mode="cover_image",
            project_id=project_id,
            internal_path="/internal/studio/cover-image",
            internal_body={"prompt": prompt.strip()},
            label="cover image",
        )

    async def request_studio_mashup(
        self,
        user_id: UUID,
        task_ids: list[UUID],
        *,
        variants: list[str],
        prompt: str = "",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if len(task_ids) < 2:
            raise ValidationError("Select at least two clips for a mashup.")
        if len(variants) != len(task_ids):
            raise ValidationError("A variant is required for each mashup clip.")
        primary_variant = variants[0]
        primary_clip_id = await self._studio_source_clip(
            user_id, task_ids[0], variant=primary_variant
        )
        clip_ids = [primary_clip_id]
        for index, task_id in enumerate(task_ids[1:], start=1):
            variant = variants[index]
            if variant not in ("ok", "alt"):
                raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
            row = await self._pool.fetchrow(
                "SELECT status, audio_id_ok, audio_id_alt FROM suno_tasks WHERE id = $1 AND user_id = $2",
                task_id,
                user_id,
            )
            if row is None:
                raise NotFoundError("Generation not found.", details={"task_id": str(task_id)})
            if str(row["status"] or "").lower() != "success":
                raise ValidationError("A mashup clip is not ready yet.")
            clip_id = str(
                row["audio_id_ok" if variant == "ok" else "audio_id_alt"] or ""
            ).strip()
            if not clip_id:
                raise ValidationError("A mashup clip has no provider clip id.")
            clip_ids.append(clip_id)
        return await self._request_studio_clip_operation(
            user_id,
            task_ids[0],
            operation_type="mashup",
            variant=primary_variant,
            mode="mashup",
            project_id=project_id,
            internal_path="/internal/studio/mashup",
            internal_body={"clip_ids": clip_ids, "prompt": prompt.strip()},
            label="mashup",
        )

    async def get_studio_readiness(self) -> dict[str, Any]:
        from platform_api.config import get_settings
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        settings = get_settings()
        required_tables = [
            "studio_projects",
            "studio_operations",
            "studio_uploads",
            "studio_personas",
            "studio_project_shares",
            "studio_project_comments",
            "studio_project_versions",
        ]
        table_rows = await self._pool.fetch(
            """
            SELECT tablename FROM pg_tables
            WHERE schemaname = 'public' AND tablename = ANY($1::text[])
            """,
            required_tables,
        )
        present_tables = {str(row["tablename"]) for row in table_rows}
        missing_tables = [
            table for table in required_tables if table not in present_tables
        ]
        pricing_rows = await self._pool.fetch(
            """
            SELECT operation_type FROM credit_pricing
            WHERE ai_service = 'suno'
              AND operation_type = ANY($1::text[])
            """,
            ["studio_edit", "studio_stems_2", "studio_stems_12"],
        )
        present_pricing = {str(row["operation_type"]) for row in pricing_rows}
        missing_pricing = [
            operation
            for operation in ("studio_edit", "studio_stems_2", "studio_stems_12")
            if operation not in present_pricing
        ]
        storage_configured = False
        storage_error: str | None = None
        try:
            storage_config = await resolve_streaming_storage_config(self._pool)
            storage_configured = bool(storage_config.configured)
            # Presence of a bucket and keys is not evidence they work: a
            # truncated or wrong-scoped B2 key still reported storage: true
            # while every upload failed. Probe with a real authenticated call.
            if storage_configured:
                from platform_api.services.storage_service import StorageService

                try:
                    await StorageService.from_config(storage_config).probe()
                except Exception as exc:
                    storage_configured = False
                    storage_error = f"storage_probe_failed: {exc}"
        except Exception as exc:
            storage_error = str(exc)
        internal_token = bool(str(settings.studio_internal_token or "").strip())
        suno_api_base_url = bool(str(settings.suno_api_base_url or "").strip())
        # Suno refuses to call back to a local/private host, so generation is
        # dead without a publicly reachable callback base. A non-empty value is
        # not enough: `http://127.0.0.1:8100` is exactly as broken as unset, so
        # reject local and private hosts instead of reporting them as ready.
        suno_callback_base_url = _callback_base_is_public(
            str(getattr(settings, "suno_callback_base_url", "") or "")
        )
        musicapi_ok = False
        musicapi_accounts = 0
        musicapi_active_accounts = 0
        musicapi_error: str | None = None
        if internal_token and suno_api_base_url:
            base = str(settings.suno_api_base_url).rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.get(
                        f"{base}/internal/studio/health",
                        headers={
                            "x-internal-token": str(
                                settings.studio_internal_token
                            ).strip()
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    musicapi_ok = bool(payload.get("ok"))
                    musicapi_accounts = int(payload.get("accounts") or 0)
                    # Older musicapi builds omit it; fall back to pool size so
                    # this stays compatible, but prefer the live count.
                    active = payload.get("active_accounts")
                    musicapi_active_accounts = (
                        int(active) if active is not None else musicapi_accounts
                    )
            except Exception as exc:
                musicapi_error = str(exc)
        checks = {
            "tables": not missing_tables,
            "pricing": not missing_pricing,
            "storage": storage_configured,
            "internal_token": internal_token,
            "suno_api_base_url": suno_api_base_url,
            "suno_callback_base_url": suno_callback_base_url,
            "musicapi": musicapi_ok,
            "musicapi_accounts": musicapi_active_accounts > 0,
        }
        return {
            "ready": all(checks.values()),
            "checks": checks,
            "missing_tables": missing_tables,
            "missing_pricing": missing_pricing,
            "storage_error": storage_error,
            "musicapi_accounts": musicapi_active_accounts,
            "musicapi_pool_size": musicapi_accounts,
            "musicapi_error": musicapi_error,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def studio_operation_pricing(self, user_id: UUID) -> dict[str, int]:
        bridge = self._web_music_charge_bridge()
        pricing: dict[str, int] = {}
        for key, op in (
            ("edit", "studio_edit"),
            ("stems_2", "studio_stems_2"),
            ("stems_12", "studio_stems_12"),
        ):
            _op, amount, _quote = await bridge.quote_credits(user_id, op)
            pricing[key] = int(amount)
        return pricing

    def _studio_operation_payload(self, row: Any) -> dict[str, Any]:
        result = row["result_json"] if hasattr(row, "get") else row["result_json"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:
                result = None
        return {
            "id": str(row["id"]),
            "project_id": str(row["project_id"]) if row["project_id"] else None,
            "task_id": str(row["task_id"]) if row["task_id"] else None,
            "variant": str(row["variant"]),
            "provider_clip_id": str(row["provider_clip_id"]),
            "operation_type": str(row["operation_type"]),
            "mode": str(row["mode"]),
            "status": str(row["status"]),
            "musicapi_job_id": str(row["musicapi_job_id"]) if row["musicapi_job_id"] else None,
            "result": result,
            "credits_charged": int(row["credits_charged"] or 0),
            "error_message": row["error_message"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }

    @staticmethod
    def _studio_charge_op(operation_type: str, mode: str) -> str:
        if operation_type == "stems":
            return "studio_stems_12" if mode in ("stems", "advanced") else "studio_stems_2"
        return "studio_edit"

    async def _refund_studio_operation(self, user_id: UUID, operation_id: UUID) -> None:
        from platform_api.services.v3.web_music_charge import WebMusicCharge

        row = await self._pool.fetchrow(
            "SELECT * FROM studio_operations WHERE id = $1 AND user_id = $2",
            operation_id,
            user_id,
        )
        if row is None or row["refunded_at"] is not None:
            return
        amount = int(row["credits_charged"] or 0)
        path = str(row["charge_path"] or "").strip()
        if amount <= 0 or not path or path == "included":
            return
        charge = WebMusicCharge(
            path=path,  # type: ignore[arg-type]
            op=str(row["charge_op"] or self._studio_charge_op(str(row["operation_type"]), str(row["mode"]))),
            amount_credits=amount,
            ref_id=str(row["charge_ref"] or row["id"]),
        )
        await self._web_music_charge_bridge().refund(user_id, charge)
        await self._pool.execute(
            "UPDATE studio_operations SET refunded_at=now(), updated_at=now() WHERE id=$1",
            operation_id,
        )

    async def _studio_source_clip(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> str:
        if variant not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        row = await self._pool.fetchrow(
            """
            SELECT id, status, audio_id_ok, audio_id_alt
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2
            """,
            task_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Generation not found.", details={"task_id": str(task_id)})
        if str(row["status"] or "").lower() != "success":
            raise ValidationError(
                "The clip is not ready for Studio edits yet.",
                details={"field": "status"},
            )
        provider_clip_id = str(
            row["audio_id_ok" if variant == "ok" else "audio_id_alt"] or ""
        ).strip()
        if not provider_clip_id:
            raise ValidationError(
                "The selected clip has no provider clip id.",
                details={"field": "variant"},
            )
        return provider_clip_id

    async def _request_studio_clip_operation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        operation_type: str,
        variant: str,
        mode: str,
        project_id: UUID | None,
        internal_path: str,
        internal_body: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        provider_clip_id = await self._studio_source_clip(
            user_id, task_id, variant=variant
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        op = await self._pool.fetchrow(
            """
            INSERT INTO studio_operations
                (user_id, project_id, task_id, variant, provider_clip_id, operation_type, mode, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued')
            RETURNING *
            """,
            user_id,
            project_id,
            task_id,
            variant,
            provider_clip_id,
            operation_type,
            mode,
        )
        charge_op = self._studio_charge_op(operation_type, mode)
        try:
            charge = await self._web_music_charge_bridge().charge(
                user_id,
                charge_op,
                ref_id=str(op["id"]),
            )
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            raise
        op = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET credits_charged=$2, charge_path=$3, charge_op=$4, charge_ref=$5, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            int(charge.amount_credits or 0),
            str(charge.path),
            charge_op,
            str(charge.ref_id or op["id"]),
        )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        body = {**internal_body, "clip_id": provider_clip_id}
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    f"{base}{internal_path}",
                    headers={"x-internal-token": token},
                    json=body,
                )
                if response.status_code >= 400:
                    detail = f"Studio {label} request failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    await self._pool.execute(
                        "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                        op["id"],
                        detail,
                    )
                    try:
                        await self._refund_studio_operation(user_id, op["id"])
                    except Exception:
                        logger.exception("Studio operation refund failed for %s", op["id"])
                    raise ExternalServiceError(
                        detail,
                        is_retryable=False,
                        details={"provider": "musicapi", "operation": operation_type},
                    )
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            try:
                await self._refund_studio_operation(user_id, op["id"])
            except Exception:
                logger.exception("Studio operation refund failed for %s", op["id"])
            raise ExternalServiceError(
                f"Could not reach the Studio {label} service.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": operation_type},
            ) from exc
        job_id = str(payload.get("job_id") or "")
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET musicapi_job_id=$2, status=$3, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            job_id or None,
            str(payload.get("status") or "queued").lower(),
        )
        try:
            await self._materialize_studio_operation_song(user_id, updated)
        except Exception:
            logger.exception("Studio operation song row failed for %s", updated["id"])
        return self._studio_operation_payload(updated)

    async def _materialize_studio_operation_song(
        self, user_id: UUID, operation: Any
    ) -> None:
        """Show a requested studio edit as a pending song in the workspace.

        Suno creates the song row immediately (so the feed shows it while it
        renders) and fills in the audio when the job finishes. ``request_hash``
        is the idempotency key that links the row back to its operation.
        """
        operation_type = str(_row_value(operation, "operation_type") or "").strip().lower()
        if operation_type not in _STUDIO_SONG_OPERATION_TYPES:
            return
        source_task_id = _row_value(operation, "task_id")
        if source_task_id is None:
            return
        source = await self._pool.fetchrow(
            """
            SELECT title, lyrics, style, model, instrumental, workspace_id,
                   image_url_ok, persona_id, negative_tags, vocal_gender
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            source_task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if source is None:
            return
        base_title = str(source["title"] or "").strip() or "Untitled"
        suffix = _STUDIO_SONG_TITLE_SUFFIX.get(operation_type)
        title = f"{base_title} ({suffix})" if suffix else base_title
        await self._pool.execute(
            """
            INSERT INTO suno_tasks (
                user_id, request_hash, model, title, lyrics, style, instrumental,
                status, source, workspace_id, image_url_ok, persona_id,
                negative_tags, vocal_gender, purged_variants, created_at, updated_at
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7,
                $8, $9, $10, $11, $12,
                $13, $14, ARRAY['alt'], NOW(), NOW()
            )
            ON CONFLICT (user_id, request_hash) DO NOTHING
            """,
            user_id,
            _studio_song_request_hash(operation["id"]),
            str(source["model"] or "").strip() or "chirp-v3-5",
            title[:200],
            source["lyrics"],
            source["style"],
            bool(source["instrumental"]),
            TaskStatus.PENDING.value,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            source["workspace_id"],
            source["image_url_ok"],
            source["persona_id"],
            source["negative_tags"],
            source["vocal_gender"],
        )

    async def _sync_studio_operation_song(
        self,
        user_id: UUID,
        operation: Any,
        *,
        status: str,
        result: Any,
        error: str | None,
        _retried: bool = False,
    ) -> None:
        """Write a finished studio edit back onto its feed row."""
        operation_type = str(_row_value(operation, "operation_type") or "").strip().lower()
        if operation_type not in _STUDIO_SONG_OPERATION_TYPES:
            return
        request_hash = _studio_song_request_hash(operation["id"])
        status_key = str(status or "").strip().lower()
        if status_key in ("complete", "completed", "success"):
            clips = result.get("clips") if isinstance(result, dict) else None
            clip = clips[0] if isinstance(clips, list) and clips else None
            if not isinstance(clip, dict):
                return
            audio_url = _clip_field(clip, "audioUrl", "audio_url")
            image_url = _clip_field(clip, "imageUrl", "image_url", "cover_url")
            duration = _clip_field(clip, "duration", "duration_seconds")
            if not isinstance(duration, (int, float)):
                # Clip payloads carry the length inside metadata.duration.
                metadata = clip.get("metadata")
                if isinstance(metadata, dict):
                    candidate = metadata.get("duration")
                    if isinstance(candidate, (int, float)):
                        duration = candidate
            clip_title = _clip_field(clip, "title")
            provider_clip_id = _clip_field(clip, "id", "clip_id")
            row = await self._pool.fetchrow(
                """
                UPDATE suno_tasks
                SET status = $3,
                    audio_url_ok = COALESCE($4, audio_url_ok),
                    image_url_ok = COALESCE($5, image_url_ok),
                    duration_ok = COALESCE($6::double precision, duration_ok),
                    title_ok = COALESCE($7, title_ok),
                    external_task_id = COALESCE($8, external_task_id),
                    error_message = NULL,
                    updated_at = now()
                WHERE user_id = $1 AND request_hash = $2
                RETURNING id
                """,
                user_id,
                request_hash,
                TaskStatus.SUCCESS.value,
                str(audio_url) if audio_url else None,
                str(image_url) if image_url else None,
                float(duration) if isinstance(duration, (int, float)) else None,
                str(clip_title) if clip_title else None,
                str(provider_clip_id) if provider_clip_id else None,
            )
            if row is not None and audio_url:
                # Pull the finished audio into B2 so the clip becomes playable
                # (the feed only marks a clip ready once it is stored).
                try:
                    self._upload_service.schedule_web_music_b2_backfill(
                        suno_task_id=row["id"], variant="ok"
                    )
                except Exception:
                    logger.exception(
                        "Studio song B2 backfill scheduling failed for %s", operation["id"]
                    )
            elif row is None and not _retried:
                # Operation created before feed rows existed (or by the sweeper
                # after a restart): create the row, then apply the result once.
                try:
                    await self._materialize_studio_operation_song(user_id, operation)
                except Exception:
                    logger.exception(
                        "Studio song row backfill failed for %s", operation["id"]
                    )
                await self._sync_studio_operation_song(
                    user_id,
                    operation,
                    status=status,
                    result=result,
                    error=error,
                    _retried=True,
                )
            return
        if status_key in ("error", "failed", "cancelled"):
            await self._pool.execute(
                """
                UPDATE suno_tasks
                SET status = $3, error_message = $4, updated_at = now()
                WHERE user_id = $1 AND request_hash = $2
                """,
                user_id,
                request_hash,
                TaskStatus.FAILED.value,
                str(error or "The studio edit failed.")[:2000],
            )

    async def _request_studio_upload_operation(
        self,
        user_id: UUID,
        upload_id: UUID,
        *,
        operation_type: str,
        mode: str,
        project_id: UUID | None,
        internal_path: str,
        internal_body: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        from platform_api.config import get_settings
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        upload = await self._pool.fetchrow(
            "SELECT * FROM studio_uploads WHERE id = $1 AND user_id = $2",
            upload_id,
            user_id,
        )
        if upload is None:
            raise NotFoundError(
                "Studio upload not found.",
                details={"upload_id": str(upload_id)},
            )
        storage_config = await resolve_streaming_storage_config(self._pool)
        if not storage_config.configured:
            raise ExternalServiceError(
                "Studio uploads are not configured for Suno operations.",
                is_retryable=False,
                details={"reason": "storage_not_configured"},
            )
        audio_url = await StorageService.from_config(storage_config).get_signed_get_url(
            str(upload["storage_key"])
        )
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        op = await self._pool.fetchrow(
            """
            INSERT INTO studio_operations
                (user_id, project_id, task_id, variant, provider_clip_id, operation_type, mode, status)
            VALUES ($1, $2, $3, 'upload', $4, $5, $6, 'queued')
            RETURNING *
            """,
            user_id,
            project_id,
            upload_id,
            str(upload_id),
            operation_type,
            mode,
        )
        charge_op = "studio_edit"
        try:
            charge = await self._web_music_charge_bridge().charge(
                user_id,
                charge_op,
                ref_id=str(op["id"]),
            )
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            raise
        op = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET credits_charged=$2, charge_path=$3, charge_op=$4, charge_ref=$5, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            int(charge.amount_credits or 0),
            str(charge.path),
            charge_op,
            str(charge.ref_id or op["id"]),
        )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        body = {**internal_body, "audio_url": audio_url}
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    f"{base}{internal_path}",
                    headers={"x-internal-token": token},
                    json=body,
                )
                if response.status_code >= 400:
                    detail = f"Studio {label} request failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    await self._pool.execute(
                        "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                        op["id"],
                        detail,
                    )
                    try:
                        await self._refund_studio_operation(user_id, op["id"])
                    except Exception:
                        logger.exception("Studio operation refund failed for %s", op["id"])
                    raise ExternalServiceError(
                        detail,
                        is_retryable=False,
                        details={"provider": "musicapi", "operation": operation_type},
                    )
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            try:
                await self._refund_studio_operation(user_id, op["id"])
            except Exception:
                logger.exception("Studio operation refund failed for %s", op["id"])
            raise ExternalServiceError(
                f"Could not reach the Studio {label} service.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": operation_type},
            ) from exc
        job_id = str(payload.get("job_id") or "")
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET musicapi_job_id=$2, status=$3, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            job_id or None,
            str(payload.get("status") or "queued").lower(),
        )
        return self._studio_operation_payload(updated)

    async def request_studio_upload_extend(
        self,
        user_id: UUID,
        upload_id: UUID,
        *,
        prompt: str = "",
        continue_at: float | None = None,
        title: str = "",
        tags: str = "",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "prompt": prompt.strip(),
            "title": title.strip(),
            "tags": tags.strip(),
        }
        if continue_at is not None:
            body["continue_at"] = max(0.0, float(continue_at))
        return await self._request_studio_upload_operation(
            user_id,
            upload_id,
            operation_type="upload_extend",
            mode="extend",
            project_id=project_id,
            internal_path="/internal/studio/upload-extend",
            internal_body=body,
            label="upload extend",
        )

    async def request_studio_upload_cover(
        self,
        user_id: UUID,
        upload_id: UUID,
        *,
        prompt: str = "",
        cover_start_s: float | None = None,
        cover_end_s: float | None = None,
        title: str = "",
        tags: str = "",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "prompt": prompt.strip(),
            "title": title.strip(),
            "tags": tags.strip(),
        }
        if cover_start_s is not None:
            body["cover_start_s"] = max(0.0, float(cover_start_s))
        if cover_end_s is not None:
            body["cover_end_s"] = max(0.0, float(cover_end_s))
        return await self._request_studio_upload_operation(
            user_id,
            upload_id,
            operation_type="upload_cover",
            mode="cover",
            project_id=project_id,
            internal_path="/internal/studio/upload-cover",
            internal_body=body,
            label="upload cover",
        )

    async def request_studio_stems(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        mode: str = "vocal",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if mode not in ("vocal", "stems", "advanced"):
            raise ValidationError(
                "mode must be vocal, stems or advanced.",
                details={"field": "mode"},
            )
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="stems",
            variant=variant,
            mode=mode,
            project_id=project_id,
            internal_path="/internal/studio/stems",
            internal_body={"mode": mode},
            label="stems",
        )

    async def request_studio_midi(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="midi",
            variant=variant,
            mode="midi",
            project_id=project_id,
            internal_path="/internal/studio/midi",
            internal_body={},
            label="MIDI",
        )

    async def request_studio_extend(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        continue_at: float | None = None,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if continue_at is not None:
            body["continue_at"] = float(continue_at)
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="extend",
            variant=variant,
            mode="extend",
            project_id=project_id,
            internal_path="/internal/studio/extend",
            internal_body=body,
            label="extend",
        )

    async def request_studio_cover(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        prompt: str = "",
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="cover",
            variant=variant,
            mode="cover",
            project_id=project_id,
            internal_path="/internal/studio/cover",
            internal_body={"prompt": prompt.strip()},
            label="cover",
        )

    async def request_studio_add_vocals(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        prompt: str,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if not str(prompt or "").strip():
            raise ValidationError("prompt is required.", details={"field": "prompt"})
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="add_vocals",
            variant=variant,
            mode="add_vocals",
            project_id=project_id,
            internal_path="/internal/studio/add-vocals",
            internal_body={"prompt": prompt.strip()},
            label="add vocals",
        )

    async def request_studio_add_instrumental(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        prompt: str,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if not str(prompt or "").strip():
            raise ValidationError("prompt is required.", details={"field": "prompt"})
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="add_instrumental",
            variant=variant,
            mode="add_instrumental",
            project_id=project_id,
            internal_path="/internal/studio/add-instrumental",
            internal_body={"prompt": prompt.strip()},
            label="add instrumental",
        )

    async def request_studio_replace_section(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        start_s: float,
        end_s: float,
        lyrics: str,
        prompt: str = "",
        model: str | None = None,
        persona_id: str | None = None,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        if not str(lyrics or "").strip():
            raise ValidationError("lyrics is required.", details={"field": "lyrics"})
        if end_s <= start_s or start_s < 0:
            raise ValidationError(
                "end_s must be greater than start_s.",
                details={"field": "end_s"},
            )
        body: dict[str, Any] = {
            "start_s": float(start_s),
            "end_s": float(end_s),
            "lyrics": lyrics,
            "prompt": prompt.strip(),
        }
        if model:
            body["model"] = model
        if persona_id:
            persona = await self._pool.fetchrow(
                """
                SELECT id FROM studio_personas
                WHERE user_id = $1 AND provider_persona_id = $2 AND status = 'complete'
                """,
                user_id,
                str(persona_id),
            )
            if persona is None:
                raise ValidationError(
                    "The selected persona is not ready.",
                    details={"field": "persona_id"},
                )
            body["persona_id"] = str(persona_id)
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="replace_section",
            variant=variant,
            mode="replace_section",
            project_id=project_id,
            internal_path="/internal/studio/replace-section",
            internal_body=body,
            label="replace section",
        )

    async def create_studio_video(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str = "ok",
        aspect_ratio: str = "16:9",
        background_video_url: str | None = None,
        project_id: UUID | None = None,
    ) -> dict[str, Any]:
        clean_variant = str(variant or "ok").strip().lower()
        if clean_variant not in ("ok", "alt"):
            raise ValidationError(
                "variant must be ok or alt.",
                details={"field": "variant"},
            )
        clean_aspect = str(aspect_ratio or "16:9").strip()
        if clean_aspect not in ("16:9", "9:16", "1:1"):
            raise ValidationError(
                "aspect_ratio must be 16:9, 9:16 or 1:1.",
                details={"field": "aspect_ratio"},
            )
        clean_background = str(background_video_url or "").strip() or None
        if clean_background and not clean_background.lower().startswith(("http://", "https://")):
            raise ValidationError(
                "background_video_url must be an http(s) URL.",
                details={"field": "background_video_url"},
            )
        return await self._request_studio_clip_operation(
            user_id,
            task_id,
            operation_type="video",
            variant=clean_variant,
            mode="video",
            project_id=project_id,
            internal_path="/internal/studio/video",
            internal_body={
                "aspect_ratio": clean_aspect,
                **({"background_video_url": clean_background} if clean_background else {}),
            },
            label="video",
        )

    @staticmethod
    def _staff_pick_payload(row: Any) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "provider_clip_id": str(row["provider_clip_id"]),
            "title": str(row["title"]),
            "image_url": row["image_url"],
            "styles": row["styles"],
            "model": row["model"],
            "account_id": row["account_id"],
            "sort_order": int(row["sort_order"] or 0),
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }

    async def list_staff_picks(self, *, active_only: bool = True) -> dict[str, Any]:
        rows = await self._pool.fetch(
            f"""
            SELECT id, provider_clip_id, title, image_url, styles, model, account_id,
                   sort_order, is_active, created_at, updated_at
            FROM remix_staff_picks
            {"WHERE is_active = TRUE" if active_only else ""}
            ORDER BY sort_order ASC, created_at DESC
            """
        )
        return {"items": [self._staff_pick_payload(row) for row in rows]}

    async def _request_provider_clip_remix(
        self,
        user_id: UUID,
        provider_clip_id: str,
        *,
        prompt: str,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        from platform_api.config import get_settings

        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        op = await self._pool.fetchrow(
            """
            INSERT INTO studio_operations
                (user_id, project_id, task_id, variant, provider_clip_id, operation_type, mode, status)
            VALUES ($1, NULL, NULL, 'catalog', $2, 'remix', 'remix', 'queued')
            RETURNING *
            """,
            user_id,
            provider_clip_id,
        )
        charge_op = self._studio_charge_op("remix", "remix")
        try:
            charge = await self._web_music_charge_bridge().charge(
                user_id,
                charge_op,
                ref_id=str(op["id"]),
            )
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            raise
        op = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET credits_charged=$2, charge_path=$3, charge_op=$4, charge_ref=$5, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            int(charge.amount_credits or 0),
            str(charge.path),
            charge_op,
            str(charge.ref_id or op["id"]),
        )
        request_body: dict[str, Any] = {
            "clip_id": provider_clip_id,
            "prompt": prompt,
        }
        if account_id:
            request_body["account_id"] = account_id
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    f"{base}/internal/studio/cover",
                    headers={"x-internal-token": token},
                    json=request_body,
                )
                if response.status_code >= 400:
                    detail = "Remix request failed."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    await self._pool.execute(
                        "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                        op["id"],
                        detail,
                    )
                    try:
                        await self._refund_studio_operation(user_id, op["id"])
                    except Exception:
                        logger.exception("Studio operation refund failed for %s", op["id"])
                    raise ExternalServiceError(
                        detail,
                        is_retryable=False,
                        details={"provider": "musicapi", "operation": "remix"},
                    )
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            await self._pool.execute(
                "UPDATE studio_operations SET status='error', error_message=$2, updated_at=now() WHERE id=$1",
                op["id"],
                str(exc),
            )
            try:
                await self._refund_studio_operation(user_id, op["id"])
            except Exception:
                logger.exception("Studio operation refund failed for %s", op["id"])
            raise ExternalServiceError(
                "Could not reach the Studio remix service.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": "remix"},
            ) from exc
        job_id = str(payload.get("job_id") or "")
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET musicapi_job_id=$2, status=$3, updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            op["id"],
            job_id or None,
            str(payload.get("status") or "queued").lower(),
        )
        return self._studio_operation_payload(updated)

    async def request_staff_pick_remix(
        self,
        user_id: UUID,
        pick_id: UUID,
        *,
        prompt: str = "",
    ) -> dict[str, Any]:
        pick = await self._pool.fetchrow(
            """
            SELECT * FROM remix_staff_picks
            WHERE id = $1 AND is_active = TRUE
            """,
            pick_id,
        )
        if pick is None:
            raise NotFoundError("Staff pick not found.")
        return await self._request_provider_clip_remix(
            user_id,
            str(pick["provider_clip_id"]),
            prompt=str(prompt or "").strip() or str(pick["title"]),
            account_id=str(pick["account_id"] or "").strip() or None,
        )

    async def request_operation_clip_remix(
        self,
        user_id: UUID,
        operation_id: UUID,
        *,
        clip_id: str | None = None,
        prompt: str = "",
    ) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            "SELECT * FROM studio_operations WHERE id = $1 AND user_id = $2",
            operation_id,
            user_id,
        )
        if row is None:
            raise NotFoundError(
                "Studio operation not found.",
                details={"operation_id": str(operation_id)},
            )
        if str(row["status"] or "").lower() not in ("complete", "completed", "success"):
            raise ValidationError(
                "This audio result is not ready to remix yet.",
                details={"field": "status"},
            )
        result = row["result_json"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:
                result = None
        clips = result.get("clips") if isinstance(result, dict) else None
        if not isinstance(clips, list) or not clips:
            raise ValidationError(
                "This audio result has no provider clip to remix.",
                details={"field": "result"},
            )
        wanted = str(clip_id or "").strip()
        chosen: dict[str, Any] | None = None
        for clip in clips:
            if not isinstance(clip, dict):
                continue
            candidate = str(clip.get("id") or "").strip()
            if not candidate:
                continue
            if wanted and candidate != wanted:
                continue
            chosen = clip
            break
        if chosen is None:
            raise ValidationError(
                "The selected audio result clip was not found.",
                details={"field": "clip_id"},
            )
        provider_clip_id = str(chosen.get("id") or "").strip()
        title = str(chosen.get("title") or "Audio result").strip()
        return await self._request_provider_clip_remix(
            user_id,
            provider_clip_id,
            prompt=str(prompt or "").strip() or title,
        )

    async def delete_studio_operation(
        self,
        user_id: UUID,
        operation_id: UUID,
    ) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            "SELECT status FROM studio_operations WHERE id = $1 AND user_id = $2",
            operation_id,
            user_id,
        )
        if row is None:
            raise NotFoundError(
                "Studio operation not found.",
                details={"operation_id": str(operation_id)},
            )
        if str(row["status"] or "").lower() not in (
            "complete",
            "completed",
            "success",
            "error",
            "failed",
        ):
            raise ConflictError(
                "Wait for this audio result to finish before moving it to trash."
            )
        await self._pool.execute(
            "DELETE FROM studio_operations WHERE id = $1 AND user_id = $2",
            operation_id,
            user_id,
        )
        return {"ok": True}

    async def get_operation_clip_wav_url(self, user_id: UUID, clip_id: str) -> str:
        rows = await self._pool.fetch(
            """
            SELECT result_json FROM studio_operations
            WHERE user_id = $1 AND result_json IS NOT NULL
            ORDER BY created_at DESC
            LIMIT 50
            """,
            user_id,
        )
        found = False
        for row in rows:
            result = row["result_json"]
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except Exception:
                    continue
            clips = result.get("clips") if isinstance(result, dict) else None
            if not isinstance(clips, list):
                continue
            if any(
                isinstance(clip, dict)
                and str(clip.get("id") or "").strip() == clip_id
                for clip in clips
            ):
                found = True
                break
        if not found:
            raise NotFoundError("Audio result clip not found.", details={"clip_id": clip_id})

        from platform_api.config import get_settings

        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                response = await client.get(
                    f"{base}/internal/studio/clips/{clip_id}/wav",
                    headers={"x-internal-token": token},
                )
                if response.status_code >= 400:
                    detail = "WAV conversion is not ready yet."
                    try:
                        detail = str((response.json() or {}).get("error") or detail)
                    except Exception:
                        pass
                    raise ExternalServiceError(detail, is_retryable=True)
                payload = response.json()
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(
                "Could not reach the Studio WAV service.",
                is_retryable=True,
            ) from exc
        url = str(payload.get("url") or "").strip()
        if not url:
            raise ExternalServiceError(
                "The Studio WAV service did not return a download URL.",
                is_retryable=True,
            )
        return url

    async def get_studio_operation(self, user_id: UUID, operation_id: UUID) -> dict[str, Any]:
        from platform_api.config import get_settings

        row = await self._pool.fetchrow(
            "SELECT * FROM studio_operations WHERE id = $1 AND user_id = $2",
            operation_id,
            user_id,
        )
        if row is None:
            raise NotFoundError("Studio operation not found.", details={"operation_id": str(operation_id)})
        if str(row["status"]).lower() in ("complete", "error", "failed"):
            if str(row["status"]).lower() in ("error", "failed"):
                try:
                    await self._refund_studio_operation(user_id, operation_id)
                except Exception:
                    logger.exception("Studio operation refund failed for %s", operation_id)
                row = await self._pool.fetchrow(
                    "SELECT * FROM studio_operations WHERE id = $1 AND user_id = $2",
                    operation_id,
                    user_id,
                )
            else:
                # Self-heal: the process may have restarted between the job
                # finishing and the feed row being updated.
                stored = row["result_json"]
                if isinstance(stored, str):
                    try:
                        stored = json.loads(stored)
                    except Exception:
                        stored = None
                try:
                    await self._sync_studio_operation_song(
                        user_id,
                        row,
                        status=str(row["status"]),
                        result=stored,
                        error=None,
                    )
                except Exception:
                    logger.exception(
                        "Studio operation song sync failed for %s", operation_id
                    )
            return self._studio_operation_payload(row)
        job_id = str(row["musicapi_job_id"] or "").strip()
        if not job_id:
            return self._studio_operation_payload(row)
        settings = get_settings()
        token = str(settings.studio_internal_token or "").strip()
        if not token:
            raise ExternalServiceError(
                "Studio operations are not configured.",
                is_retryable=False,
                details={"reason": "studio_internal_token_missing"},
            )
        base = str(settings.suno_api_base_url or "").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.get(
                    f"{base}/internal/studio/jobs/{job_id}",
                    headers={"x-internal-token": token},
                )
                response.raise_for_status()
                payload = response.json()
        except Exception as exc:
            raise ExternalServiceError(
                "Could not poll the Studio operation.",
                is_retryable=True,
                details={"provider": "musicapi", "operation": str(row["operation_type"])},
            ) from exc
        status = str(payload.get("status") or row["status"]).lower()
        result = payload.get("result")
        error = payload.get("error")
        updated = await self._pool.fetchrow(
            """
            UPDATE studio_operations
            SET status=$2,
                result_json=$3::jsonb,
                error_message=$4,
                updated_at=now()
            WHERE id=$1 RETURNING *
            """,
            operation_id,
            status,
            json.dumps(result) if result is not None else None,
            str(error) if error else None,
        )
        if status in ("error", "failed"):
            try:
                await self._refund_studio_operation(user_id, operation_id)
            except Exception:
                logger.exception("Studio operation refund failed for %s", operation_id)
        try:
            await self._sync_studio_operation_song(
                user_id,
                updated,
                status=status,
                result=result,
                error=str(error) if error else None,
            )
        except Exception:
            logger.exception("Studio operation song sync failed for %s", operation_id)
        return self._studio_operation_payload(updated)

    async def sweep_studio_operations(
        self,
        *,
        older_than_seconds: int = 20,
        limit: int = 10,
        max_age_seconds: int = 21600,
    ) -> int:
        """Poll operations nobody is watching.

        A cover started from the feed only advances while a client polls it, so
        closing the tab used to leave the new song pending forever. The startup
        loop calls this to keep those rows moving. Rows older than
        ``max_age_seconds`` are left alone so a dead job is not polled forever.
        """
        rows = await self._pool.fetch(
            """
            SELECT id, user_id
            FROM studio_operations
            WHERE status IN ('queued', 'pending', 'running', 'processing')
              AND musicapi_job_id IS NOT NULL
              AND updated_at < now() - make_interval(secs => $1)
              AND updated_at > now() - make_interval(secs => $3)
            ORDER BY updated_at ASC
            LIMIT $2
            """,
            max(1, int(older_than_seconds)),
            max(1, int(limit)),
            max(60, int(max_age_seconds)),
        )
        swept = 0
        for row in rows:
            try:
                await self.get_studio_operation(row["user_id"], row["id"])
                swept += 1
            except Exception:
                logger.warning(
                    "Studio operation sweep failed for %s", row["id"], exc_info=True
                )
        return swept

    async def list_studio_operations(
        self,
        user_id: UUID,
        *,
        limit: int = 20,
        operation_type: str | None = None,
    ) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 50))
        rows = await self._pool.fetch(
            """
            SELECT * FROM studio_operations
            WHERE user_id = $1
              AND status IN ('complete', 'success', 'completed')
              AND result_json IS NOT NULL
              AND ($3::text IS NULL OR operation_type = $3)
            ORDER BY created_at DESC
            LIMIT $2
            """,
            user_id,
            safe_limit,
            operation_type or None,
        )
        return {"items": [self._studio_operation_payload(row) for row in rows]}

    async def list_studio_stems(self, user_id: UUID, *, limit: int = 100) -> dict[str, Any]:
        """Flatten completed stem operations into one typed stem list (G12/B-004).

        A stem operation's provider result is a clip list; the library wants one row per
        stem, not one row per job, so project each clip with its group name.
        """
        safe_limit = max(1, min(int(limit), 200))
        rows = await self._pool.fetch(
            """
            SELECT id, task_id, result_json, created_at FROM studio_operations
            WHERE user_id = $1
              AND operation_type = 'stems'
              AND status IN ('complete', 'success', 'completed')
              AND result_json IS NOT NULL
            ORDER BY created_at DESC
            LIMIT $2
            """,
            user_id,
            safe_limit,
        )
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            result = row["result_json"]
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except (TypeError, ValueError):
                    continue
            if not isinstance(result, dict):
                continue
            clips = result.get("clips")
            if not isinstance(clips, list):
                continue
            for clip in clips:
                if not isinstance(clip, dict):
                    continue
                clip_id = str(clip.get("id") or "").strip()
                if not clip_id or clip_id in seen:
                    continue
                audio = (
                    clip.get("audio_url")
                    or clip.get("durable_url")
                    or clip.get("stream_audio_url")
                )
                if not audio:
                    continue
                seen.add(clip_id)
                metadata = clip.get("metadata") if isinstance(clip.get("metadata"), dict) else {}
                items.append(
                    {
                        "clip_id": clip_id,
                        "operation_id": str(row["id"]),
                        "task_id": str(row["task_id"]),
                        "title": str(clip.get("title") or "Stem"),
                        "stem_type": str(metadata.get("stem_type_group_name") or ""),
                        "audio_url": str(audio),
                        "image_url": clip.get("image_url") or clip.get("imageUrl"),
                        "duration_seconds": clip.get("duration"),
                        "created_at": row["created_at"].isoformat()
                        if row["created_at"] is not None
                        else None,
                    }
                )
        return {"items": items}

    async def radio_station(
        self, user_id: UUID, task_id: UUID, *, limit: int = 20
    ) -> dict[str, Any]:
        """Suno's "Song Radio": the seed plus songs that sound like it."""
        seed = await self._pool.fetchrow(
            """
            SELECT * FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if seed is None:
            raise NotFoundError("Generation not found.", details={"task_id": str(task_id)})
        rows = await self._pool.fetch(
            """
            SELECT * FROM suno_tasks
            WHERE user_id = $1 AND source = $2 AND id <> $3
              AND status = 'success'
              AND cardinality(trashed_variants) + cardinality(purged_variants) < 2
            ORDER BY created_at DESC
            LIMIT 200
            """,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            task_id,
        )
        seed_tokens = _style_tokens(seed["style"])
        seed_model = str(seed["model"] or "")
        seed_workspace = str(seed["workspace_id"] or "")

        def rank(row: Any) -> float:
            tokens = _style_tokens(row["style"])
            overlap = (
                len(tokens & seed_tokens) / len(seed_tokens) if seed_tokens else 0.0
            )
            if seed_model and str(row["model"] or "") == seed_model:
                overlap += 0.25
            if seed_workspace and str(row["workspace_id"] or "") == seed_workspace:
                overlap += 0.1
            return overlap

        ranked = sorted(rows, key=rank, reverse=True)
        safe_limit = max(1, min(int(limit), 50))
        station = ranked[:safe_limit]
        seed_payload = await self._task_payload(seed, user_id)
        items = [await self._task_payload(row, user_id) for row in station]
        return {"seed": seed_payload, "items": items}

    async def list_generations(
        self,
        user_id: UUID,
        *,
        limit: int = 40,
        offset: int = 0,
        workspace_id: UUID | None = None,
        trashed: bool = False,
    ) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 100))
        safe_offset = max(0, int(offset))
        resolved_workspace_id = await self._resolve_workspace_id(user_id, workspace_id)
        trash_filter = (
            "cardinality(trashed_variants) > 0"
            if trashed
            else "cardinality(trashed_variants) + cardinality(purged_variants) < 2"
        )
        # A failed song is a receipt, not a library item: keep it long enough to
        # read the reason (and retry it), then age it out of the list instead of
        # letting failures pile up forever.
        aged_out = "NOT (lower(status) = 'failed' AND updated_at < now() - interval '7 days')"
        total = int(
            await self._pool.fetchval(
                f"""
                SELECT COUNT(*)::int FROM suno_tasks
                WHERE user_id = $1 AND source = $2 AND workspace_id = $3
                  AND {trash_filter} AND {aged_out}
                """,
                user_id,
                SUNO_TASK_SOURCE_WEB_MUSIC,
                resolved_workspace_id,
            )
            or 0
        )
        rows = await self._pool.fetch(
            f"""
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight, weirdness_constraint, audio_weight,
                   b2_storage_key_ok, b2_storage_key_alt, workspace_id,
                   image_url_ok, image_url_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt,
                   trashed_variants, purged_variants, lyrics_brief
            FROM suno_tasks
            WHERE user_id = $1 AND source = $2 AND workspace_id = $3
              AND {trash_filter} AND {aged_out}
            ORDER BY created_at DESC
            LIMIT $4 OFFSET $5
            """,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            resolved_workspace_id,
            safe_limit,
            safe_offset,
        )
        return {
            "items": [await self._task_payload(row, user_id) for row in rows],
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    async def unlock_preview(self, user_id: UUID, task_id: UUID) -> dict[str, Any]:
        """Replace a 60-second preview with its full-length private master.

        Only available after a credit-pack purchase (or on a paid plan). The
        full MP3 was stored encrypted under a private key at ingest and is never
        referenced by playback/download until this method publishes it.
        """
        row = await self._pool.fetchrow(
            """
            SELECT id, title, status, model, instrumental, is_preview,
                   external_task_id, audio_url_ok, audio_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   b2_full_wav_storage_key_ok, b2_full_wav_storage_key_alt,
                   content_key_id_ok, content_key_id_alt,
                   duration_ok, duration_alt, created_at
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        if not bool(row["is_preview"]):
            return await self.get_generation(user_id, task_id)
        if str(row["status"] or "").upper() != "SUCCESS":
            raise ValidationError("This song is still generating.")
        if not await self._web_music_charge_bridge().premium_unlocked(user_id):
            raise QuotaExceededError(
                "Buy a credit pack to unlock this full-length track.",
                details={
                    "code": "preview_unlock_requires_pack",
                    "requires_upgrade": True,
                },
            )

        from platform_api.services.audio_package_service import AudioPackageService
        from platform_api.services.streaming_config_service import resolve_streaming_storage_config
        from platform_api.services.storage_service import StorageService

        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise ValidationError("Media storage is not configured.")
        storage = StorageService.from_config(config)
        packager = AudioPackageService(self._pool)

        for variant in ("ok", "alt"):
            await self._publish_full_variant(
                row,
                user_id=user_id,
                task_id=task_id,
                variant=variant,
                storage=storage,
                packager=packager,
            )

        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET is_preview = FALSE,
                preview_seconds = NULL,
                b2_full_storage_key_ok = NULL,
                b2_full_storage_key_alt = NULL,
                b2_full_wav_storage_key_ok = NULL,
                b2_full_wav_storage_key_alt = NULL,
                updated_at = NOW()
            WHERE id = $1
            """,
            task_id,
        )
        return await self.get_generation(user_id, task_id)

    async def _decrypt_private_master(self, blob: bytes, key_id: Any) -> bytes:
        from platform_api.services.audio_package_service import AudioPackageService
        from platform_api.services.audio_packager import looks_like_camxora_audio

        if not blob or not looks_like_camxora_audio(blob):
            return blob
        if not key_id:
            raise ValueError("private master has no content key")
        wrapped = await self._pool.fetchval(
            "SELECT wrapped_key FROM content_keys WHERE id = $1",
            key_id,
        )
        if not wrapped:
            raise ValueError("private master content key is missing")
        return AudioPackageService(self._pool)._decrypt_with_wrapped(blob, bytes(wrapped))

    async def _publish_full_variant(
        self,
        row: Any,
        *,
        user_id: UUID,
        task_id: UUID,
        variant: str,
        storage: Any,
        packager: Any,
    ) -> None:
        from platform_api.services.audio_packager import GCM_MIME, looks_like_camxora_audio
        from platform_api.services.mp3_duration_header import ensure_mp3_duration_header_async
        from platform_api.services.web_music_storage_keys import web_music_object_key

        old_key_id = _row_value(row, f"content_key_id_{variant}")
        full_key = str(_row_value(row, f"b2_full_storage_key_{variant}") or "").strip()
        plaintext: bytes | None = None

        if full_key:
            try:
                blob = await storage.download_bytes(key=full_key)
                if blob:
                    plaintext = await self._decrypt_private_master(blob, old_key_id)
            except Exception as exc:
                logger.warning(
                    "Private full master unavailable task=%s variant=%s: %s",
                    task_id,
                    variant,
                    exc,
                )

        if not plaintext:
            # Storage fallback: re-fetch the full clip from Suno by task id.
            refreshed = None
            external_id = str(row["external_task_id"] or "").strip()
            if external_id:
                try:
                    refreshed = await refresh_suno_task_download_urls(
                        external_id,
                        poll_status=self._poll_suno_task_status,
                    )
                except Exception as exc:
                    logger.warning(
                        "Full-track URL refresh failed task=%s variant=%s: %s",
                        task_id,
                        variant,
                        exc,
                    )
            candidates = variant_url_candidates(
                variant=variant,
                stored_ok=str(row["audio_url_ok"] or ""),
                stored_alt=str(row["audio_url_alt"] or ""),
                refreshed=refreshed,
                include_other_variant=False,
            )
            if not candidates:
                # Older previews were created before private masters existed and
                # their stored URLs were nulled at ingest. Try the recovery
                # endpoint (re-signs provider-side audio) before giving up.
                if external_id:
                    try:
                        recovered = await recover_suno_task_download_urls(
                            self._pool, external_id
                        )
                        audio_id = str(_row_value(row, f"audio_id_{variant}") or "").strip()
                        recovered_url = recovered.get(audio_id) if audio_id else None
                        if not recovered_url and len(recovered) == 1:
                            recovered_url = next(iter(recovered.values()))
                        if recovered_url:
                            candidates = [recovered_url]
                    except Exception as exc:
                        logger.warning(
                            "Full-track recovery failed task=%s variant=%s: %s",
                            task_id,
                            variant,
                            exc,
                        )
            if not candidates:
                raise ValidationError(
                    "This preview was created before full-track storage was enabled. "
                    "Generate a new version to get the full-length song.",
                )
            plaintext = await download_suno_mp3_bytes(
                candidates[0], fallback_urls=candidates[1:]
            )

        plaintext = await ensure_mp3_duration_header_async(plaintext)
        served_key = web_music_object_key(user_id, task_id, variant, "mp3")
        await storage.upload_bytes(key=served_key, data=plaintext, content_type="audio/mpeg")

        # Force a fresh package: the old chunks/HLS were built from the preview.
        await self._pool.execute(
            f"""
            UPDATE suno_tasks
            SET b2_storage_key_{variant} = $2,
                b2_uploaded_at_{variant} = NOW(),
                package_status_{variant} = 'none',
                packaged_storage_key_{variant} = NULL,
                packaged_storage_key_{variant}_b = NULL,
                stream_ready_{variant} = TRUE,
                updated_at = NOW()
            WHERE id = $1
            """,
            task_id,
            served_key,
        )
        await packager.package_plaintext(
            plaintext,
            subject_type="suno_task",
            subject_id=task_id,
            variant=variant,
            base_key=served_key.rsplit(".mp3", 1)[0],
            storage=storage,
            null_suno_urls=True,
            source_key=served_key,
        )

        # WAV is a cache, not the source of truth. Publish it from the private
        # master when present; otherwise the existing WAV path rebuilds it from
        # Suno on first download.
        full_wav_key = str(
            _row_value(row, f"b2_full_wav_storage_key_{variant}") or ""
        ).strip()
        if not full_wav_key:
            return
        try:
            wav_blob = await storage.download_bytes(key=full_wav_key)
            if not wav_blob:
                return
            wav_plain = await self._decrypt_private_master(wav_blob, old_key_id)
            wav_encrypted = await packager.encrypt_suno_export(
                wav_plain,
                subject_id=task_id,
                variant=variant,
            )
            wav_key = web_music_object_key(user_id, task_id, variant, "wav")
            await storage.upload_bytes(
                key=wav_key,
                data=wav_encrypted,
                content_type=(
                    GCM_MIME if looks_like_camxora_audio(wav_encrypted) else "audio/wav"
                ),
            )
            await self._pool.execute(
                f"""
                UPDATE suno_tasks
                SET b2_wav_storage_key_{variant} = $2,
                    b2_wav_uploaded_at_{variant} = NOW(),
                    updated_at = NOW()
                WHERE id = $1
                """,
                task_id,
                wav_key,
            )
        except Exception as exc:
            logger.warning(
                "Full WAV publish failed task=%s variant=%s: %s",
                task_id,
                variant,
                exc,
            )

    async def get_generation(self, user_id: UUID, task_id: UUID) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight,
                   weirdness_constraint, audio_weight, image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt,
                   trashed_variants, purged_variants, workspace_id
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        row = await self._refresh_pending_from_suno(row)
        row = await self._ensure_cover_urls(row)
        row = await self._ensure_durations(row)
        row = await self._ensure_stream_ready(row)
        self._schedule_ingest_if_unready(row)
        payload = await self._task_payload(row, user_id)
        # The refresh helpers rebuild `row` from narrower SELECTs, so read the
        # trash state from the source row and always return it.
        state = await self._pool.fetchrow(
            "SELECT trashed_variants, purged_variants, workspace_id FROM suno_tasks WHERE id = $1",
            task_id,
        )
        payload["trashed_variants"] = list((state or {}).get("trashed_variants") or [])
        payload["purged_variants"] = list((state or {}).get("purged_variants") or [])
        payload["workspace_id"] = (
            str(state["workspace_id"])
            if state and state.get("workspace_id")
            else None
        )
        return payload

    async def update_generation_title(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        title: str | None = None,
        lyrics: str | None = None,
        workspace_id: UUID | None = None,
        variant: str | None = None,
    ) -> dict[str, Any]:
        """Suno's Edit ▸ Song Details plus Manage ▸ Move to Workspace."""
        variant_key = str(variant or "").strip().lower()
        assignments: list[str] = []
        params: list[Any] = []
        if title is not None:
            cleaned = " ".join(str(title or "").split()).strip()
            if not cleaned:
                raise ValidationError("Title is required.", details={"field": "title"})
            column = (
                "title_ok"
                if variant_key == "ok"
                else "title_alt"
                if variant_key == "alt"
                else "title"
            )
            params.append(cleaned[:200])
            assignments.append(f"{column} = ${len(params)}")
        if lyrics is not None:
            params.append(str(lyrics))
            assignments.append(f"lyrics = ${len(params)}")
        if workspace_id is not None:
            owned = await self._pool.fetchval(
                "SELECT 1 FROM web_music_workspaces WHERE id = $1 AND user_id = $2",
                workspace_id,
                user_id,
            )
            if not owned:
                raise NotFoundError(
                    "Workspace not found.", details={"workspace_id": str(workspace_id)}
                )
            params.append(workspace_id)
            assignments.append(f"workspace_id = ${len(params)}")
        if not assignments:
            raise ValidationError(
                "Nothing to update.", details={"field": "title"}
            )
        id_index = len(params) + 1
        updated = await self._pool.fetchrow(
            f"""
            UPDATE suno_tasks
            SET {", ".join(assignments)}, updated_at = NOW()
            WHERE id = ${id_index} AND user_id = ${id_index + 1} AND source = ${id_index + 2}
            RETURNING id
            """,
            *params,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if updated is None:
            raise NotFoundError("Generation not found.")
        return await self.get_generation(user_id, task_id)

    async def _purge_generation_objects(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str | None = None,
    ) -> None:
        """Permanently remove one generation's objects (and all versions) from B2.

        Hard-deleting the row used to leave the MP3, WAV, encrypted original,
        packages and HLS segments in the bucket forever: an object delete only
        writes a delete marker, and non-current versions live until the bucket's
        lifecycle rule expires them. "Delete forever" must actually delete.
        Best-effort: storage trouble must not block removing the row.
        """
        from platform_api.services.storage_service import StorageService
        from platform_api.services.streaming_config_service import (
            resolve_streaming_storage_config,
        )

        try:
            config = await resolve_streaming_storage_config(self._pool)
            if not config.configured:
                logger.warning(
                    "B2 purge skipped for task=%s: storage is not configured", task_id
                )
                return
            prefix = f"web-music/{user_id}/{task_id}/"
            clean_variant = str(variant or "")

            def _matches_variant(key: str) -> bool:
                tail = key[len(prefix):]
                # Files live directly under the task dir (ok.mp3, ok.cxa,
                # ok.cxa.hls/seg000.ts, ok.b.cxa, ...), so the variant prefix
                # covers every artifact for that version.
                return tail.startswith(f"{clean_variant}.")

            counts = await StorageService.from_config(config).delete_versions_under(
                prefix,
                match=_matches_variant if variant in {"ok", "alt"} else None,
            )
            logger.info(
                "Purged B2 objects for web-music task=%s variant=%s: %s",
                task_id,
                variant or "all",
                counts,
            )
        except Exception:
            logger.warning(
                "B2 purge failed for web-music task=%s variant=%s",
                task_id,
                variant or "all",
                exc_info=True,
            )

    async def delete_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str | None = None,
        permanent: bool = False,
    ) -> None:
        """Move one version (or both) of a song to Trash.

        ``variant`` is ``ok`` (Version 1), ``alt`` (Version 2) or ``None`` for
        the whole song. ``permanent`` deletes the row for good — used by
        "Delete forever" / "Empty trash". In-flight generations are refused so
        an active Suno job is not orphaned mid-flight.
        """
        clean_variant = str(variant or "").strip().lower() or None
        if clean_variant is not None and clean_variant not in ("ok", "alt"):
            raise ValidationError(
                "variant must be ok or alt.",
                details={"field": "variant"},
            )
        row = await self._pool.fetchrow(
            """
            SELECT id, status FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        if normalize_suno_status(row["status"]) in SUNO_PENDING_STATUSES:
            raise ValidationError(
                "This song is still generating. Wait until it finishes or fails before deleting it.",
                details={"status": str(row["status"] or "")},
            )
        if permanent:
            if clean_variant is None:
                await self._purge_generation_objects(user_id, task_id)
                await self._pool.execute(
                    """
                    DELETE FROM suno_tasks
                    WHERE id = $1 AND user_id = $2 AND source = $3
                    """,
                    task_id,
                    user_id,
                    SUNO_TASK_SOURCE_WEB_MUSIC,
                )
                return
            # Purge one version: hide it, clear it from Trash, keep the sibling.
            await self._purge_generation_objects(user_id, task_id, variant=clean_variant)
            purged = await self._pool.fetchval(
                """
                UPDATE suno_tasks
                SET purged_variants = ARRAY(
                        SELECT DISTINCT v
                        FROM unnest(purged_variants || ARRAY[$4::text]) AS v
                    ),
                    trashed_variants = ARRAY(
                        SELECT v FROM unnest(trashed_variants) AS v WHERE v <> $4
                    ),
                    updated_at = NOW()
                WHERE id = $1 AND user_id = $2 AND source = $3
                RETURNING purged_variants
                """,
                task_id,
                user_id,
                SUNO_TASK_SOURCE_WEB_MUSIC,
                clean_variant,
            )
            if purged is not None and len(list(purged)) >= 2:
                # Both versions are gone: drop whatever else sits under the task
                # (the sibling's objects, SRT, leftover partial uploads).
                await self._purge_generation_objects(user_id, task_id)
                await self._pool.execute(
                    """
                    DELETE FROM suno_tasks
                    WHERE id = $1 AND user_id = $2 AND source = $3
                    """,
                    task_id,
                    user_id,
                    SUNO_TASK_SOURCE_WEB_MUSIC,
                )
            return
        targets = [clean_variant] if clean_variant else ["ok", "alt"]
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET trashed_variants = ARRAY(
                    SELECT DISTINCT v
                    FROM unnest(trashed_variants || $4::text[]) AS v
                ),
                updated_at = NOW()
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            targets,
        )

    async def restore_generation(
        self, user_id: UUID, task_id: UUID, *, variant: str | None = None
    ) -> None:
        """Bring one version (or the whole song) back from Trash."""
        clean_variant = str(variant or "").strip().lower() or None
        if clean_variant is not None and clean_variant not in ("ok", "alt"):
            raise ValidationError(
                "variant must be ok or alt.",
                details={"field": "variant"},
            )
        row = await self._pool.fetchrow(
            """
            SELECT id FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
              AND cardinality(trashed_variants) > 0
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found in Trash.")
        targets = [clean_variant] if clean_variant else ["ok", "alt"]
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET trashed_variants = ARRAY(
                    SELECT v FROM unnest(trashed_variants) AS v
                    WHERE NOT (v = ANY($4::text[]))
                ),
                updated_at = NOW()
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            targets,
        )

    async def set_trash(
        self,
        user_id: UUID,
        clip_ids: list[str],
        *,
        trashed: bool,
    ) -> int:
        """Batch trash/restore, mirroring Suno's `POST /api/gen/trash`.

        Each clip id is ``taskId:variant`` (`ok` = Version 1, `alt` = 2).
        Invalid entries are skipped rather than failing the whole batch.
        """
        updated = 0
        for raw in clip_ids:
            task_text, _, variant_text = str(raw).partition(":")
            variant = variant_text.strip().lower()
            if variant not in ("ok", "alt"):
                continue
            try:
                task_id = UUID(task_text.strip())
            except ValueError:
                continue
            if trashed:
                await self._pool.execute(
                    """
                    UPDATE suno_tasks
                    SET trashed_variants = ARRAY(
                            SELECT DISTINCT v
                            FROM unnest(trashed_variants || ARRAY[$4::text]) AS v
                        ),
                        updated_at = NOW()
                    WHERE id = $1 AND user_id = $2 AND source = $3
                    """,
                    task_id,
                    user_id,
                    SUNO_TASK_SOURCE_WEB_MUSIC,
                    variant,
                )
            else:
                await self._pool.execute(
                    """
                    UPDATE suno_tasks
                    SET trashed_variants = ARRAY(
                            SELECT v FROM unnest(trashed_variants) AS v
                            WHERE v <> $4
                        ),
                        updated_at = NOW()
                    WHERE id = $1 AND user_id = $2 AND source = $3
                    """,
                    task_id,
                    user_id,
                    SUNO_TASK_SOURCE_WEB_MUSIC,
                    variant,
                )
            updated += 1
        return updated

    async def empty_trash(self, user_id: UUID) -> int:
        """Permanently delete songs whose versions are both in Trash."""
        rows = await self._pool.fetch(
            """
            DELETE FROM suno_tasks
            WHERE user_id = $1 AND source = $2
              AND cardinality(trashed_variants) >= 2
            RETURNING id
            """,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        for row in rows:
            await self._purge_generation_objects(user_id, row["id"])
        return len(rows)

    async def _poll_pending_coalesced(self, external_task_id: str):
        """Poll the provider at most once per task per window, process-wide.

        Returns the poll result, or ``None`` when this request should serve the
        cached row (another request is polling, or the provider is slow). The
        read path must never block a browser poll for the full multi-key scan.
        """
        key = str(external_task_id or "").strip()
        if not key:
            return None
        now = time.monotonic()
        cached = _pending_poll_results.get(key)
        if cached is not None and now - cached[0] < _PENDING_POLL_TTL_SECONDS:
            return cached[1]
        if key in _pending_poll_inflight:
            return None
        _pending_poll_inflight.add(key)
        try:
            result = await asyncio.wait_for(
                self._poll_suno_task_status(key),
                timeout=_PENDING_POLL_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.info(
                "Web music Suno poll timed out for %s; serving cached row.", key
            )
            return None
        except Exception as exc:
            logger.warning("Web music Suno poll failed for %s: %s", key, exc)
            return None
        finally:
            _pending_poll_inflight.discard(key)
        _pending_poll_results[key] = (time.monotonic(), result)
        if len(_pending_poll_results) > _PENDING_POLL_CACHE_MAX:
            cutoff = time.monotonic() - 3600.0
            for stale_key in [
                cached_key
                for cached_key, (at, _value) in _pending_poll_results.items()
                if at < cutoff
            ]:
                _pending_poll_results.pop(stale_key, None)
        return result

    async def _poll_suno_task_status(self, external_task_id: str):
        """Poll record-info across the pool's keys.

        record-info is scoped to the account that created the task, so with a
        multi-account pool a single round-robin key gets 403 for tasks it does
        not own. `poll_suno_generate_with_pool` iterates every active key until
        the owner answers, without disabling the non-owner keys.
        """
        from platform_api.services.suno_audio_resolver import poll_suno_generate_with_pool

        return await poll_suno_generate_with_pool(self._pool, external_task_id)

    async def _refresh_pending_from_suno(self, row: Any) -> Any:
        """If the callback has not landed yet, poll the provider's record-info."""
        status = str(_row_value(row, "status") or "").strip().lower()
        if status not in {"pending", "running"}:
            return row
        external_id = str(_row_value(row, "external_task_id") or "").strip()
        if not external_id:
            return row
        polled = await self._poll_pending_coalesced(external_id)
        if polled is None:
            return row
        if polled.state == "success":
            urls = urls_from_generate_poll(polled)
            await self._pool.execute(
                """
                UPDATE suno_tasks
                SET status = $2,
                    audio_url_ok = COALESCE(NULLIF(BTRIM($3), ''), audio_url_ok),
                    audio_url_alt = COALESCE(NULLIF(BTRIM($4), ''), audio_url_alt),
                    audio_id_ok = COALESCE(NULLIF(BTRIM($5), ''), audio_id_ok),
                    audio_id_alt = COALESCE(NULLIF(BTRIM($6), ''), audio_id_alt),
                    image_url_ok = COALESCE(NULLIF(BTRIM($7), ''), image_url_ok),
                    image_url_alt = COALESCE(NULLIF(BTRIM($8), ''), image_url_alt),
                    duration_ok = COALESCE($9::double precision, duration_ok),
                    duration_alt = COALESCE($10::double precision, duration_alt),
                    title_ok = COALESCE(NULLIF(BTRIM($11), ''), title_ok),
                    title_alt = COALESCE(NULLIF(BTRIM($12), ''), title_alt),
                    title = CASE
                        WHEN COALESCE(title, '') IN ('', 'Untitled')
                        THEN COALESCE(NULLIF(BTRIM($11), ''), title)
                        ELSE title
                    END,
                    lyrics = CASE
                        WHEN COALESCE(BTRIM(lyrics), '') = '' THEN $13
                        ELSE lyrics
                    END,
                    updated_at = NOW()
                WHERE id = $1
                """,
                row["id"],
                TaskStatus.SUCCESS.value,
                urls.audio_url_ok,
                urls.audio_url_alt,
                urls.audio_id_ok,
                urls.audio_id_alt,
                urls.image_url_ok,
                urls.image_url_alt,
                urls.duration_ok,
                urls.duration_alt,
                urls.title_ok,
                urls.title_alt,
                urls.lyrics or "",
            )
            try:
                self._upload_service.schedule_web_music_b2_backfill(
                    suno_task_id=UUID(str(row["id"])),
                )
            except Exception as exc:
                logger.warning(
                    "Web music B2 pre-upload schedule failed task=%s: %s",
                    row["id"],
                    exc,
                )
        elif polled.state == "failed":
            await self._pool.execute(
                """
                UPDATE suno_tasks
                SET status = $2,
                    error_message = COALESCE(NULLIF(BTRIM($3), ''), error_message),
                    updated_at = NOW()
                WHERE id = $1
                """,
                row["id"],
                TaskStatus.FAILED.value,
                polled.error or "Suno generation failed.",
            )
        else:
            return row
        refreshed = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight,
                   weirdness_constraint, audio_weight, image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt,
                   trashed_variants, purged_variants
            FROM suno_tasks
            WHERE id = $1
            """,
            row["id"],
        )
        return refreshed or row

    async def _ensure_cover_urls(self, row: Any) -> Any:
        """Backfill Suno cover art when audio is ready but no image URL is stored.

        Do NOT refresh an existing URL: this runs on every ``GET /generations/{id}``
        and the Create page polls each open song, so re-polling Suno here turned a
        cheap read into a Suno request per tick and drove the API into OOM
        territory. A dead URL is handled client-side (CoverImage falls back).
        """
        status = str(_row_value(row, "status") or "").strip().lower()
        if status != "success":
            return row
        if str(_row_value(row, "image_url_ok") or "").strip() or str(
            _row_value(row, "image_url_alt") or ""
        ).strip():
            return row
        external_id = str(_row_value(row, "external_task_id") or "").strip()
        if not external_id:
            return row
        polled = await self._poll_pending_coalesced(external_id)
        if polled is None:
            return row
        if polled.state != "success":
            return row
        urls = urls_from_generate_poll(polled)
        if not urls.image_url_ok and not urls.image_url_alt:
            return row
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET image_url_ok = COALESCE(NULLIF(BTRIM($2), ''), image_url_ok),
                image_url_alt = COALESCE(NULLIF(BTRIM($3), ''), image_url_alt),
                updated_at = NOW()
            WHERE id = $1
            """,
            row["id"],
            urls.image_url_ok,
            urls.image_url_alt,
        )
        refreshed = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight,
                   weirdness_constraint, audio_weight, image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt
            FROM suno_tasks
            WHERE id = $1
            """,
            row["id"],
        )
        return refreshed or row

    async def _ensure_durations(self, row: Any) -> Any:
        """Backfill Suno clip durations so the Create list does not wait on audio metadata."""
        status = str(_row_value(row, "status") or "").strip().lower()
        if status != "success":
            return row
        ok_ready = bool(_row_value(row, "audio_url_ok") or _row_value(row, "b2_storage_key_ok"))
        alt_ready = bool(_row_value(row, "audio_url_alt") or _row_value(row, "b2_storage_key_alt"))
        need_ok = ok_ready and _row_value(row, "duration_ok") is None
        need_alt = alt_ready and _row_value(row, "duration_alt") is None
        if not need_ok and not need_alt:
            return row
        external_id = str(_row_value(row, "external_task_id") or "").strip()
        if not external_id:
            return row
        polled = await self._poll_pending_coalesced(external_id)
        if polled is None:
            return row
        if polled.state != "success":
            return row
        urls = urls_from_generate_poll(polled)
        if urls.duration_ok is None and urls.duration_alt is None:
            return row
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET duration_ok = COALESCE($2::double precision, duration_ok),
                duration_alt = COALESCE($3::double precision, duration_alt),
                updated_at = NOW()
            WHERE id = $1
            """,
            row["id"],
            urls.duration_ok,
            urls.duration_alt,
        )
        refreshed = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight,
                   weirdness_constraint, audio_weight, image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt
            FROM suno_tasks
            WHERE id = $1
            """,
            row["id"],
        )
        return refreshed or row

    async def _ensure_stream_ready(self, row: Any) -> Any:
        """Mark a clip Ready only when our B2 object exists (plaintext leftover or packaged)."""
        status = str(_row_value(row, "status") or "").strip().lower()
        if status != "success":
            return row
        try:
            task_id = row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"]))
        except (KeyError, TypeError, ValueError):
            return row

        variants = (
            ("ok", "stream_ready_ok", "b2_storage_key_ok", "package_status_ok", "packaged_storage_key_ok"),
            ("alt", "stream_ready_alt", "b2_storage_key_alt", "package_status_alt", "packaged_storage_key_alt"),
        )
        marks: dict[str, bool] = {}
        for _variant, ready_col, b2_col, pkg_col, packaged_col in variants:
            if bool(_row_value(row, ready_col)):
                continue
            if str(_row_value(row, pkg_col) or "") == "ready" or _row_value(row, packaged_col):
                marks[ready_col] = True
                continue
            if _usable_web_music_b2_key(_row_value(row, b2_col), task_id):
                marks[ready_col] = True
        if not marks:
            return row
        await self._pool.execute(
            """
            UPDATE suno_tasks
            SET stream_ready_ok = COALESCE($2, stream_ready_ok),
                stream_ready_alt = COALESCE($3, stream_ready_alt),
                updated_at = NOW()
            WHERE id = $1
            """,
            task_id,
            True if marks.get("stream_ready_ok") else None,
            True if marks.get("stream_ready_alt") else None,
        )
        refreshed = await self._pool.fetchrow(
            """
            SELECT id, title, lyrics, style, model, instrumental, status,
                   audio_url_ok, audio_url_alt, error_message, created_at, updated_at,
                   external_task_id, negative_tags, vocal_gender, style_weight,
                   weirdness_constraint, audio_weight, image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt, duration_ok, duration_alt,
                   audio_id_ok, audio_id_alt, title_ok, title_alt, stream_ready_ok, stream_ready_alt,
                   is_preview, preview_seconds,
                   b2_full_storage_key_ok, b2_full_storage_key_alt,
                   encrypted_original_key_ok, encrypted_original_key_alt,
                   package_status_ok, package_status_alt,
                   content_key_id_ok, content_key_id_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt
            FROM suno_tasks
            WHERE id = $1
            """,
            row["id"],
        )
        return refreshed or row

    async def _mint_owner_play_url(self, user_id: UUID, task_id: UUID, variant: str) -> str:
        del user_id
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in {"ok", "alt"}:
            variant_key = "ok"
        # Variant is in the path so the browser cannot reuse one media cache
        # entry across Version 1 / Version 2 (`?variant=` is not enough).
        return self._safe_client_play_url(
            canonical_api_path(f"web-music/generations/{task_id}/stream/{variant_key}")
        )

    async def _mint_public_play_url(self, task_id: UUID, variant: str) -> str:
        variant_key = str(variant or "ok").strip().lower()
        if self._redis is None:
            return self._safe_client_play_url(
                canonical_api_path(f"web-music/generations/{task_id}/stream/{variant_key}")
            )
        token = await create_play_token(
            self._redis,
            task_id=task_id,
            variant=variant_key,
            access="public",
        )
        return self._safe_client_play_url(play_url_for_token(token))

    @staticmethod
    def _safe_client_play_url(url: str) -> str:
        text = str(url or "").strip()
        return text if is_camxora_audio_proxy_url(text) else ""

    async def proxy_playback(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
        range_header: str | None,
    ) -> Response:
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        row = await self._fetch_playable_task_row(user_id, task_id, variant_key)
        return await self._proxy_row(
            row,
            task_id=task_id,
            variant_key=variant_key,
            range_header=range_header,
        )

    async def proxy_playback_from_token(
        self,
        token: str,
        *,
        session_user_id: str | None = None,
        range_header: str | None = None,
    ) -> Response:
        if not session_user_id:
            raise ForbiddenError("Sign in to play music.")
        if self._redis is None:
            raise ValidationError("Playback tokens are not available.")
        resolved = await resolve_play_token(self._redis, token)
        if resolved is None:
            raise NotFoundError("Play link expired or invalid.")
        task_id = UUID(resolved["task_id"])
        variant_key = resolved["variant"]
        access = resolved["access"]
        if access == "owner":
            owner_id = resolved.get("user_id")
            if not session_user_id or not owner_id or session_user_id != owner_id:
                raise ForbiddenError("This play link is not valid for your session.")
        row = await self._fetch_playable_task_row(UUID(session_user_id), task_id, variant_key)
        return await self._proxy_row(
            row,
            task_id=task_id,
            variant_key=variant_key,
            range_header=range_header,
        )

    async def _proxy_row(
        self,
        row: Any,
        *,
        task_id: UUID,
        variant_key: str,
        range_header: str | None,
    ) -> Response:
        pkg = str(
            _row_value(
                row,
                "package_status_ok" if variant_key == "ok" else "package_status_alt",
            )
            or ""
        )
        if pkg == "ready":
            raise ValidationError(
                "This track requires the encrypted player.",
                details={"code": "encrypted_playback_required"},
            )
        origin = await self._origin_playback_url(row, task_id=task_id, variant_key=variant_key)
        if origin is None:
            data, _filename, content_type = await self._serve_mp3_row(
                row, task_id=task_id, variant_key=variant_key
            )
            return bounded_mp3_response(data, range_header, media_type=content_type)
        url, source = origin
        if is_initial_play_range(range_header):
            await self._increment_play_count(task_id, variant_key)
            if source == "suno":
                self._schedule_b2_backfill(task_id, variant_key)
        return await proxy_origin_audio(url, range_header=range_header)

    async def _origin_playback_url(
        self,
        row: Any,
        *,
        task_id: UUID,
        variant_key: str,
    ) -> tuple[str, Literal["b2", "suno"]] | None:
        """Server-side origin only. Never return this URL to the browser."""
        status = str(row["status"] or "").upper()
        if status != "SUCCESS":
            return None

        b2_key = _usable_web_music_b2_key(
            row["b2_storage_key_ok"] if variant_key == "ok" else row["b2_storage_key_alt"],
            task_id,
        )
        if b2_key:
            try:
                from platform_api.services.streaming_config_service import resolve_streaming_storage_config
                from platform_api.services.storage_service import StorageService

                config = await resolve_streaming_storage_config(self._pool)
                if config.configured:
                    storage = StorageService.from_config(config)
                    url = await storage.get_signed_get_url(str(b2_key))
                    if url:
                        return str(url), "b2"
            except Exception as exc:
                logger.warning(
                    "Signed B2 play URL failed task=%s variant=%s: %s",
                    task_id,
                    variant_key,
                    exc,
                )
        return None

    def _schedule_ingest_if_unready(self, row: Any) -> None:
        """Retry B2 ingest when SUCCESS already landed but Create is still Finishing."""
        status = str(_row_value(row, "status") or "").strip().lower()
        if status != "success":
            return
        try:
            task_id = row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"]))
        except (KeyError, TypeError, ValueError):
            return
        for variant in ("ok", "alt"):
            if _clip_is_playable(row, variant=variant, task_id=task_id):
                continue
            url_col = "audio_url_ok" if variant == "ok" else "audio_url_alt"
            if not str(_row_value(row, url_col) or "").strip():
                continue
            self._schedule_b2_backfill(task_id, variant)

    def _schedule_b2_backfill(self, task_id: UUID, variant: str) -> None:
        try:
            self._upload_service.schedule_web_music_b2_backfill(
                suno_task_id=task_id,
                variant=variant,
            )
        except Exception as exc:
            logger.warning("B2 backfill schedule failed task=%s variant=%s: %s", task_id, variant, exc)

    def _schedule_lrc_b2_upload(self, task_id: UUID, variant: str, lrc_text: str | None = None) -> None:
        try:
            self._upload_service.schedule_web_music_lrc_upload(
                suno_task_id=task_id,
                variant=variant,
                lrc_text=lrc_text,
            )
        except Exception as exc:
            logger.warning("LRC B2 upload schedule failed task=%s variant=%s: %s", task_id, variant, exc)

    async def _fetch_playable_task_row(
        self,
        user_id: UUID | None,
        task_id: UUID,
        variant_key: str,
    ) -> Any:
        if user_id is not None:
            row = await self._pool.fetchrow(
                """
                SELECT id, title, status, audio_url_ok, audio_url_alt, external_task_id,
                       b2_storage_key_ok, b2_storage_key_alt,
                       encrypted_original_key_ok, encrypted_original_key_alt,
                       package_status_ok, package_status_alt,
                       content_key_id_ok, content_key_id_alt,
                       packaged_storage_key_ok, packaged_storage_key_alt,
                       is_preview, preview_seconds
                FROM suno_tasks
                WHERE id = $1 AND user_id = $2 AND source = $3
                  AND NOT ($4 = ANY(trashed_variants))
                  AND NOT ($4 = ANY(purged_variants))
                """,
                task_id,
                user_id,
                SUNO_TASK_SOURCE_WEB_MUSIC,
                variant_key,
            )
            if row is not None:
                return row
        row = await self._pool.fetchrow(
            """
            SELECT t.id, t.title, t.status, t.audio_url_ok, t.audio_url_alt, t.external_task_id,
                   t.b2_storage_key_ok, t.b2_storage_key_alt,
                   t.encrypted_original_key_ok, t.encrypted_original_key_alt,
                   t.package_status_ok, t.package_status_alt,
                   t.content_key_id_ok, t.content_key_id_alt,
                   t.packaged_storage_key_ok, t.packaged_storage_key_alt,
                   t.is_preview, t.preview_seconds
            FROM suno_tasks t
            JOIN web_music_playlist_items i
              ON i.suno_task_id = t.id AND i.variant = $3
            JOIN web_music_playlists p
              ON p.id = i.playlist_id AND p.is_public = TRUE
            WHERE t.id = $1 AND t.source = $2
              AND NOT ($3 = ANY(t.trashed_variants))
              AND NOT ($3 = ANY(t.purged_variants))
            LIMIT 1
            """,
            task_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            variant_key,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        return row

    async def _limit_preview_audio(self, row: Any, data: bytes, *, fmt: str) -> bytes:
        """Cut a preview task's audio to its configured length.

        This runs on every on-demand delivery path (B2 miss, Suno fallback,
        download) as a second line of defence after ingest-time trimming.
        """
        if not bool(_row_value(row, "is_preview")):
            return data
        seconds = int(_row_value(row, "preview_seconds") or PREVIEW_SECONDS)
        try:
            return await trim_audio_bytes(data, seconds=seconds, fmt=fmt)
        except PreviewTrimError as exc:
            logger.error(
                "Preview trim failed task=%s fmt=%s: %s",
                _row_value(row, "id"),
                fmt,
                exc,
            )
            raise NotFoundError(
                "Preview audio is not ready yet. Please try again in a moment."
            ) from exc

    async def _serve_mp3_row(
        self,
        row: Any,
        *,
        task_id: UUID,
        variant_key: str,
        allow_suno_ingest: bool = False,
    ) -> tuple[bytes, str, str]:
        status = str(row["status"] or "").upper()
        if status != "SUCCESS":
            raise ValidationError(
                "This song is not ready to download yet.",
                details={"status": status},
            )

        title = str(row["title"] or "camxora-track").strip() or "camxora-track"
        filename = f"{title}-{variant_key}.mp3"
        plaintext = await self._load_plaintext_mp3_row(
            row,
            task_id=task_id,
            variant_key=variant_key,
            allow_suno_ingest=allow_suno_ingest,
        )
        plaintext = await self._limit_preview_audio(row, plaintext, fmt="mp3")
        return plaintext, filename, "audio/mpeg"

    async def _maybe_decrypt_suno_export(
        self,
        data: bytes,
        *,
        task_id: UUID,
        variant_key: str,
    ) -> bytes:
        from platform_api.services.audio_package_service import AudioPackageService
        from platform_api.services.audio_packager import looks_like_camxora_audio

        if not data or not looks_like_camxora_audio(data):
            return data
        return await AudioPackageService(self._pool).decrypt_suno_export(
            data,
            subject_id=task_id,
            variant=variant_key,
        )

    async def _load_plaintext_mp3_row(
        self,
        row: Any,
        *,
        task_id: UUID,
        variant_key: str,
        allow_suno_ingest: bool,
    ) -> bytes:
        from platform_api.services.audio_package_service import AudioPackageService
        from platform_api.services.audio_packager import looks_like_camxora_audio
        from platform_api.services.streaming_config_service import resolve_streaming_storage_config
        from platform_api.services.storage_service import StorageService

        enc_key = _row_value(
            row,
            "encrypted_original_key_ok" if variant_key == "ok" else "encrypted_original_key_alt",
        )
        key_id = _row_value(
            row,
            "content_key_id_ok" if variant_key == "ok" else "content_key_id_alt",
        )
        if enc_key and key_id:
            try:
                config = await resolve_streaming_storage_config(self._pool)
                if config.configured:
                    wrapped = await self._pool.fetchval(
                        "SELECT wrapped_key FROM content_keys WHERE id = $1 AND status = 'active'",
                        key_id,
                    )
                    if wrapped:
                        storage = StorageService.from_config(config)
                        return await AudioPackageService(self._pool).decrypt_stored_original(
                            storage, str(enc_key), wrapped
                        )
            except Exception as exc:
                logger.warning(
                    "Encrypted original decrypt failed task=%s variant=%s: %s",
                    task_id,
                    variant_key,
                    exc,
                )

        b2_key = _usable_web_music_b2_key(
            row["b2_storage_key_ok"] if variant_key == "ok" else row["b2_storage_key_alt"],
            task_id,
        )
        if b2_key:
            try:
                data = await self._download_from_backblaze(b2_key)
                if looks_like_camxora_audio(data):
                    try:
                        data = await self._maybe_decrypt_suno_export(
                            data,
                            task_id=task_id,
                            variant_key=variant_key,
                        )
                    except Exception as exc:
                        logger.warning(
                            "B2 ciphertext decrypt failed task=%s variant=%s: %s",
                            task_id,
                            variant_key,
                            exc,
                        )
                        data = b""
                if not data:
                    pass
                elif not validate_mp3_bytes(data):
                    logger.warning(
                        "B2 object failed MP3 validation task=%s variant=%s key=%s",
                        task_id,
                        variant_key,
                        b2_key,
                    )
                    self._schedule_b2_backfill(task_id, variant_key)
                else:
                    return data
            except Exception as exc:
                logger.warning(
                    "B2 download failed for task=%s variant=%s: %s",
                    task_id,
                    variant_key,
                    exc,
                )

        if not allow_suno_ingest:
            raise NotFoundError("Audio file is not available yet. Please try again in a moment.")

        self._schedule_b2_backfill(task_id, variant_key)
        external_task_id = str(row["external_task_id"] or "").strip()
        last_error: Exception | None = None
        for attempt in range(1, 6):
            refreshed = None
            if external_task_id:
                try:
                    refreshed = await refresh_suno_task_download_urls(
                        external_task_id,
                        poll_status=self._poll_suno_task_status,
                    )
                except Exception as exc:
                    logger.warning("Web music URL refresh failed for %s: %s", task_id, exc)
            candidates = variant_url_candidates(
                variant=variant_key,
                stored_ok=str(row["audio_url_ok"] or ""),
                stored_alt=str(row["audio_url_alt"] or ""),
                refreshed=refreshed,
                include_other_variant=False,
            )
            if candidates:
                try:
                    return await download_suno_mp3_bytes(candidates[0], fallback_urls=candidates[1:])
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Web music MP3 download CDN retry %s/5 task=%s variant=%s: %s",
                        attempt,
                        task_id,
                        variant_key,
                        exc,
                    )
            if attempt < 5:
                await asyncio.sleep(2.0)
        del last_error
        raise NotFoundError("Audio file is not available yet. Please try again in a moment.")

    async def _watermark_owner_export(
        self,
        data: bytes,
        *,
        user_id: UUID,
        task_id: UUID,
        variant: str,
        format: str,
        actor: str = "owner",
    ) -> bytes:
        from platform_api.config import get_settings
        from platform_api.services.content_license_service import ContentLicenseService
        from platform_api.services.forensic_watermark import watermark_audio_bytes

        licenses = ContentLicenseService(self._pool, redis=self._redis)
        export_id = await licenses.record_export_event(
            user_id=user_id,
            suno_task_id=task_id,
            variant=variant,
            format=format,
            actor=actor,
        )
        settings = get_settings()
        secret = (settings.content_audio_kek or settings.encryption_master_key or "camxora-watermark")
        marked, payload_hash = watermark_audio_bytes(
            data,
            user_id=user_id,
            export_id=export_id or uuid4(),
            secret=secret,
        )
        if export_id is not None:
            try:
                wm_id = await self._pool.fetchval(
                    """
                    INSERT INTO audio_watermarks (export_event_id, user_id, payload_hash, method)
                    VALUES ($1, $2, $3, 'forensic_v1')
                    RETURNING id
                    """,
                    export_id,
                    user_id,
                    payload_hash,
                )
                await self._pool.execute(
                    "UPDATE export_events SET watermark_id = $2 WHERE id = $1",
                    export_id,
                    wm_id,
                )
            except Exception as exc:
                logger.warning("audio_watermarks insert failed: %s", exc)
        return marked

    async def stream_by_play_token(
        self,
        token: str,
        *,
        session_user_id: str | None = None,
    ) -> tuple[bytes, str, str]:
        if not session_user_id:
            raise ForbiddenError("Sign in to play music.")
        if self._redis is None:
            raise ValidationError("Playback tokens are not available.")
        resolved = await resolve_play_token(self._redis, token)
        if resolved is None:
            raise NotFoundError("Play link expired or invalid.")
        task_id = UUID(resolved["task_id"])
        variant_key = resolved["variant"]
        access = resolved["access"]
        if access == "owner":
            owner_id = resolved.get("user_id")
            if not session_user_id or not owner_id or session_user_id != owner_id:
                raise ForbiddenError("This play link is not valid for your session.")
            row = await self._fetch_playable_task_row(UUID(session_user_id), task_id, variant_key)
        else:
            row = await self._fetch_playable_task_row(
                UUID(session_user_id),
                task_id,
                variant_key,
            )
        pkg = str(
            _row_value(row, "package_status_ok" if variant_key == "ok" else "package_status_alt")
            or ""
        )
        if pkg == "ready":
            raise ValidationError(
                "This track requires the encrypted player.",
                details={"code": "encrypted_playback_required"},
            )
        return await self._serve_mp3_row(row, task_id=task_id, variant_key=variant_key)

    async def download_mp3(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
        require_subscription: bool = True,
    ) -> tuple[bytes, str, str]:
        if require_subscription:
            await self._require_download_access(user_id)
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        row = await self._fetch_playable_task_row(user_id, task_id, variant_key)
        self._reject_preview_download(row)
        data, filename, content_type = await self._serve_mp3_row(
            row,
            task_id=task_id,
            variant_key=variant_key,
            allow_suno_ingest=True,
        )
        from platform_api.services.mp3_duration_header import ensure_mp3_duration_header_async

        data = await ensure_mp3_duration_header_async(data)
        marked = await self._watermark_owner_export(
            data,
            user_id=user_id,
            task_id=task_id,
            variant=variant_key,
            format="mp3",
        )
        return marked, filename, content_type

    async def download_wav(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> tuple[bytes, str, str]:
        try:
            data, filename, content_type = await self._download_wav_inner(user_id, task_id, variant=variant)
            variant_key = str(variant or "ok").strip().lower()
            marked = await self._watermark_owner_export(
                data,
                user_id=user_id,
                task_id=task_id,
                variant=variant_key if variant_key in {"ok", "alt"} else "ok",
                format="wav",
            )
            return marked, filename, content_type
        except ExternalServiceError as exc:
            logger.warning(
                "Web music WAV upstream error task=%s variant=%s: %s",
                task_id,
                variant,
                exc,
            )
            raise ValidationError(
                f"{exc.message} Please try again in a few moments."
                if "try again" not in str(exc.message or "").lower()
                else str(exc.message),
            ) from exc
        except PlatformAPIError:
            raise
        except StorageServiceError as exc:
            logger.warning(
                "Web music WAV storage error task=%s variant=%s: %s",
                task_id,
                variant,
                exc,
            )
            raise ValidationError(
                "WAV file is not ready yet. Please try again in a few moments.",
            ) from exc
        except Exception as exc:
            logger.exception(
                "Web music WAV download failed task=%s variant=%s",
                task_id,
                variant,
            )
            raise ValidationError(
                "WAV conversion failed. Please try again in a few moments.",
            ) from exc

    async def _download_wav_inner(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> tuple[bytes, str, str]:
        await self._require_download_access(user_id)
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        
        wav_task_id_col = "wav_task_id_ok" if variant_key == "ok" else "wav_task_id_alt"
        wav_url_col = "wav_url_ok" if variant_key == "ok" else "wav_url_alt"
        wav_status_col = "wav_status_ok" if variant_key == "ok" else "wav_status_alt"
        b2_wav_key_col = "b2_wav_storage_key_ok" if variant_key == "ok" else "b2_wav_storage_key_alt"
        audio_id_col = f"audio_id_{variant_key}"

        row = await self._pool.fetchrow(
            f"""
            SELECT id, title, status, audio_url_ok, audio_url_alt, external_task_id,
                   {wav_task_id_col} as wav_task_id,
                   {wav_url_col} as wav_url,
                   {wav_status_col} as wav_status,
                   {b2_wav_key_col} as b2_wav_key,
                   {audio_id_col} as audio_id,
                   is_preview, preview_seconds
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        self._reject_preview_download(row)
        
        status = str(_row_value(row, "status") or "").upper()
        if status != "SUCCESS":
            raise ValidationError(
                "This song is not ready for WAV download yet.",
                details={"status": status},
            )

        # Check if WAV is available in Backblaze
        b2_wav_key = _usable_web_music_b2_key(_row_value(row, "b2_wav_key"), task_id)
        if b2_wav_key:
            try:
                data = await self._download_from_backblaze(b2_wav_key)
                try:
                    data = await self._maybe_decrypt_suno_export(
                        data,
                        task_id=task_id,
                        variant_key=variant_key,
                    )
                except Exception as exc:
                    logger.warning(
                        "B2 WAV decrypt failed task=%s variant=%s: %s",
                        task_id,
                        variant_key,
                        exc,
                    )
                    data = b""
                if data and validate_wav_bytes(data):
                    data = await self._limit_preview_audio(row, data, fmt="wav")
                    title = str(row["title"] or "camxora-track").strip() or "camxora-track"
                    filename = f"{title}-{variant_key}.wav"
                    return data, filename, "audio/wav"
                logger.warning(
                    "B2 WAV failed validation task=%s variant=%s key=%s",
                    task_id,
                    variant_key,
                    b2_wav_key,
                )
            except Exception as exc:
                logger.warning("B2 WAV download failed for task=%s variant=%s, falling back to Suno: %s", 
                             task_id, variant_key, exc)
        
        external_task_id = str(_row_value(row, "external_task_id") or "").strip()
        if not external_task_id:
            raise ValidationError("Cannot convert to WAV: missing external task ID.")

        wav_task_id = str(_row_value(row, "wav_task_id") or "").strip()
        wav_url = str(_row_value(row, "wav_url") or "").strip()
        wav_status = str(_row_value(row, "wav_status") or "pending").strip().lower()
        if wav_status == "failed":
            logger.info(
                "Retrying web music WAV conversion task=%s variant=%s existing_task=%s",
                task_id,
                variant_key,
                wav_task_id or "-",
            )
            wav_status = "pending"
            # Keep wav_task_id so we re-poll instead of submitting a duplicate job.

        if not wav_task_id:
            audio_id = str(_row_value(row, "audio_id") or "").strip()
            for attempt in range(1, 6):
                if audio_id:
                    break
                refreshed = None
                try:
                    refreshed = await refresh_suno_task_download_urls(
                        external_task_id,
                        poll_status=self._poll_suno_task_status,
                    )
                except Exception as exc:
                    logger.warning(
                        "Web music WAV URL refresh failed for %s attempt=%s/5: %s",
                        task_id,
                        attempt,
                        exc,
                    )
                if refreshed:
                    audio_id = (
                        refreshed.audio_id_ok if variant_key == "ok" else refreshed.audio_id_alt
                    )
                if audio_id:
                    break
                logger.info(
                    "Waiting for this clip audio id for WAV task=%s variant=%s attempt=%s/5",
                    task_id,
                    variant_key,
                    attempt,
                )
                if attempt < 5:
                    await asyncio.sleep(2.0)

            if not audio_id:
                raise ValidationError(
                    "WAV file is not ready yet. Please try again in a few moments."
                )
            
            from platform_api.clients.suno_client import extract_suno_wav_task_id
            from platform_api.services.suno_audio_resolver import (
                call_with_owning_suno_key,
            )

            # WAV conversion is account-scoped: pick the key that owns the task.
            wav_response, _ = await call_with_owning_suno_key(
                self._pool,
                lambda api_key, ext=external_task_id, aid=audio_id: self._generation._suno_client.submit_wav_task(
                    task_id=ext,
                    audio_id=aid,
                    api_key=api_key,
                ),
            )
            wav_task_id = extract_suno_wav_task_id(wav_response)
            
            await self._pool.execute(
                f"""
                UPDATE suno_tasks
                SET {wav_task_id_col} = $1, {wav_status_col} = 'pending'
                WHERE id = $2
                """,
                wav_task_id,
                task_id,
            )
            wav_status = "pending"
        
        if wav_task_id and (wav_status != "success" or not wav_url):
            from platform_api.clients.suno_client import parse_suno_wav_poll
            
            max_attempts = 30
            for attempt in range(max_attempts):
                poll_id = wav_task_id
                poll_response, _ = await call_with_owning_suno_key(
                    self._pool,
                    lambda api_key, tid=poll_id: self._generation._suno_client.poll_wav_status(
                        wav_task_id=tid,
                        api_key=api_key,
                    ),
                )
                poll_status, poll_wav_url, poll_error = parse_suno_wav_poll(poll_response)
                
                if poll_status == "success" and poll_wav_url:
                    await self._pool.execute(
                        f"""
                        UPDATE suno_tasks
                        SET {wav_url_col} = $1, {wav_status_col} = 'success'
                        WHERE id = $2
                        """,
                        poll_wav_url,
                        task_id,
                    )
                    wav_url = poll_wav_url
                    wav_status = "success"
                    break
                elif poll_status == "failed":
                    await self._pool.execute(
                        f"""
                        UPDATE suno_tasks
                        SET {wav_status_col} = 'failed'
                        WHERE id = $1
                        """,
                        task_id,
                    )
                    raise ValidationError(
                        f"WAV conversion failed: {poll_error or 'Unknown error'}",
                        details={"wav_task_id": wav_task_id},
                    )
                
                if attempt < max_attempts - 1:
                    await asyncio.sleep(2.0)
        
        if not wav_url:
            raise ValidationError(
                "WAV file is not ready yet. Please try again in a few moments.",
                details={"wav_status": wav_status},
            )
        
        last_error: Exception | None = None
        data: bytes | None = None
        for attempt in range(1, 6):
            try:
                data = await download_suno_wav_bytes(wav_url)
                if validate_wav_bytes(data):
                    break
                data = None
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Web music WAV download CDN retry %s/5 task=%s variant=%s: %s",
                    attempt,
                    task_id,
                    variant_key,
                    exc,
                )
            if attempt < 5:
                await asyncio.sleep(2.0)
        if data is None or not validate_wav_bytes(data):
            raise ValidationError(
                "WAV file is not ready yet. Please try again in a few moments.",
                details={"wav_status": wav_status},
            )
        title = str(row["title"] or "camxora-track").strip() or "camxora-track"
        filename = f"{title}-{variant_key}.wav"
        data = await self._limit_preview_audio(row, data, fmt="wav")
        return data, filename, "audio/wav"

    def _reject_preview_download(self, row: Any) -> None:
        """A preview is play-only: no MP3/WAV/LRC/SRT export until they buy a pack."""
        if bool(_row_value(row, "is_preview")):
            raise QuotaExceededError(
                "Preview tracks are play-only. Buy a credit pack to unlock the "
                "full-length track and downloads.",
                details={
                    "code": "preview_download_blocked",
                    "requires_upgrade": True,
                },
            )

    async def download_timed_lyrics(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
        lyric_format: str = "lrc",
    ) -> tuple[bytes, str, str]:
        """Fetch Suno word alignments and return karaoke LRC or SRT text."""
        await self._require_download_access(user_id)
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        format_key = str(lyric_format or "lrc").strip().lower()
        if format_key not in ("lrc", "srt"):
            raise ValidationError("format must be lrc or srt.", details={"field": "format"})

        row = await self._pool.fetchrow(
            """
            SELECT id, title, status, instrumental, external_task_id,
                   audio_id_ok, audio_id_alt,
                   b2_lrc_storage_key_ok, b2_lrc_storage_key_alt,
                   is_preview
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        self._reject_preview_download(row)
        if bool(row["instrumental"]):
            raise ValidationError(
                "Timed lyrics are not available for instrumental tracks.",
                details={"instrumental": True},
            )
        status = str(row["status"] or "").upper()
        if status != "SUCCESS":
            raise ValidationError(
                "Timed lyrics are not ready yet.",
                details={"status": status},
            )

        b2_lrc_key = _usable_web_music_b2_key(
            row.get("b2_lrc_storage_key_ok")
            if variant_key == "ok"
            else row.get("b2_lrc_storage_key_alt"),
            task_id,
        )
        if b2_lrc_key:
            try:
                lrc_bytes = await self._download_from_backblaze(str(b2_lrc_key))
                lrc_bytes = await self._maybe_decrypt_suno_export(
                    lrc_bytes,
                    task_id=task_id,
                    variant_key=variant_key,
                )
                lrc_cached = lrc_bytes.decode("utf-8")
                if looks_like_lrc(lrc_cached):
                    title = str(row["title"] or "camxora-track").strip() or "camxora-track"
                    if format_key == "srt":
                        body = lrc_to_srt(lrc_cached)
                        if not body.strip():
                            raise ValidationError(
                                "Could not convert timed lyrics to SRT.",
                                details={"reason": "srt_conversion_failed"},
                            )
                        filename = f"{title}.srt"
                        content_type = "application/x-subrip; charset=utf-8"
                    else:
                        body = lrc_cached
                        filename = f"{title}.lrc"
                        content_type = "text/plain; charset=utf-8"
                    return await self._finish_lyrics_export(
                        body.encode("utf-8"),
                        filename,
                        content_type,
                        user_id=user_id,
                        task_id=task_id,
                        variant=variant_key,
                        format=format_key,
                    )
            except ValidationError:
                raise
            except Exception as exc:
                logger.warning(
                    "B2 LRC download failed for task=%s variant=%s, falling back to Suno: %s",
                    task_id,
                    variant_key,
                    exc,
                )

        external_task_id = str(row["external_task_id"] or "").strip()
        audio_id = str(row[f"audio_id_{variant_key}"] or "").strip()
        if external_task_id and not audio_id:
            try:
                polled = await self._poll_suno_task_status(external_task_id)
            except Exception as exc:
                logger.warning("Web music audio_id poll failed for %s: %s", task_id, exc)
                polled = None
            if polled and polled.state == "success":
                urls = urls_from_generate_poll(polled)
                audio_id = (
                    str(urls.audio_id_ok or "").strip()
                    if variant_key == "ok"
                    else str(urls.audio_id_alt or "").strip()
                )
                if urls.audio_id_ok or urls.audio_id_alt:
                    await self._pool.execute(
                        """
                        UPDATE suno_tasks
                        SET audio_id_ok = COALESCE(NULLIF(BTRIM($2), ''), audio_id_ok),
                            audio_id_alt = COALESCE(NULLIF(BTRIM($3), ''), audio_id_alt),
                            updated_at = NOW()
                        WHERE id = $1
                        """,
                        task_id,
                        urls.audio_id_ok,
                        urls.audio_id_alt,
                    )

        if not external_task_id or not audio_id:
            raise ValidationError(
                "Timed lyrics are not available for this track yet. Try again in a few minutes.",
                details={"missing": "audio_id"},
            )

        lrc = await fetch_timestamped_lrc_with_pool(
            self._pool,
            external_task_id=external_task_id,
            audio_id=audio_id,
        )
        if not looks_like_lrc(lrc):
            raise ValidationError(
                "Timed lyrics are not available yet. Suno may still be processing alignments — try again shortly.",
                details={"reason": "empty_lrc"},
            )

        self._schedule_lrc_b2_upload(task_id, variant_key, lrc)

        title = str(row["title"] or "camxora-track").strip() or "camxora-track"
        if format_key == "srt":
            body = lrc_to_srt(lrc)
            if not body.strip():
                raise ValidationError(
                    "Could not convert timed lyrics to SRT.",
                    details={"reason": "srt_conversion_failed"},
                )
            filename = f"{title}.srt"
            content_type = "application/x-subrip; charset=utf-8"
        else:
            body = lrc
            filename = f"{title}.lrc"
            content_type = "text/plain; charset=utf-8"
        return await self._finish_lyrics_export(
            body.encode("utf-8"),
            filename,
            content_type,
            user_id=user_id,
            task_id=task_id,
            variant=variant_key,
            format=format_key,
        )

    async def _finish_lyrics_export(
        self,
        data: bytes,
        filename: str,
        content_type: str,
        *,
        user_id: UUID,
        task_id: UUID,
        variant: str,
        format: str,
    ) -> tuple[bytes, str, str]:
        from platform_api.services.content_license_service import ContentLicenseService

        await ContentLicenseService(self._pool, redis=self._redis).record_export_event(
            user_id=user_id,
            suno_task_id=task_id,
            variant=variant,
            format=format,
            actor="owner",
        )
        return data, filename, content_type

    async def _task_payload(self, row: Any, user_id: UUID) -> dict[str, Any]:
        task_id = str(row["id"])
        created = row["created_at"]
        if isinstance(created, datetime) and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        title = row["title"] or "Untitled"
        title_ok = _clip_display_title(row, variant="ok", fallback=title)
        title_alt = _clip_display_title(row, variant="alt", fallback=title)
        image_ok = str(_row_value(row, "image_url_ok") or "").strip() or None
        image_alt = str(_row_value(row, "image_url_alt") or "").strip() or None
        ok_ready = _clip_is_playable(row, variant="ok", task_id=UUID(task_id))
        alt_ready = _clip_is_playable(row, variant="alt", task_id=UUID(task_id))
        return {
            "id": task_id,
            "title": title,
            "lyrics": row["lyrics"] or "",
            "style": row["style"] or "",
            "model": row["model"] or "V5",
            "model_label": model_label(row["model"]),
            "instrumental": bool(row["instrumental"]),
            "status": str(row["status"] or "pending").upper(),
            "error_message": row["error_message"],
            "can_retry": bool(
                str(row["status"] or "").strip().lower() == TaskStatus.FAILED.value
                and _row_value(row, "lyrics_brief")
            ),
            "trashed_variants": list(_row_value(row, "trashed_variants") or []),
            "purged_variants": list(_row_value(row, "purged_variants") or []),
            "workspace_id": (
                str(_row_value(row, "workspace_id"))
                if _row_value(row, "workspace_id")
                else None
            ),
            "created_at": created,
            "is_preview": bool(_row_value(row, "is_preview")),
            "unlockable": bool(
                _row_value(row, "is_preview")
                and (
                    _row_value(row, "b2_full_storage_key_ok")
                    or _row_value(row, "b2_full_storage_key_alt")
                    or _row_value(row, "external_task_id")
                )
            ),
            "preview_seconds": (
                int(_row_value(row, "preview_seconds"))
                if _row_value(row, "preview_seconds") is not None
                else None
            ),
            "negative_tags": _row_value(row, "negative_tags") or None,
            "vocal_gender": _row_value(row, "vocal_gender") or None,
            "style_weight": float(row["style_weight"]) if _row_value(row, "style_weight") is not None else None,
            "weirdness_constraint": float(row["weirdness_constraint"]) if _row_value(row, "weirdness_constraint") is not None else None,
            "audio_weight": float(row["audio_weight"]) if _row_value(row, "audio_weight") is not None else None,
            "clips": [
                {
                    "variant": "ok",
                    "title": title_ok,
                    "label": f"{title_ok} · Version 1",
                    "audio_url": await self._mint_owner_play_url(user_id, UUID(task_id), "ok") if ok_ready else "",
                    "download_url": f"{canonical_api_path(f'web-music/generations/{task_id}/download')}?variant=ok",
                    "ready": ok_ready,
                    "package_status": str(_row_value(row, "package_status_ok") or "none"),
                    "image_url": image_ok,
                    "duration_seconds": _duration_seconds(row, "duration_ok"),
                    "is_preview": bool(_row_value(row, "is_preview")),
                    "preview_seconds": (
                        int(_row_value(row, "preview_seconds"))
                        if _row_value(row, "preview_seconds") is not None
                        else None
                    ),
                },
                {
                    "variant": "alt",
                    "title": title_alt,
                    "label": f"{title_alt} · Version 2",
                    "audio_url": await self._mint_owner_play_url(user_id, UUID(task_id), "alt") if alt_ready else "",
                    "download_url": f"{canonical_api_path(f'web-music/generations/{task_id}/download')}?variant=alt",
                    "ready": alt_ready,
                    "package_status": str(_row_value(row, "package_status_alt") or "none"),
                    "image_url": image_alt,
                    "duration_seconds": _duration_seconds(row, "duration_alt"),
                    "is_preview": bool(_row_value(row, "is_preview")),
                    "preview_seconds": (
                        int(_row_value(row, "preview_seconds"))
                        if _row_value(row, "preview_seconds") is not None
                        else None
                    ),
                },
            ],
        }

    async def _download_from_backblaze(self, storage_key: str) -> bytes:
        """Download MP3 from Backblaze B2 storage."""
        from platform_api.services.streaming_config_service import resolve_streaming_storage_config
        from platform_api.services.storage_service import StorageService

        config = await resolve_streaming_storage_config(self._pool)
        if not config.configured:
            raise NotFoundError("Backblaze storage is not configured.")
        
        storage = StorageService.from_config(config)
        data = await storage.download_bytes(key=storage_key)
        if not data:
            raise NotFoundError(f"File not found in Backblaze: {storage_key}")
        return data

    # ─── Playlists ───────────────────────────────────────────────────────

    def _playlist_slug(self, name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        return (slug[:200] or "playlist")

    async def _unique_playlist_slug(self, user_id: UUID, name: str) -> str:
        base = self._playlist_slug(name)
        slug = base
        suffix = 2
        while True:
            existing = await self._pool.fetchrow(
                """
                SELECT 1 FROM web_music_playlists
                WHERE user_id = $1 AND slug = $2
                """,
                user_id,
                slug,
            )
            if existing is None:
                return slug
            slug = f"{base}-{suffix}"
            suffix += 1

    def _playlist_payload(self, row: Any, *, song_count: int = 0) -> dict[str, Any]:
        created = row["created_at"]
        updated = row["updated_at"]
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "slug": str(row["slug"]),
            "description": row.get("description"),
            "is_public": bool(row["is_public"]),
            "song_count": song_count,
            "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created or ""),
            "updated_at": updated.isoformat() if hasattr(updated, "isoformat") else str(updated or ""),
        }

    async def list_playlists(self, user_id: UUID) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            """
            SELECT p.*, COUNT(i.id)::int AS song_count
            FROM web_music_playlists p
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            WHERE p.user_id = $1
            GROUP BY p.id
            ORDER BY p.updated_at DESC, p.created_at DESC
            """,
            user_id,
        )
        return [self._playlist_payload(row, song_count=int(row["song_count"] or 0)) for row in rows]

    async def list_playlist_memberships(self, user_id: UUID) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            """
            SELECT p.id AS playlist_id, p.name AS playlist_name, i.suno_task_id, i.variant
            FROM web_music_playlists p
            JOIN web_music_playlist_items i ON i.playlist_id = p.id
            WHERE p.user_id = $1
            ORDER BY p.updated_at DESC, i.position ASC, i.added_at ASC
            """,
            user_id,
        )
        return [
            {
                "playlist_id": str(row["playlist_id"]),
                "playlist_name": str(row["playlist_name"] or "Playlist"),
                "task_id": str(row["suno_task_id"]),
                "variant": str(row["variant"] or "ok"),
            }
            for row in rows
        ]

    async def create_playlist(
        self,
        user_id: UUID,
        *,
        name: str,
        description: str | None = None,
        is_public: bool = False,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValidationError("Playlist name is required.", details={"field": "name"})
        slug = await self._unique_playlist_slug(user_id, clean_name)
        row = await self._pool.fetchrow(
            """
            INSERT INTO web_music_playlists (user_id, name, slug, description, is_public)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING *
            """,
            user_id,
            clean_name[:200],
            slug,
            (description or "").strip() or None,
            is_public,
        )
        if row is None:
            raise ValidationError("Unable to create playlist.")
        return self._playlist_payload(row, song_count=0)

    async def get_playlist(
        self,
        user_id: UUID | None,
        playlist_id: UUID,
        *,
        allow_public: bool = False,
    ) -> dict[str, Any]:
        row = await self._pool.fetchrow(
            """
            SELECT p.*, COUNT(i.id)::int AS song_count
            FROM web_music_playlists p
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            WHERE p.id = $1
            GROUP BY p.id
            """,
            playlist_id,
        )
        if row is None:
            raise NotFoundError("Playlist not found.")
        owner_id = row["user_id"]
        is_owner = user_id is not None and owner_id == user_id
        if not is_owner and not (allow_public and bool(row["is_public"])):
            raise ForbiddenError("You do not have access to this playlist.")
        payload = self._playlist_payload(row, song_count=int(row["song_count"] or 0))
        payload["is_owner"] = is_owner
        return payload

    async def update_playlist(
        self,
        user_id: UUID,
        playlist_id: UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        is_public: bool | None = None,
    ) -> dict[str, Any]:
        await self.get_playlist(user_id, playlist_id)
        fields: list[str] = []
        values: list[Any] = []
        idx = 1
        if name is not None:
            clean_name = str(name).strip()
            if not clean_name:
                raise ValidationError("Playlist name is required.", details={"field": "name"})
            fields.append(f"name = ${idx}")
            values.append(clean_name[:200])
            idx += 1
            fields.append(f"slug = ${idx}")
            values.append(await self._unique_playlist_slug(user_id, clean_name))
            idx += 1
        if description is not None:
            fields.append(f"description = ${idx}")
            values.append(description.strip() or None)
            idx += 1
        if is_public is not None:
            fields.append(f"is_public = ${idx}")
            values.append(is_public)
            idx += 1
        if not fields:
            return await self.get_playlist(user_id, playlist_id)
        fields.append("updated_at = NOW()")
        values.extend([playlist_id, user_id])
        row = await self._pool.fetchrow(
            f"""
            UPDATE web_music_playlists
            SET {", ".join(fields)}
            WHERE id = ${idx} AND user_id = ${idx + 1}
            RETURNING *
            """,
            *values,
        )
        if row is None:
            raise NotFoundError("Playlist not found.")
        return self._playlist_payload(row)

    async def delete_playlist(self, user_id: UUID, playlist_id: UUID) -> None:
        result = await self._pool.execute(
            """
            DELETE FROM web_music_playlists
            WHERE id = $1 AND user_id = $2
            """,
            playlist_id,
            user_id,
        )
        if result.endswith("0"):
            raise NotFoundError("Playlist not found.")

    async def list_playlist_items(
        self,
        user_id: UUID | None,
        playlist_id: UUID,
        *,
        allow_public: bool = False,
    ) -> list[dict[str, Any]]:
        await self.get_playlist(user_id, playlist_id, allow_public=allow_public)
        rows = await self._pool.fetch(
            """
            SELECT
                i.id,
                i.suno_task_id,
                i.variant,
                i.position,
                i.added_at,
                t.title,
                t.style,
                t.status,
                t.audio_url_ok,
                t.audio_url_alt,
                t.b2_storage_key_ok,
                t.b2_storage_key_alt,
                t.package_status_ok,
                t.package_status_alt,
                t.packaged_storage_key_ok,
                t.packaged_storage_key_alt,
                t.image_url_ok,
                t.image_url_alt
            FROM web_music_playlist_items i
            JOIN suno_tasks t ON t.id = i.suno_task_id
            WHERE i.playlist_id = $1
            ORDER BY i.position ASC, i.added_at ASC
            """,
            playlist_id,
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            variant = str(row["variant"] or "ok")
            task_id = str(row["suno_task_id"])
            ready = _clip_is_playable(row, variant=variant, task_id=UUID(task_id))
            pkg = str(
                _row_value(row, "package_status_ok" if variant == "ok" else "package_status_alt")
                or "none"
            )
            image_url = str(
                row["image_url_ok"] if variant == "ok" else row["image_url_alt"] or ""
            ).strip() or None
            added = row["added_at"]
            if user_id is not None:
                play_url = await self._mint_owner_play_url(user_id, UUID(task_id), variant) if ready else ""
            else:
                play_url = await self._mint_public_play_url(UUID(task_id), variant) if ready else ""
            items.append(
                {
                    "id": str(row["id"]),
                    "task_id": task_id,
                    "variant": variant,
                    "position": int(row["position"]),
                    "title": str(row["title"] or "Untitled"),
                    "style": str(row["style"] or ""),
                    "status": str(row["status"] or "PENDING").upper(),
                    "ready": ready,
                    "package_status": pkg,
                    "audio_url": play_url,
                    "image_url": image_url,
                    "added_at": added.isoformat() if hasattr(added, "isoformat") else str(added or ""),
                }
            )
        return items

    async def add_playlist_item(
        self,
        user_id: UUID,
        playlist_id: UUID,
        *,
        task_id: UUID,
        variant: str = "ok",
    ) -> dict[str, Any]:
        await self.get_playlist(user_id, playlist_id)
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        task = await self._pool.fetchrow(
            """
            SELECT id, title, style, status, audio_url_ok, audio_url_alt,
                   image_url_ok, image_url_alt,
                   b2_storage_key_ok, b2_storage_key_alt,
                   package_status_ok, package_status_alt,
                   packaged_storage_key_ok, packaged_storage_key_alt
            FROM suno_tasks
            WHERE id = $1 AND user_id = $2 AND source = $3
            """,
            task_id,
            user_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
        )
        if task is None:
            raise NotFoundError("Generation not found.")
        if str(task["status"] or "").upper() != "SUCCESS":
            raise ValidationError("Only completed songs can be added to a playlist.")
        ready = _clip_is_playable(task, variant=variant_key, task_id=task_id)
        if not ready:
            raise ValidationError("This song version is not ready yet.")

        next_position = await self._pool.fetchval(
            """
            SELECT COALESCE(MAX(position), 0) + 1
            FROM web_music_playlist_items
            WHERE playlist_id = $1
            """,
            playlist_id,
        )
        row = await self._pool.fetchrow(
            """
            INSERT INTO web_music_playlist_items (playlist_id, suno_task_id, variant, position)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (playlist_id, suno_task_id, variant) DO UPDATE
            SET position = EXCLUDED.position
            RETURNING id, suno_task_id, variant, position, added_at
            """,
            playlist_id,
            task_id,
            variant_key,
            int(next_position or 1),
        )
        await self._pool.execute(
            "UPDATE web_music_playlists SET updated_at = NOW() WHERE id = $1",
            playlist_id,
        )
        if row is None:
            raise ValidationError("Unable to add song to playlist.")
        added = row["added_at"]
        return {
            "id": str(row["id"]),
            "task_id": str(row["suno_task_id"]),
            "variant": str(row["variant"]),
            "position": int(row["position"]),
            "title": str(task["title"] or "Untitled"),
            "style": str(task["style"] or ""),
            "ready": ready,
            "package_status": str(
                _row_value(task, "package_status_ok" if variant_key == "ok" else "package_status_alt")
                or "none"
            ),
            "audio_url": await self._mint_owner_play_url(user_id, task_id, variant_key),
            "image_url": str(
                task["image_url_ok"] if variant_key == "ok" else task["image_url_alt"] or ""
            ).strip()
            or None,
            "added_at": added.isoformat() if hasattr(added, "isoformat") else str(added or ""),
        }

    async def remove_playlist_item(
        self,
        user_id: UUID,
        playlist_id: UUID,
        *,
        item_id: UUID,
    ) -> None:
        await self.get_playlist(user_id, playlist_id)
        result = await self._pool.execute(
            """
            DELETE FROM web_music_playlist_items i
            USING web_music_playlists p
            WHERE i.id = $1
              AND i.playlist_id = $2
              AND p.id = i.playlist_id
              AND p.user_id = $3
            """,
            item_id,
            playlist_id,
            user_id,
        )
        if result.endswith("0"):
            raise NotFoundError("Playlist item not found.")
        await self._pool.execute(
            "UPDATE web_music_playlists SET updated_at = NOW() WHERE id = $1",
            playlist_id,
        )

    def _public_creator_payload(self, row: Any) -> dict[str, Any]:
        user_id = str(row.get("user_id") or row.get("id"))
        avatar_raw = str(row.get("avatar_url") or row.get("creator_avatar_url") or "").strip()
        return {
            "user_id": user_id,
            "artist_name": str(row.get("artist_name") or row.get("creator_name") or row.get("display_name") or "Camxora Creator"),
            "avatar_url": canonical_api_path(f"media/users/{user_id}/avatar") if avatar_raw else None,
        }

    def _public_playlist_payload(self, row: Any) -> dict[str, Any]:
        updated = row["updated_at"]
        creator = self._public_creator_payload(row)
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "slug": str(row["slug"]),
            "description": row.get("description"),
            "song_count": int(row["song_count"] or 0),
            "cover_url": str(row.get("cover_url") or "").strip() or None,
            "updated_at": updated.isoformat() if hasattr(updated, "isoformat") else str(updated or ""),
            "creator_user_id": creator["user_id"],
            "creator_name": creator["artist_name"],
            "creator_avatar_url": creator["avatar_url"],
        }

    async def list_public_playlists(self, *, limit: int = 24, offset: int = 0) -> dict[str, Any]:
        rows = await self._pool.fetch(
            """
            SELECT
                p.id,
                p.user_id,
                p.name,
                p.slug,
                p.description,
                p.updated_at,
                u.display_name AS creator_name,
                u.avatar_url AS creator_avatar_url,
                COUNT(i.id)::int AS song_count,
                cover.cover_url
            FROM web_music_playlists p
            JOIN users u ON u.id = p.user_id
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            LEFT JOIN LATERAL (
                SELECT CASE
                    WHEN i2.variant = 'ok' THEN NULLIF(t.image_url_ok, '')
                    ELSE COALESCE(NULLIF(t.image_url_alt, ''), NULLIF(t.image_url_ok, ''))
                END AS cover_url
                FROM web_music_playlist_items i2
                JOIN suno_tasks t ON t.id = i2.suno_task_id
                WHERE i2.playlist_id = p.id
                ORDER BY i2.position ASC, i2.added_at ASC
                LIMIT 1
            ) cover ON TRUE
            WHERE p.is_public = TRUE
            GROUP BY
                p.id,
                p.user_id,
                p.name,
                p.slug,
                p.description,
                p.updated_at,
                u.display_name,
                u.avatar_url,
                cover.cover_url
            ORDER BY p.updated_at DESC, p.created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        total = await self._pool.fetchval(
            "SELECT COUNT(*)::int FROM web_music_playlists WHERE is_public = TRUE"
        )
        return {
            "items": [self._public_playlist_payload(row) for row in rows],
            "total": int(total or 0),
            "limit": limit,
            "offset": offset,
        }

    async def list_public_artists(self, *, limit: int = 48, offset: int = 0) -> dict[str, Any]:
        rows = await self._pool.fetch(
            """
            SELECT
                u.id AS user_id,
                u.display_name AS artist_name,
                u.avatar_url,
                COUNT(DISTINCT p.id)::int AS playlist_count,
                COUNT(i.id)::int AS track_count
            FROM users u
            JOIN web_music_playlists p ON p.user_id = u.id AND p.is_public = TRUE
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            GROUP BY u.id, u.display_name, u.avatar_url
            HAVING COUNT(DISTINCT p.id) > 0
            ORDER BY track_count DESC, artist_name ASC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        total = await self._pool.fetchval(
            """
            SELECT COUNT(*)::int FROM (
                SELECT u.id
                FROM users u
                JOIN web_music_playlists p ON p.user_id = u.id AND p.is_public = TRUE
                GROUP BY u.id
            ) public_creators
            """
        )
        items = []
        for row in rows:
            creator = self._public_creator_payload(row)
            items.append(
                {
                    "user_id": creator["user_id"],
                    "artist_name": creator["artist_name"],
                    "avatar_url": creator["avatar_url"],
                    "playlist_count": int(row["playlist_count"] or 0),
                    "track_count": int(row["track_count"] or 0),
                }
            )
        return {"items": items, "total": int(total or 0), "limit": limit, "offset": offset}

    async def get_public_artist(self, user_id: UUID) -> dict[str, Any] | None:
        user_row = await self._pool.fetchrow(
            """
            SELECT id, display_name, avatar_url
            FROM users
            WHERE id = $1
            """,
            user_id,
        )
        if user_row is None:
            return None

        playlist_rows = await self._pool.fetch(
            """
            SELECT
                p.id,
                p.user_id,
                p.name,
                p.slug,
                p.description,
                p.updated_at,
                u.display_name AS creator_name,
                u.avatar_url AS creator_avatar_url,
                COUNT(i.id)::int AS song_count,
                cover.cover_url
            FROM web_music_playlists p
            JOIN users u ON u.id = p.user_id
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            LEFT JOIN LATERAL (
                SELECT CASE
                    WHEN i2.variant = 'ok' THEN NULLIF(t.image_url_ok, '')
                    ELSE COALESCE(NULLIF(t.image_url_alt, ''), NULLIF(t.image_url_ok, ''))
                END AS cover_url
                FROM web_music_playlist_items i2
                JOIN suno_tasks t ON t.id = i2.suno_task_id
                WHERE i2.playlist_id = p.id
                ORDER BY i2.position ASC, i2.added_at ASC
                LIMIT 1
            ) cover ON TRUE
            WHERE p.user_id = $1 AND p.is_public = TRUE
            GROUP BY
                p.id,
                p.user_id,
                p.name,
                p.slug,
                p.description,
                p.updated_at,
                u.display_name,
                u.avatar_url,
                cover.cover_url
            ORDER BY p.updated_at DESC, p.created_at DESC
            """,
            user_id,
        )

        wm_stats = await self._pool.fetchrow(
            """
            SELECT
                COUNT(DISTINCT p.id)::int AS playlist_count,
                COUNT(i.id)::int AS track_count
            FROM web_music_playlists p
            LEFT JOIN web_music_playlist_items i ON i.playlist_id = p.id
            WHERE p.user_id = $1 AND p.is_public = TRUE
            """,
            user_id,
        )

        streaming_stats = await self._pool.fetchrow(
            """
            SELECT
                COUNT(DISTINCT a.id)::int AS album_count,
                COUNT(t.id)::int AS track_count
            FROM stream_albums a
            JOIN stream_tracks t
              ON t.album_id = a.id AND t.publish_status = 'published'
            WHERE a.user_id = $1 AND a.publish_status = 'published'
            """,
            user_id,
        )

        playlist_count = int(wm_stats["playlist_count"] or 0) if wm_stats else 0
        wm_track_count = int(wm_stats["track_count"] or 0) if wm_stats else 0
        album_count = int(streaming_stats["album_count"] or 0) if streaming_stats else 0
        stream_track_count = int(streaming_stats["track_count"] or 0) if streaming_stats else 0

        if playlist_count == 0 and album_count == 0:
            return None

        album_rows = await self._pool.fetch(
            """
            SELECT
                a.id,
                a.album_name,
                a.user_id,
                u.display_name AS artist_name,
                COUNT(t.id)::int AS track_count,
                COALESCE(SUM(t.play_count), 0)::bigint AS play_count
            FROM stream_albums a
            JOIN users u ON u.id = a.user_id
            LEFT JOIN stream_tracks t
              ON t.album_id = a.id AND t.publish_status = 'published'
            WHERE a.user_id = $1 AND a.publish_status = 'published'
            GROUP BY a.id, a.album_name, a.user_id, u.display_name
            HAVING COUNT(t.id) > 0
            ORDER BY a.published_at DESC NULLS LAST, a.album_name ASC
            """,
            user_id,
        )

        profile_row = {
            "id": user_row["id"],
            "display_name": user_row["display_name"],
            "avatar_url": user_row["avatar_url"],
        }
        creator = self._public_creator_payload(profile_row)
        return {
            "user_id": creator["user_id"],
            "artist_name": creator["artist_name"],
            "avatar_url": creator["avatar_url"],
            "playlist_count": playlist_count,
            "album_count": album_count,
            "track_count": wm_track_count + stream_track_count,
            "playlists": [self._public_playlist_payload(row) for row in playlist_rows],
            "albums": [
                {
                    "id": str(row["id"]),
                    "album_name": str(row["album_name"]),
                    "artist_name": str(row["artist_name"] or creator["artist_name"]),
                    "user_id": str(row["user_id"]),
                    "track_count": int(row["track_count"] or 0),
                    "play_count": int(row["play_count"] or 0),
                    "cover_url": None,
                }
                for row in album_rows
            ],
        }

    async def list_public_recent_tracks(self, *, limit: int = 12, offset: int = 0) -> dict[str, Any]:
        rows = await self._pool.fetch(
            """
            SELECT
                i.id AS item_id,
                i.suno_task_id,
                i.variant,
                i.added_at,
                t.title,
                t.style,
                t.user_id,
                u.display_name AS artist_name,
                p.name AS playlist_name,
                CASE
                    WHEN i.variant = 'ok' THEN NULLIF(t.image_url_ok, '')
                    ELSE COALESCE(NULLIF(t.image_url_alt, ''), NULLIF(t.image_url_ok, ''))
                END AS cover_url,
                COALESCE(pc.play_count, 0)::int AS play_count,
                CASE WHEN i.variant = 'ok' THEN t.package_status_ok ELSE t.package_status_alt END AS package_status
            FROM web_music_playlist_items i
            JOIN web_music_playlists p ON p.id = i.playlist_id AND p.is_public = TRUE
            JOIN suno_tasks t ON t.id = i.suno_task_id
            JOIN users u ON u.id = t.user_id
            LEFT JOIN web_music_play_counts pc
              ON pc.task_id = i.suno_task_id AND pc.variant = i.variant
            WHERE UPPER(t.status) = 'SUCCESS'
              AND (
                (i.variant = 'ok' AND (
                    COALESCE(t.package_status_ok, 'none') = 'ready'
                    OR COALESCE(t.b2_storage_key_ok, t.audio_url_ok) IS NOT NULL
                ))
                OR (i.variant = 'alt' AND (
                    COALESCE(t.package_status_alt, 'none') = 'ready'
                    OR COALESCE(t.b2_storage_key_alt, t.audio_url_alt) IS NOT NULL
                ))
              )
            ORDER BY i.added_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        total = await self._pool.fetchval(
            """
            SELECT COUNT(*)::int
            FROM web_music_playlist_items i
            JOIN web_music_playlists p ON p.id = i.playlist_id AND p.is_public = TRUE
            JOIN suno_tasks t ON t.id = i.suno_task_id
            WHERE UPPER(t.status) = 'SUCCESS'
              AND (
                (i.variant = 'ok' AND (
                    COALESCE(t.package_status_ok, 'none') = 'ready'
                    OR COALESCE(t.b2_storage_key_ok, t.audio_url_ok) IS NOT NULL
                ))
                OR (i.variant = 'alt' AND (
                    COALESCE(t.package_status_alt, 'none') = 'ready'
                    OR COALESCE(t.b2_storage_key_alt, t.audio_url_alt) IS NOT NULL
                ))
              )
            """
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            task_id = str(row["suno_task_id"])
            variant = str(row["variant"] or "ok")
            added = row["added_at"]
            items.append(
                {
                    "id": f"{task_id}:{variant}",
                    "task_id": task_id,
                    "variant": variant,
                    "title": str(row["title"] or "Untitled"),
                    "artist_name": str(row["artist_name"] or "Camxora Creator"),
                    "user_id": str(row["user_id"]),
                    "playlist_name": str(row["playlist_name"] or ""),
                    "style": str(row["style"] or ""),
                    "genre": str(row["style"] or "").strip() or None,
                    "cover_url": str(row.get("cover_url") or "").strip() or None,
                    "play_url": await self._mint_public_play_url(UUID(task_id), variant),
                    "package_status": str(row.get("package_status") or "none"),
                    "added_at": added.isoformat() if hasattr(added, "isoformat") else str(added or ""),
                    "play_count": int(row.get("play_count") or 0),
                }
            )
        return {"items": items, "total": int(total or 0), "limit": limit, "offset": offset}

    async def _increment_play_count(self, task_id: UUID, variant: str) -> int:
        variant_key = str(variant or "ok").strip().lower()
        value = await self._pool.fetchval(
            """
            INSERT INTO web_music_play_counts (task_id, variant, play_count)
            VALUES ($1, $2, 1)
            ON CONFLICT (task_id, variant) DO UPDATE
            SET play_count = web_music_play_counts.play_count + 1,
                updated_at = NOW()
            RETURNING play_count
            """,
            task_id,
            variant_key,
        )
        return int(value or 0)

    async def list_liked_generation_keys(self, user_id: UUID) -> list[str]:
        rows = await self._pool.fetch(
            """
            SELECT task_id, variant
            FROM web_music_likes
            WHERE user_id = $1
            ORDER BY created_at DESC
            """,
            user_id,
        )
        return [f"{row['task_id']}:{row['variant']}" for row in rows]

    async def list_disliked_generation_keys(self, user_id: UUID) -> list[str]:
        rows = await self._pool.fetch(
            """
            SELECT task_id, variant
            FROM web_music_dislikes
            WHERE user_id = $1
            ORDER BY created_at DESC
            """,
            user_id,
        )
        return [f"{row['task_id']}:{row['variant']}" for row in rows]

    async def report_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
        reason: str,
        details: str | None = None,
    ) -> None:
        """Record a user report for one clip (Suno's Report action)."""
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        reason_key = str(reason or "").strip().lower()
        allowed = {"copyright", "explicit", "spam", "harassment", "other"}
        if reason_key not in allowed:
            raise ValidationError(
                "reason must be one of copyright, explicit, spam, harassment, other.",
                details={"field": "reason"},
            )
        row = await self._pool.fetchrow(
            """
            SELECT t.id
            FROM suno_tasks t
            WHERE t.id = $1 AND t.source = $2 AND t.user_id = $3
            """,
            task_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            user_id,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        await self._pool.execute(
            """
            INSERT INTO web_music_reports (user_id, task_id, variant, reason, details)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (user_id, task_id, variant, reason) DO NOTHING
            """,
            user_id,
            task_id,
            variant_key,
            reason_key,
            (str(details or "").strip() or None),
        )

    async def dislike_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> bool:
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        row = await self._pool.fetchrow(
            """
            SELECT t.id
            FROM suno_tasks t
            WHERE t.id = $1
              AND t.source = $2
              AND UPPER(t.status) = 'SUCCESS'
              AND (
                t.user_id = $3
                OR EXISTS (
                  SELECT 1
                  FROM web_music_playlist_items i
                  JOIN web_music_playlists p
                    ON p.id = i.playlist_id AND p.is_public = TRUE
                  WHERE i.suno_task_id = t.id AND i.variant = $4
                )
              )
            """,
            task_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            user_id,
            variant_key,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        result = await self._pool.execute(
            """
            INSERT INTO web_music_dislikes (user_id, task_id, variant)
            VALUES ($1, $2, $3)
            ON CONFLICT (user_id, task_id, variant) DO NOTHING
            """,
            user_id,
            task_id,
            variant_key,
        )
        # A clip cannot be liked and disliked at the same time.
        await self._pool.execute(
            """
            DELETE FROM web_music_likes
            WHERE user_id = $1 AND task_id = $2 AND variant = $3
            """,
            user_id,
            task_id,
            variant_key,
        )
        return result.endswith("INSERT 0 1")

    async def undislike_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> bool:
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        result = await self._pool.execute(
            """
            DELETE FROM web_music_dislikes
            WHERE user_id = $1 AND task_id = $2 AND variant = $3
            """,
            user_id,
            task_id,
            variant_key,
        )
        return result.endswith("DELETE 1")

    async def like_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> bool:
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        row = await self._pool.fetchrow(
            """
            SELECT t.id
            FROM suno_tasks t
            WHERE t.id = $1
              AND t.source = $2
              AND UPPER(t.status) = 'SUCCESS'
              AND (
                t.user_id = $3
                OR EXISTS (
                  SELECT 1
                  FROM web_music_playlist_items i
                  JOIN web_music_playlists p
                    ON p.id = i.playlist_id AND p.is_public = TRUE
                  WHERE i.suno_task_id = t.id AND i.variant = $4
                )
              )
            """,
            task_id,
            SUNO_TASK_SOURCE_WEB_MUSIC,
            user_id,
            variant_key,
        )
        if row is None:
            raise NotFoundError("Generation not found.")
        result = await self._pool.execute(
            """
            INSERT INTO web_music_likes (user_id, task_id, variant)
            VALUES ($1, $2, $3)
            ON CONFLICT (user_id, task_id, variant) DO NOTHING
            """,
            user_id,
            task_id,
            variant_key,
        )
        # A clip cannot be liked and disliked at the same time.
        await self._pool.execute(
            """
            DELETE FROM web_music_dislikes
            WHERE user_id = $1 AND task_id = $2 AND variant = $3
            """,
            user_id,
            task_id,
            variant_key,
        )
        return result.endswith("INSERT 0 1")

    async def unlike_generation(
        self,
        user_id: UUID,
        task_id: UUID,
        *,
        variant: str,
    ) -> bool:
        variant_key = str(variant or "ok").strip().lower()
        if variant_key not in ("ok", "alt"):
            raise ValidationError("variant must be ok or alt.", details={"field": "variant"})
        result = await self._pool.execute(
            """
            DELETE FROM web_music_likes
            WHERE user_id = $1 AND task_id = $2 AND variant = $3
            """,
            user_id,
            task_id,
            variant_key,
        )
        return result.endswith("DELETE 1")


def content_disposition(filename: str, *, inline: bool) -> str:
    disposition = "inline" if inline else "attachment"
    ascii_name = "".join(ch if ch.isascii() and ch not in '"\\' else "_" for ch in filename) or "track.mp3"
    encoded = quote(filename)
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
