"""Admin image prompt library selection and thumbnail text resolution."""

from __future__ import annotations

import re
from typing import Any, Protocol
from uuid import UUID

from platform_api.exceptions import ValidationError
from platform_api.models.enums import ImageKind
from platform_api.repositories.image_prompt_repo import ImagePromptStyleRecord
from platform_api.services.image_source_mode import empty_prompt_library_message


_MAIN_SUBJECT_RE = re.compile(
    r"(?:MAIN SUBJECT|MAIN CAR|MAIN VEHICLE|MAIN OBJECT|MAIN FOCUS|MAIN CHARACTER|"
    r"MAIN COMPOSITION|SUBJECT|CHARACTER)[^:]{0,30}:\s*([^.]{1,240})",
    re.IGNORECASE,
)
_PROMPT_WORD_RE = re.compile(r"[a-z0-9]+")


def _prompt_tokens(text: str | None) -> set[str]:
    return set(_PROMPT_WORD_RE.findall(str(text or "").lower()))


def prompt_subject_signature(prompt_text: str | None, *, word_limit: int = 10) -> str:
    """Return a stable key for the main car/scene described by a prompt.

    Imported library rows contain many near-duplicate variants of the same
    subject (same car/color/angle with small lighting or background wording
    changes). Rotating to a different row id from the same cluster still makes
    the generator produce an almost identical image, so force regeneration
    excludes the whole subject cluster.
    """
    raw = re.sub(r"\s+", " ", str(prompt_text or "")).strip()
    if not raw:
        return ""
    match = _MAIN_SUBJECT_RE.search(raw)
    if match:
        subject = match.group(1)
    else:
        sentences = [part.strip() for part in raw.split(".") if part.strip()]
        subject = sentences[1] if len(sentences) >= 2 else (sentences[0] if sentences else raw)
    words = _PROMPT_WORD_RE.findall(subject.lower())
    return " ".join(words[: max(1, int(word_limit))])


def prompt_similarity(first: str | None, second: str | None) -> float:
    """Token Jaccard similarity between two raw prompt texts."""
    left = _prompt_tokens(first)
    right = _prompt_tokens(second)
    if not left and not right:
        return 0.0
    union = left | right
    return float(len(left & right)) / float(len(union)) if union else 0.0


class ImagePromptStyleRepositoryProtocol(Protocol):
    async def list_active(
        self,
        *,
        kind: str,
        text_mode: str | None = None,
        tag: str | None = None,
    ) -> list[ImagePromptStyleRecord]: ...

    async def count_active(self) -> dict[str, int]: ...

    async def get_by_id(self, style_id: str) -> ImagePromptStyleRecord | None: ...

    async def pick_rotating_style(
        self,
        *,
        user_id: UUID,
        kind: str,
        active_ids: list[str],
        exclude_ids: list[str] | None = None,
        batch_id: UUID | None = None,
    ) -> str | None: ...


class ImageRandomHistoryProtocol(Protocol):
    async def pick_least_used_value(
        self,
        *,
        kind: str,
        values: list[str],
        exclude: list[str] | None = None,
        batch_id: UUID | None = None,
        previous_batch_id: UUID | None = None,
        lock_key: str | None = None,
    ) -> str: ...


def _kind_value(kind: ImageKind | str) -> str:
    value = str(getattr(kind, "value", kind) or "").strip().lower()
    return "thumbnail" if value == "thumbnail" else "background"


