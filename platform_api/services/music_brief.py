"""Per-channel music brief: what a channel's songs should be about and sound like.

Custom mode used to combine a channel's production style with an unrelated story
seed and a randomly shuffled mood, so a bass channel could receive ballad lyrics.
A brief replaces both with one channel theme per batch and carries the Suno
controls (excluded styles, weights, duration, instrumental) that batches never
sent before.

Everything here is pure. The brief lives in ``channel_profiles.music_config`` and
is opt-in: a profile without ``enabled: true`` keeps the previous behaviour.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from platform_api.exceptions import ValidationError

VOCAL_MODE_HOOKS = "hooks"
VOCAL_MODE_MIXED = "mixed"
VOCAL_MODE_INSTRUMENTAL = "instrumental"
VOCAL_MODES = (VOCAL_MODE_HOOKS, VOCAL_MODE_MIXED, VOCAL_MODE_INSTRUMENTAL)

MIN_DURATION_SEC = 60
MAX_DURATION_SEC = 360
MAX_NEGATIVE_TAGS_CHARS = 1000
MAX_THEMES = 20
MAX_THEME_NAME_CHARS = 40
MAX_THEME_FIELD_CHARS = 120
MAX_HOOK_LINE_CHARS = 60

# Marks a mood text as a channel theme so the generic "avoid night-drive
# cliches" guard is not appended to a night-drive channel's own brief.
THEME_CONTEXT_PREFIX = "Channel theme:"


@dataclass(frozen=True, slots=True)
class MusicTheme:
    name: str
    setting: str = ""
    energy: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "setting": self.setting, "energy": self.energy}


DEFAULT_THEMES: tuple[MusicTheme, ...] = (
    MusicTheme("Night Drive", "empty highway, city lights", "steady and hypnotic"),
    MusicTheme("Subwoofer Test", "car audio, windows shaking", "slow, very heavy bass"),
    MusicTheme("Gym", "last set, heavy lift", "fast and aggressive"),
    MusicTheme("Muscle Car", "engine start, burnout", "hard and confident"),
    MusicTheme("Off-Road", "mud, jungle, mountain trail", "raw and pounding"),
    MusicTheme("Drift", "tunnel, tyre smoke", "quick and tense"),
    MusicTheme("Club", "packed floor, strobe lights", "big drops and chants"),
)

DEFAULT_NEGATIVE_TAGS = (
    "ballad, acoustic guitar, piano ballad, folk, lo-fi, soft romantic vocals, "
    "storytelling verses, spoken intro, long ambient intro, orchestral"
)


@dataclass(frozen=True, slots=True)
class SunoOptions:
    """Per-song Suno controls resolved from a brief."""

    instrumental: bool = False
    negative_tags: str | None = None
    style_weight: float | None = None
    weirdness_constraint: float | None = None
    variety: float | None = None
    duration: int | None = None


@dataclass(frozen=True, slots=True)
class MusicBrief:
    themes: tuple[MusicTheme, ...] = DEFAULT_THEMES
    vocal_mode: str = VOCAL_MODE_MIXED
    negative_tags: str = DEFAULT_NEGATIVE_TAGS
    style_weight: float | None = 0.75
    weirdness: float | None = 0.25
    variety: float | None = 0.0
    duration_sec: int | None = 180

    def theme_named(self, name: str | None) -> MusicTheme | None:
        key = str(name or "").strip().casefold()
        return next((t for t in self.themes if t.name.casefold() == key), None)

    def theme_for_key(self, key: str) -> MusicTheme:
        """Stable choice when no history is available."""
        digest = hashlib.sha256(str(key).encode("utf-8")).digest()
        return self.themes[int.from_bytes(digest[:8], "big") % len(self.themes)]

    def least_recent_theme(self, recent: Iterable[str]) -> MusicTheme:
        """Unused themes first, then the one used longest ago.

        ``recent`` is newest first.
        """
        last_seen: dict[str, int] = {}
        for index, name in enumerate(recent):
            last_seen.setdefault(str(name or "").strip().casefold(), index)
        unused = [t for t in self.themes if t.name.casefold() not in last_seen]
        if unused:
            return unused[0]
        return max(self.themes, key=lambda t: last_seen[t.name.casefold()])

    def is_instrumental(self, song_index: int) -> bool:
        if self.vocal_mode == VOCAL_MODE_INSTRUMENTAL:
            return True
        # Mixed keeps the first song vocal, then alternates.
        return self.vocal_mode == VOCAL_MODE_MIXED and int(song_index) % 2 == 1

    def suno_options(self, song_index: int, *, description_mode: bool = False) -> SunoOptions:
        instrumental = self.is_instrumental(song_index)
        if description_mode:
            # Suno accepts the remaining controls in custom mode only.
            return SunoOptions(instrumental=instrumental)
        return SunoOptions(
            instrumental=instrumental,
            negative_tags=self.negative_tags or None,
            style_weight=self.style_weight,
            weirdness_constraint=self.weirdness,
            variety=self.variety,
            duration=self.duration_sec,
        )


def _compact(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _fail(field: str, message: str) -> ValidationError:
    return ValidationError(message, details={"field": f"music_config.{field}"})


def _unit(raw: dict[str, Any], field: str, default: float | None) -> float | None:
    if field not in raw:
        return default
    value = raw[field]
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise _fail(field, f"{field} must be a number between 0 and 1.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise _fail(field, f"{field} must be a number between 0 and 1.") from None
    if not 0 <= number <= 1:
        raise _fail(field, f"{field} must be between 0 and 1.")
    return round(number, 2)


def _themes(value: Any) -> tuple[MusicTheme, ...]:
    if value is None:
        return DEFAULT_THEMES
    if not isinstance(value, (list, tuple)):
        raise _fail("themes", "Themes must be a list.")
    themes: list[MusicTheme] = []
    seen: set[str] = set()
    for item in value:
        source = item if isinstance(item, dict) else {"name": item}
        name = _compact(source.get("name"))
        if not name:
            continue
        if len(name) > MAX_THEME_NAME_CHARS:
            raise _fail("themes", f"Keep theme names within {MAX_THEME_NAME_CHARS} characters.")
        if name.casefold() in seen:
            continue
        seen.add(name.casefold())
        known = next((t for t in DEFAULT_THEMES if t.name.casefold() == name.casefold()), None)
        setting = _compact(source.get("setting")) or (known.setting if known else "")
        energy = _compact(source.get("energy")) or (known.energy if known else "")
        if max(len(setting), len(energy)) > MAX_THEME_FIELD_CHARS:
            raise _fail("themes", f"Keep theme details within {MAX_THEME_FIELD_CHARS} characters.")
        themes.append(MusicTheme(name=name, setting=setting, energy=energy))
    if not themes:
        raise _fail("themes", "Add at least one theme.")
    if len(themes) > MAX_THEMES:
        raise _fail("themes", f"Use {MAX_THEMES} themes or fewer.")
    return tuple(themes)


def _parse(raw: dict[str, Any]) -> MusicBrief:
    vocal_mode = str(raw.get("vocal_mode") or VOCAL_MODE_MIXED).strip().lower()
    if vocal_mode not in VOCAL_MODES:
        raise _fail("vocal_mode", f"Vocal mode must be one of: {', '.join(VOCAL_MODES)}.")

    negative = (
        _compact(raw["negative_tags"]) if "negative_tags" in raw else DEFAULT_NEGATIVE_TAGS
    )
    if len(negative) > MAX_NEGATIVE_TAGS_CHARS:
        raise _fail(
            "negative_tags",
            f"Keep excluded styles within {MAX_NEGATIVE_TAGS_CHARS} characters.",
        )

    duration: int | None = 180
    if "duration_sec" in raw:
        value = raw["duration_sec"]
        if value is None or value == "" or value == 0:
            duration = None
        else:
            try:
                duration = int(value)
            except (TypeError, ValueError):
                raise _fail("duration_sec", "Song length must be a whole number.") from None
            if not MIN_DURATION_SEC <= duration <= MAX_DURATION_SEC:
                raise _fail(
                    "duration_sec",
                    f"Song length must be {MIN_DURATION_SEC}-{MAX_DURATION_SEC} seconds.",
                )

    return MusicBrief(
        themes=_themes(raw.get("themes")),
        vocal_mode=vocal_mode,
        negative_tags=negative,
        style_weight=_unit(raw, "style_weight", 0.75),
        weirdness=_unit(raw, "weirdness", 0.25),
        variety=_unit(raw, "variety", 0.0),
        duration_sec=duration,
    )


def normalize_music_config(raw: Any) -> dict[str, Any]:
    """Validate a client payload and return the canonical stored shape."""
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, dict):
        raise _fail("", "The music brief must be an object.")
    brief = _parse(raw)
    return {
        "enabled": raw.get("enabled") is True,
        "themes": [theme.to_dict() for theme in brief.themes],
        "vocal_mode": brief.vocal_mode,
        "negative_tags": brief.negative_tags,
        "style_weight": brief.style_weight,
        "weirdness": brief.weirdness,
        "variety": brief.variety,
        "duration_sec": brief.duration_sec,
    }


def brief_from_config(raw: Any) -> MusicBrief | None:
    """Return the active brief, or ``None`` when the channel has not enabled one."""
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None
    return _parse(raw)


# ---------------------------------------------------------------------------
# Prompt text
# ---------------------------------------------------------------------------


def _theme_facts(theme: MusicTheme) -> str:
    parts = [theme.name]
    if theme.setting:
        parts.append(f"Setting: {theme.setting}")
    if theme.energy:
        parts.append(f"Energy: {theme.energy}")
    return ". ".join(parts) + "."


def theme_writing_context(theme: MusicTheme) -> str:
    """Mood replacement used for title and album naming."""
    return (
        f"{THEME_CONTEXT_PREFIX} {_theme_facts(theme)} "
        "Names should fit a bass-heavy club release: short, physical and energetic. "
        "No romance, heartbreak, loneliness or family stories."
    )


def is_theme_context(text: str | None) -> bool:
    return str(text or "").lstrip().startswith(THEME_CONTEXT_PREFIX)


def build_brief_lyrics_prompts(
    *,
    theme: MusicTheme,
    style_description: str = "",
    language_policy: str = "",
    avoid_titles: Sequence[str] = (),
    avoid_openings: Sequence[str] = (),
    avoid_prompts: Sequence[str] = (),
    retry_feedback: str = "",
) -> tuple[str, str]:
    """Prompts for the short Suno-lyrics description of a hook-first bass track."""
    system = (
        "You write ONE short prompt for Suno's lyrics-generation API. "
        "The track is bass-heavy club music and the sound is sent separately. "
        "Return ONLY the prompt text - no quotes, markdown, labels, or explanation - "
        "maximum 180 characters. "
        "Ask for one chant-like hook of 2 to 6 words, repeated, plus at most 4 other "
        "short lines. No story, no character, no romance, no verses. "
        "Do not use artist or producer names. "
        "Never reuse a hook or title from the avoid lists."
    )
    parts = [f"Theme:\n{_theme_facts(theme)}"]
    style = _compact(style_description)[:900]
    if style:
        parts.append(f"Music style (for fit only; do not copy production notes):\n{style}")
    if language_policy.strip():
        parts.append(f"Language:\n{language_policy.strip()}")
    for label, values, limit in (
        ("Recent titles to avoid", avoid_titles, 25),
        ("Recent hooks to avoid", avoid_openings, 15),
        ("Previous prompts to avoid", avoid_prompts, 12),
    ):
        cleaned = [_compact(v) for v in values if _compact(v)][:limit]
        if cleaned:
            parts.append(f"{label}:\n" + "; ".join(cleaned))
    if retry_feedback.strip():
        parts.append(f"CORRECTION REQUIRED:\n{retry_feedback.strip()}")
    parts.append("Write the <=180 character lyrics prompt now.")
    return system, "\n\n".join(parts)


def build_brief_song_description(
    description: str, *, theme: MusicTheme, negative_tags: str = "", song_index: int = 0
) -> str:
    """Simple-mode description with the theme first.

    Suno's description field is capped, so anything appended to a long style
    prompt can be cut off. Theme and exclusions therefore lead.
    """
    openings = (
        "Start on the main hook.",
        "Start on the drop.",
        "Start with full bass and a chant.",
        "Start on a short riser into the drop.",
    )
    lead = [
        f"Theme: {_theme_facts(theme)}",
        openings[int(song_index) % len(openings)],
        "Short repeated vocal hook, no story verses, no long intro.",
    ]
    if negative_tags.strip():
        lead.append(f"Avoid: {_compact(negative_tags)}.")
    return " ".join(lead) + (f"\n\n{description.strip()}" if description.strip() else "")


_HEADER = re.compile(r"^\[[^\]]+\]$")


def _hook_lines(lyrics: str) -> list[str]:
    in_hook = False
    hook: list[str] = []
    everything: list[str] = []
    for raw in str(lyrics or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _HEADER.match(line):
            header = line.casefold()
            in_hook = ("chorus" in header and "pre" not in header) or "hook" in header
            continue
        if len(line) > MAX_HOOK_LINE_CHARS:
            continue
        everything.append(line)
        if in_hook:
            hook.append(line)
    out: list[str] = []
    seen: set[str] = set()
    for line in hook or everything:
        key = line.casefold()
        if key not in seen:
            seen.add(key)
            out.append(line)
        if len(out) == 2:
            break
    return out


def arrange_hook_first_lyrics(lyrics: str) -> str:
    """Rebuild lyrics so the hook opens the song and a drop follows it.

    Suno's lyrics API picks its own layout and often opens with a verse. Returns
    an empty string when no usable hook line exists, so the caller can retry.
    """
    lines = _hook_lines(lyrics)
    if not lines:
        return ""
    hook = "\n".join(["[Hook]", *lines])
    return "\n\n".join(
        [hook, "[Build]", "[Drop]", hook, "[Break]", "[Build]", "[Drop]", "[Outro]"]
    )


def thumbnail_theme_text(theme: MusicTheme) -> str:
    name = theme.name.upper()
    return name if "BASS" in name or "SUBWOOFER" in name else f"{name} BASS"


def apply_thumbnail_theme(prompt: str, theme: MusicTheme) -> str:
    """Override text baked into a shared library prompt with the video's theme."""
    text = thumbnail_theme_text(theme)
    return (
        f"{str(prompt or '').strip()}\n\n"
        "TEXT OVERRIDE: ignore every title, slogan and brand name requested above. "
        f'The only text in the image is exactly "{text}". '
        "Keep the typography style, colours and layout described above."
    ).strip()
