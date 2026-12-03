"""Per-provider transparency capability tests."""

from __future__ import annotations

from platform_api.ai.providers.image.openai import build_openai_image_payload
from platform_api.ai.studio.transparency import (
    NOT_REQUESTED,
    SUPPORTED,
    UNSUPPORTED,
    adjust_prompt_for_transparency,
    request_transparency,
    resolve_transparency,
)


def test_openai_image_models_support_alpha() -> None:
    for model in ("gpt-image-1", "gpt-image-1-mini", "gpt-image-1.5", "gpt-image-2"):
        support = resolve_transparency("openai", model)
        assert support.supported is True
        extra, actual, status = request_transparency(
            provider="openai",
            model=model,
            requested=True,
        )
        assert extra == {"background": "transparent"}
        assert actual is True
        assert status == SUPPORTED


def test_slai_gpt_image_supports_alpha() -> None:
    support = resolve_transparency("slai", "cx/gpt-image-2.5")
    assert support.supported is True
    extra, actual, status = request_transparency(
        provider="slai",
        model="cx/gpt-image-2.5",
        requested=True,
    )
    assert extra == {"background": "transparent"}
    assert actual is True
    assert status == SUPPORTED


def test_fal_models_do_not_claim_alpha() -> None:
    for model in ("flux-schnell", "flux-dev", "flux-pro"):
        support = resolve_transparency("fal", model)
        assert support.supported is False
        extra, actual, status = request_transparency(
            provider="fal",
            model=model,
            requested=True,
        )
        assert extra == {}
        assert actual is False
        assert status == UNSUPPORTED


def test_not_requested_never_adds_payload() -> None:
    extra, actual, status = request_transparency(
        provider="openai",
        model="gpt-image-1",
        requested=False,
    )
    assert extra == {}
    assert actual is False
    assert status == NOT_REQUESTED


def test_unknown_provider_is_conservative() -> None:
    _, actual, status = request_transparency(
        provider="mystery",
        model="whatever",
        requested=True,
    )
    assert actual is False
    assert status == UNSUPPORTED


def test_prompt_stops_requesting_alpha_when_unsupported() -> None:
    prompt = "Hero car, isolated on a transparent background, studio lighting"
    adjusted = adjust_prompt_for_transparency(prompt, supported=False)
    assert "transparent" not in adjusted.casefold()
    assert "solid dark studio background" in adjusted
    assert adjust_prompt_for_transparency(prompt, supported=True) == prompt


def test_openai_payload_only_adds_background_for_image_models() -> None:
    payload = build_openai_image_payload(
        prompt="A hero car",
        model="gpt-image-1",
        width=1024,
        height=1024,
        background="transparent",
    )
    assert payload["background"] == "transparent"

    opaque = build_openai_image_payload(
        prompt="A hero car",
        model="gpt-image-1",
        width=1024,
        height=1024,
    )
    assert "background" not in opaque

    legacy = build_openai_image_payload(
        prompt="A hero car",
        model="dall-e-3",
        width=1024,
        height=1024,
        background="transparent",
    )
    assert "background" not in legacy
    assert legacy["response_format"] == "b64_json"
