"""A song description that carries its complete Suno setup.

A description row normally holds style text only, so the lyric layout, excluded
styles and sliders that shaped a good test song were lost when it was reused.
``music_descriptions.suno_recipe`` keeps them together. Picking such a
description replays the same request with a new hook per song.

Suno has no seed: the same recipe gives the same kind of song, not the same audio.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from platform_api.services.music_brief import MusicTheme, SunoOptions, hook_lines

logger = logging.getLogger(__name__)

HOOK = "{hook}"
HOOK_LINE = "{hook_line}"


@dataclass(frozen=True, slots=True)
class SunoRecipe:
    layout: str
    negative_tags: str = ""
    style_weight: float | None = None
    weirdness: float | None = None

    def suno_options(self) -> SunoOptions:
        """Custom-mode controls. The layout travels in the lyrics field, so a
        recipe song is never sent as instrumental."""
        return SunoOptions(
            negative_tags=self.negative_tags or None,
            style_weight=self.style_weight,
            weirdness_constraint=self.weirdness,
        )


def _unit(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value <= 1 else None


def parse_recipe(raw: Any) -> SunoRecipe | None:
    """Return the stored recipe, or ``None`` for an ordinary description."""
    if not isinstance(raw, dict) or not raw:
        return None
    layout = str(raw.get("layout") or "").strip()
    if HOOK not in layout:
        logger.warning("Ignoring a Suno recipe whose layout has no %s placeholder.", HOOK)
        return None
    return SunoRecipe(
        layout=layout,
        negative_tags=" ".join(str(raw.get("negative_tags") or "").split()),
        style_weight=_unit(raw.get("style_weight")),
        weirdness=_unit(raw.get("weirdness")),
    )


def render_layout(layout: str, lyrics: str) -> str:
    """Put this song's own hook into the layout; empty when there is no hook."""
    lines = hook_lines(lyrics)
    if not lines:
        return ""
    return layout.replace(HOOK_LINE, lines[0]).replace(HOOK, "\n".join(lines))


def recipe_theme(key: str) -> MusicTheme:
    """Theme for the hook when the channel has no music brief of its own."""
    from platform_api.services.music_brief import MusicBrief

    return MusicBrief().theme_for_key(key)
