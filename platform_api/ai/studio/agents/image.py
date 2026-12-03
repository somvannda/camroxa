"""Deterministic image-asset prompt agent.

No model call: the creative brief already contains the intent, so asset prompts,
negative prompts, aspect and resolution are derived locally. Transparency is an
intent here; provider capability filtering happens later in the asset pipeline.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.ai.studio.models import AiStudioAssetTask

MAX_ASSET_SIDE = 2048
DEFAULT_SQUARE_SIDE = 1024

ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1, 1),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "4:5": (4, 5),
    "5:4": (5, 4),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "21:9": (21, 9),
}

RESOLUTION_SIDES: dict[str, int] = {
    "480": 480,
    "540": 540,
    "720": 720,
    "1080": 1080,
    "1440": 1440,
    "2160": 2160,
    "2k": 1440,
    "4k": 2160,
}

BASE_NEGATIVE = (
    "text",
    "watermark",
    "logo",
    "signature",
    "user interface",
    "frame",
    "border",
    "low quality",
    "blurry",
    "deformed",
)

TRANSPARENT_NEGATIVE = (
    "background scenery",
    "backdrop",
    "floor",
    "ground shadow",
    "cast shadow",
    "reflection",
    "pedestal",
    "gradient background",
)

BACKGROUND_HINTS = (
    "wide background plate",
    "no text",
    "seamless edges",
    "cinematic lighting",
    "high detail",
)

SUBJECT_HINTS = (
    "isolated subject",
    "centered composition",
    "clean edges",
    "studio lighting",
    "high detail",
)


class _ImageBase(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        alias_generator=to_camel,
        extra="ignore",
    )


class AssetSpec(_ImageBase):
    name: str
    category: str = "object"
    prompt: str = ""
    negative_prompt: str = ""
    aspect: str = "16:9"
    width: int = 1920
    height: int = 1080
    transparent: bool = False
    notes: list[str] = Field(default_factory=list)


def _canvas_aspect(design: CompositionDesign) -> str:
    declared = (design.canvas.aspect or "").strip()
    if declared in ASPECT_RATIOS:
        return declared
    width = max(1, int(design.canvas.width))
    height = max(1, int(design.canvas.height))
    for label, (aw, ah) in ASPECT_RATIOS.items():
        if abs(width / height - aw / ah) <= 0.01:
            return label
    return "16:9"


def _longest_side(options: dict[str, Any], design: CompositionDesign) -> int:
    raw = str(options.get("resolution") or "").strip().lower()
    side = RESOLUTION_SIDES.get(raw)
    if side is None and raw.isdigit():
        side = int(raw)
    if side is None:
        side = max(int(design.canvas.width), int(design.canvas.height))
    return max(256, min(MAX_ASSET_SIDE, side))


def resolve_dimensions(
    *,
    aspect: str,
    options: dict[str, Any],
    design: CompositionDesign,
) -> tuple[int, int, str]:
    """Return (width, height, aspect) capped to the asset budget."""
    chosen_aspect = str(options.get("aspect") or "").strip()
    if chosen_aspect not in ASPECT_RATIOS:
        chosen_aspect = aspect if aspect in ASPECT_RATIOS else _canvas_aspect(design)

    longest = _longest_side(options, design)
    ratio_w, ratio_h = ASPECT_RATIOS[chosen_aspect]
    if ratio_w == ratio_h:
        longest = min(longest, MAX_ASSET_SIDE)
        return longest, longest, chosen_aspect
    if ratio_w > ratio_h:
        width = longest
        height = max(1, round(longest * ratio_h / ratio_w))
    else:
        height = longest
        width = max(1, round(longest * ratio_w / ratio_h))
    return width, height, chosen_aspect


def _unique_segments(segments: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for segment in segments:
        compact = " ".join(str(segment or "").split()).strip(" ,")
        if not compact:
            continue
        key = compact.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(compact)
    return result


def build_prompt(
    *,
    name: str,
    category: str,
    intent: str,
    transparent: bool,
    brief: CreativeBrief,
) -> str:
    background = category == "background"
    segments = [name, intent]
    if background:
        segments.extend([brief.background, brief.style, brief.mood or ""])
        segments.extend(BACKGROUND_HINTS)
    else:
        segments.extend([brief.subject, brief.style, brief.mood or ""])
        segments.extend(SUBJECT_HINTS)
        if transparent:
            segments.append(
                "isolated on a transparent background, full subject visible, "
                "clean cut edges, no shadow, no reflections"
            )
    return ", ".join(_unique_segments(segments))


def build_negative_prompt(*, transparent: bool) -> str:
    segments = list(BASE_NEGATIVE)
    if transparent:
        segments.extend(TRANSPARENT_NEGATIVE)
    return ", ".join(_unique_segments(segments))


def build_asset_spec(
    *,
    name: str,
    category: str,
    intent: str,
    transparent: bool,
    brief: CreativeBrief,
    design: CompositionDesign,
    options: dict[str, Any] | None = None,
) -> AssetSpec:
    options = options or {}
    width, height, aspect = resolve_dimensions(
        aspect=_canvas_aspect(design),
        options=options,
        design=design,
    )
    is_background = category == "background"
    return AssetSpec(
        name=name,
        category=category,
        prompt=build_prompt(
            name=name,
            category=category,
            intent=intent,
            transparent=transparent,
            brief=brief,
        ),
        negative_prompt=build_negative_prompt(transparent=transparent),
        aspect=aspect,
        width=width,
        height=height,
        transparent=transparent and not is_background,
    )


def enrich_asset_tasks(
    tasks: list[AiStudioAssetTask],
    *,
    brief: CreativeBrief,
    design: CompositionDesign,
    options: dict[str, Any] | None = None,
) -> list[AiStudioAssetTask]:
    """Apply prompt/aspect/resolution/transparency intent to planned assets."""
    for task in tasks:
        spec = build_asset_spec(
            name=task.name,
            category=task.category,
            intent=task.prompt or task.name,
            transparent=task.transparent,
            brief=brief,
            design=design,
            options=options,
        )
        task.prompt = spec.prompt
        task.negative_prompt = spec.negative_prompt
        task.aspect = spec.aspect
        task.width = spec.width
        task.height = spec.height
        task.transparent = spec.transparent
    return tasks
