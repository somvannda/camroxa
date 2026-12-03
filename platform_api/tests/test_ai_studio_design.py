"""Composition design agent tests."""

from __future__ import annotations

import json
from typing import Any

import pytest

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    design_composition,
    parse_design_content,
    validate_design,
)
from platform_api.ai.studio.agents.prompt import CreativeBrief
from platform_api.exceptions import ExternalServiceError

CAPABILITIES = {
    "nodeTypes": [
        {"id": "media"},
        {"id": "effects"},
        {"id": "particles"},
        {"id": "skia-text"},
    ],
    "spectrums": {"types": ["Circle", "Bars", "Custom", "Image"]},
}

VALID_DESIGN = {
    "canvas": {"width": 1920, "height": 1080, "aspect": "16:9", "fps": 30},
    "background": "#05070d",
    "layers": [
        {
            "id": "background",
            "name": "Background",
            "role": "background",
            "nodeKind": "media",
            "order": 0,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
            "asset": "Neon city",
        },
        {
            "id": "hero",
            "name": "Hero car",
            "role": "hero",
            "nodeKind": "media",
            "order": 1,
            "rect": {"x": 0.22, "y": 0.12, "width": 0.56, "height": 0.68},
            "asset": "Black car",
        },
        {
            "id": "spectrum",
            "name": "Bass ring",
            "role": "spectrum",
            "nodeKind": "effects",
            "order": 2,
            "rect": {"x": 0.3, "y": 0.35, "width": 0.4, "height": 0.4},
        },
        {
            "id": "particles",
            "name": "Sparks",
            "role": "particles",
            "nodeKind": "particles",
            "order": 3,
            "rect": {"x": 0, "y": 0, "width": 1, "height": 1},
        },
    ],
    "palette": ["#8B5CF6", "#06B6D4"],
    "spectrum": {
        "type": "Circle",
        "rect": {"x": 0.3, "y": 0.35, "width": 0.4, "height": 0.4},
        "bands": 64,
        "colors": ["#8B5CF6", "#06B6D4"],
        "mirror": False,
        "draw": "Line",
    },
    "effects": ["Glow", "Particles"],
    "audioReactive": True,
    "notes": ["Keep the hero centered"],
}


class FakeGateway:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"choices": [{"message": {"content": self.content}}]}


def test_parse_and_validate_design() -> None:
    design = parse_design_content(json.dumps(VALID_DESIGN))
    assert isinstance(design, CompositionDesign)
    assert [layer.id for layer in design.layers] == [
        "background",
        "hero",
        "spectrum",
        "particles",
    ]
    assert design.spectrum is not None
    assert design.spectrum.type == "Circle"
    assert validate_design(design, CAPABILITIES).layers[0].asset == "Neon city"


def test_rejects_unknown_native_node_kind() -> None:
    payload = json.loads(json.dumps(VALID_DESIGN))
    payload["layers"][0]["nodeKind"] = "magic-layer"
    design = parse_design_content(json.dumps(payload))
    with pytest.raises(ExternalServiceError):
        validate_design(design, CAPABILITIES)


def test_rejects_unknown_spectrum_type_and_bounds() -> None:
    payload = json.loads(json.dumps(VALID_DESIGN))
    payload["spectrum"]["type"] = "Radial"
    with pytest.raises(ExternalServiceError):
        validate_design(parse_design_content(json.dumps(payload)), CAPABILITIES)

    payload = json.loads(json.dumps(VALID_DESIGN))
    payload["layers"][1]["rect"] = {"x": 0.8, "y": 0.1, "width": 0.5, "height": 0.4}
    with pytest.raises(ExternalServiceError):
        validate_design(parse_design_content(json.dumps(payload)), CAPABILITIES)


@pytest.mark.asyncio
async def test_design_agent_uses_brief_and_capabilities() -> None:
    gateway = FakeGateway(json.dumps(VALID_DESIGN))
    brief = CreativeBrief(
        style="Cyberpunk EDM",
        subject="Black futuristic supercar",
        spectrum="Circle",
        audio_reactive=True,
    )
    design = await design_composition(
        brief=brief,
        capabilities=CAPABILITIES,
        gateway=gateway,
        options={"aspect": "16:9"},
    )
    assert design.layers[2].role == "spectrum"
    call = gateway.calls[0]
    assert call["prefer_json"] is True
    user_content = call["messages"][1]["content"]
    assert "Cyberpunk EDM" in user_content
    assert "effects" in user_content
    assert "Circle" in user_content


@pytest.mark.asyncio
async def test_design_agent_receives_recipes_and_applies_the_chosen_one() -> None:
    payload = json.loads(json.dumps(VALID_DESIGN))
    payload["recipe"] = "split_stage"
    gateway = FakeGateway(json.dumps(payload))
    brief = CreativeBrief(style="Cyberpunk EDM", subject="Car", spectrum="Circle")

    design = await design_composition(
        brief=brief,
        capabilities=CAPABILITIES,
        gateway=gateway,
    )

    assert design.recipe == "split_stage"
    assert design.spectrum is not None
    assert design.spectrum.type == "Bars"
    assert design.spectrum.bands == 64
    assert design.effects == ["Color correction", "Vignette", "Glow"]

    user_payload = json.loads(gateway.calls[0]["messages"][1]["content"])
    assert any(entry["id"] == "split_stage" for entry in user_payload["recipes"])


@pytest.mark.asyncio
async def test_modify_mode_asks_the_agent_to_reuse_existing_names() -> None:
    gateway = FakeGateway(json.dumps(VALID_DESIGN))
    brief = CreativeBrief(style="Cyberpunk EDM", subject="Car", spectrum="Circle")
    await design_composition(
        brief=brief,
        capabilities=CAPABILITIES,
        gateway=gateway,
        mode="modify",
    )
    system = gateway.calls[0]["messages"][0]["content"]
    assert "EDIT MODE" in system
    assert "reuse the existing layer and node names" in system


@pytest.mark.asyncio
async def test_generate_mode_has_no_edit_instruction() -> None:
    gateway = FakeGateway(json.dumps(VALID_DESIGN))
    brief = CreativeBrief(style="Cyberpunk EDM", subject="Car", spectrum="Circle")
    await design_composition(
        brief=brief,
        capabilities=CAPABILITIES,
        gateway=gateway,
        mode="generate",
    )
    system = gateway.calls[0]["messages"][0]["content"]
    assert "EDIT MODE" not in system
