"""Per-provider transparency capability.

Transparency is only requested from providers that can honour it. Everywhere
else the asset is generated opaque and the result is disclosed as
``transparency: "unsupported"`` instead of pretending the cut-out worked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from platform_api.ai.registry import get_image_model_spec

NOT_REQUESTED = "not_requested"
SUPPORTED = "supported"
UNSUPPORTED = "unsupported"

_TRANSPARENT_BACKGROUND = re.compile(r"transparent\s+background", re.IGNORECASE)
_OPAQUE_BACKGROUND = "solid dark studio background"


@dataclass(frozen=True, slots=True)
class TransparencySupport:
    supported: bool
    param: str | None = None
    value: Any = None
    note: str = ""


_OPENAI_TRANSPARENT = TransparencySupport(
    supported=True,
    param="background",
    value="transparent",
    note="OpenAI Images API background=transparent",
)

# Canonical (provider, api model id) pairs known to produce alpha.
_BY_MODEL: dict[tuple[str, str], TransparencySupport] = {
    ("openai", "gpt-image-1-mini"): _OPENAI_TRANSPARENT,
    ("openai", "gpt-image-1"): _OPENAI_TRANSPARENT,
    ("openai", "gpt-image-1.5"): _OPENAI_TRANSPARENT,
    ("openai", "gpt-image-2"): _OPENAI_TRANSPARENT,
    # SLAI exposes the same OpenAI image contract; verified to return RGBA PNGs
    # when background=transparent is sent.
    ("slai", "cx/gpt-image-2.5"): _OPENAI_TRANSPARENT,
}

_UNSUPPORTED = TransparencySupport(supported=False, note="no alpha output")


def _canonical_model(provider: str, model: str | None) -> str:
    spec = get_image_model_spec(provider, model or "")
    return spec.api_id if spec is not None else (model or "")


def resolve_transparency(
    provider: str,
    model: str | None,
) -> TransparencySupport:
    return _BY_MODEL.get(
        (provider.strip().lower(), _canonical_model(provider, model)),
        _UNSUPPORTED,
    )


def request_transparency(
    *,
    provider: str,
    model: str | None,
    requested: bool,
) -> tuple[dict[str, Any], bool, str]:
    """Return (provider extra params, actual transparency, status)."""
    if not requested:
        return {}, False, NOT_REQUESTED
    support = resolve_transparency(provider, model)
    if support.supported and support.param:
        return {support.param: support.value}, True, SUPPORTED
    return {}, False, UNSUPPORTED


def adjust_prompt_for_transparency(prompt: str, *, supported: bool) -> str:
    """Do not ask for alpha from a model that always returns an opaque image."""
    if supported:
        return prompt
    return _TRANSPARENT_BACKGROUND.sub(_OPAQUE_BACKGROUND, prompt)