class ImagePromptLibraryService:
    """Pick admin-curated prompt styles from a per-user rotation cycle."""

    def __init__(
        self,
        *,
        repo: ImagePromptStyleRepositoryProtocol,
        history: ImageRandomHistoryProtocol | None = None,
    ) -> None:
        self._repo = repo
        # Kept for backward-compatible construction; prompt rotation no longer
        # uses the global least-used table.
        self._history = history

    async def pick_style(
        self,
        *,
        user_id: UUID,
        kind: ImageKind | str,
        batch_id: UUID,
        exclude_ids: list[str] | None = None,
        previous_batch_id: UUID | None = None,
        text_mode: str | None = None,
        tag: str | None = None,
    ) -> ImagePromptStyleRecord:
        """Return one active style for the user's current prompt cycle.

        Every active style is used once per cycle in random order. When the
        cycle ends it wraps to a new cycle. Within a batch, already-used styles
        are excluded while alternatives remain.
        """
        del previous_batch_id  # per-user cycle replaces previous-batch avoidance
        kind_value = _kind_value(kind)
        active = await self._repo.list_active(
            kind=kind_value, text_mode=text_mode, tag=tag
        )
        if not active:
            raise ValidationError(
                empty_prompt_library_message(kind_value),
                details={"kind": kind_value, "source": "admin_library"},
            )

        chosen_id = await self._repo.pick_rotating_style(
            user_id=user_id,
            kind=kind_value,
            active_ids=[style.id for style in active],
            exclude_ids=exclude_ids,
            batch_id=batch_id,
        )
        if chosen_id:
            for style in active:
                if style.id == str(chosen_id):
                    return style
        return active[0]

    async def pick_paired_thumbnail(
        self,
        *,
        background_sort_order: int,
        exclude_ids: list[str] | None = None,
        text_mode: str | None = None,
    ) -> ImagePromptStyleRecord | None:
        """Return the thumbnail style paired with a background sort order.

        The current admin library imports background and thumbnail prompts as
        matched rows, so equal ``sort_order`` is the pair key. Returns ``None``
        when no matching active style exists or it was already used in this
        batch, allowing the caller to fall back to normal rotation.
        """
        active = await self._repo.list_active(
            kind="thumbnail", text_mode=text_mode
        )
        excluded = {str(value) for value in (exclude_ids or [])}
        for style in active:
            if int(style.sort_order) == int(background_sort_order) and style.id not in excluded:
                return style
        return None

    async def get_style(self, style_id: Any) -> ImagePromptStyleRecord | None:
        return await self._repo.get_by_id(str(style_id))

    async def force_regenerate_exclude_ids(
        self,
        *,
        kind: ImageKind | str,
        reference_prompts: list[str],
        similarity_threshold: float = 0.6,
        text_mode: str | None = None,
        tag: str | None = None,
    ) -> list[str]:
        """Style ids that would regenerate a near-identical prompt.

        Force regeneration must give the user a visibly new scene/car, not just
        a different row id from the same 11-33 row near-duplicate cluster.
        Excludes both the same main-subject cluster and prompts whose token
        similarity to any previous prompt is at or above the threshold.
        """
        references = [
            str(value or "").strip()
            for value in reference_prompts
            if str(value or "").strip()
        ]
        if not references:
            return []
        kind_value = _kind_value(kind)
        active = await self._repo.list_active(
            kind=kind_value, text_mode=text_mode, tag=tag
        )
        reference_signatures = {
            prompt_subject_signature(value) for value in references
        }
        reference_signatures.discard("")
        excluded: list[str] = []
        for style in active:
            style_text = str(style.prompt_text or "")
            same_subject = (
                prompt_subject_signature(style_text) in reference_signatures
            )
            if not same_subject:
                same_subject = any(
                    prompt_similarity(style_text, reference) >= similarity_threshold
                    for reference in references
                )
            if same_subject and style.id not in excluded:
                excluded.append(style.id)
        return excluded

    async def active_counts(self) -> dict[str, int]:
        return await self._repo.count_active()

    @staticmethod
    def resolve_text_template(
        style: ImagePromptStyleRecord,
        *,
        title: str = "",
        album: str = "",
        channel: str = "",
    ) -> str:
        """Resolve ``{title}`` / ``{album}`` / ``{channel}`` into display text."""
        template = str(style.text_template or "").strip() or "{title}"
        resolved = (
            template.replace("{title}", str(title or "").strip())
            .replace("{album}", str(album or "").strip())
            .replace("{channel}", str(channel or "").strip())
        )
        resolved = resolved.strip()
        return resolved or str(title or "").strip() or str(album or "").strip() or "NEW MUSIC"

    @staticmethod
    def style_summary(style: ImagePromptStyleRecord) -> dict[str, Any]:
        return {
            "id": style.id,
            "kind": style.kind,
            "name": style.name,
            "text_template": style.text_template,
        }
