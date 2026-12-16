"""Make admin/user image prompts safe for the job's target aspect ratio.

The admin image prompt library was authored for 16:9 long videos (for example
"in 16:9 widescreen format" or "Professional YouTube thumbnail, 16:9 aspect
ratio"). Reusing that text unchanged for a 1080x1920 reel contradicts the
provider's portrait resolution, so we rewrite only the aspect/resolution wording
while preserving the subject, scene, lighting, style and requested text.
"""

from __future__ import annotations

import re

_RESOLUTION_RE = re.compile(r"\b(\d{3,4})\s*[x×]\s*(\d{3,4})\b", re.IGNORECASE)

# Ordered most-specific first. Case-insensitive replacements preserve the rest
# of the prompt verbatim.
_PORTRAIT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b16\s*[:x/]\s*9\s+widescreen\s+format\b", re.IGNORECASE
        ),
        "9:16 vertical portrait format",
    ),
    (
        re.compile(
            r"\b16\s*[:x/]\s*9\s+widescreen\s+aspect\s+ratio\b", re.IGNORECASE
        ),
        "9:16 vertical aspect ratio",
    ),
    (
        re.compile(
            r"\b16\s*[:x/]\s*9\s+widescreen\s+(background\s+image|image|background|frame|composition|canvas)\b",
            re.IGNORECASE,
        ),
        r"9:16 vertical portrait \1",
    ),
    (
        re.compile(r"\b16\s*[:x/]\s*9\s+widescreen\b", re.IGNORECASE),
        "9:16 vertical portrait",
    ),
    (
        re.compile(r"\b16\s*[:x/]\s*9\s+aspect\s+ratio\b", re.IGNORECASE),
        "9:16 vertical aspect ratio",
    ),
    (
        re.compile(r"\bwide\s+16\s*[:x/]\s*9\s+frame\b", re.IGNORECASE),
        "tall 9:16 vertical frame",
    ),
    (
        re.compile(r"\b16\s*[:x/]\s*9\s+frame\b", re.IGNORECASE),
        "9:16 vertical frame",
    ),
    (
        re.compile(r"\b16\s*[:x/]\s*9\b", re.IGNORECASE),
        "9:16 vertical portrait",
    ),
    (
        re.compile(
            r"\blandscape(?=\s+(?:format|orientation|aspect|image|frame|background|composition|canvas)\b)",
            re.IGNORECASE,
        ),
        "portrait",
    ),
    (re.compile(r"\bwidescreen\b", re.IGNORECASE), "vertical portrait"),
    (
        re.compile(
            r"\bwide\s+cinematic\s+perspective\b", re.IGNORECASE
        ),
        "vertical cinematic perspective",
    ),
)

_LANDSCAPE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b9\s*[:x/]\s*16\s+vertical\s+portrait\s+format\b", re.IGNORECASE
        ),
        "16:9 widescreen format",
    ),
    (
        re.compile(
            r"\b9\s*[:x/]\s*16\s+vertical\s+aspect\s+ratio\b", re.IGNORECASE
        ),
        "16:9 widescreen aspect ratio",
    ),
    (
        re.compile(
            r"\b9\s*[:x/]\s*16\s+vertical\s+portrait\s+(background\s+image|image|background|frame|composition|canvas)\b",
            re.IGNORECASE,
        ),
        r"16:9 widescreen \1",
    ),
    (
        re.compile(r"\b9\s*[:x/]\s*16\s+vertical\s+portrait\b", re.IGNORECASE),
        "16:9 widescreen",
    ),
    (
        re.compile(r"\b9\s*[:x/]\s*16\s+vertical\s+aspect\s+ratio\b", re.IGNORECASE),
        "16:9 widescreen aspect ratio",
    ),
    (
        re.compile(r"\btall\s+9\s*[:x/]\s*16\s+vertical\s+frame\b", re.IGNORECASE),
        "wide 16:9 frame",
    ),
    (
        re.compile(r"\b9\s*[:x/]\s*16\s+vertical\s+frame\b", re.IGNORECASE),
        "16:9 frame",
    ),
    (
        re.compile(r"\b9\s*[:x/]\s*16\b", re.IGNORECASE),
        "16:9 widescreen",
    ),
    (
        re.compile(
            r"\bportrait(?=\s+(?:format|orientation|aspect|image|frame|background|composition|canvas)\b)",
            re.IGNORECASE,
        ),
        "landscape",
    ),
    (re.compile(r"\bvertical\s+portrait\b", re.IGNORECASE), "widescreen"),
)


def resolution_size(resolution: str | None) -> tuple[int, int] | None:
    text = str(resolution or "").strip().lower().replace(" ", "")
    match = _RESOLUTION_RE.search(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def prompt_orientation(resolution: str | None) -> str:
    size = resolution_size(resolution)
    if size is None:
        return "landscape"
    width, height = size
    if height > width:
        return "portrait"
    if width > height:
        return "landscape"
    return "square"


def adapt_prompt_for_resolution(prompt: str | None, resolution: str | None) -> str:
    """Rewrite fixed 16:9/9:16 wording to match the target orientation.

    A prompt without aspect wording is returned unchanged (the provider still
    receives the explicit portrait/landscape resolution). For known fixed-aspect
    phrases the copy is replaced in place with the same scene and only the
    orientation wording changed; explicit WxH sizes are rewritten to the target
    resolution.
    """
    text = str(prompt or "")
    if not text.strip():
        return text
    orientation = prompt_orientation(resolution)
    if orientation == "portrait":
        for pattern, replacement in _PORTRAIT_REPLACEMENTS:
            text = pattern.sub(replacement, text)
    elif orientation == "landscape":
        for pattern, replacement in _LANDSCAPE_REPLACEMENTS:
            text = pattern.sub(replacement, text)
    else:
        # Square: neutralise both odd aspect labels.
        for pattern, replacement in _PORTRAIT_REPLACEMENTS:
            text = pattern.sub(replacement, text)
        for pattern, replacement in _LANDSCAPE_REPLACEMENTS:
            text = pattern.sub(replacement, text)

    size = resolution_size(resolution)
    if size is not None:
        target = f"{size[0]}x{size[1]}"

        def _replace_resolution(match: re.Match[str]) -> str:
            width, height = int(match.group(1)), int(match.group(2))
            if width < 200 or height < 200:
                return match.group(0)
            return target

        text = _RESOLUTION_RE.sub(_replace_resolution, text)
    return text
