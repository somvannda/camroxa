"""Reference analysis tests."""

from __future__ import annotations

import json

import pytest

from platform_api.ai.providers.vision.gateway import VisionDescription
from platform_api.ai.studio.agents.reference import (
    APPROXIMATION_NOTES,
    ReferenceAnalysis,
    analysis_to_context,
    analyze_reference,
    approximation_notes,
    parse_analysis,
)
from platform_api.exceptions import ExternalServiceError

PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII="
)

ANALYSIS = {
    "summary": "Dark stage with a circular spectrum and centred title",
    "background": "Near-black with a faint city skyline",
    "layout": "Title above a centred ring",
    "layers": [
        {
            "name": "Background",
            "kind": "background",
            "description": "Dark photograph of a skyline",
            "position": "full frame",
            "colors": ["#05070d"],
            "text": None,
            "confidence": 0.9,
        },
        {
            "name": "Spectrum",
            "kind": "spectrum",
            "description": "Circular ring with pink and cyan bars",
            "position": "centred",
            "colors": ["#F72585", "#06B6D4"],
            "text": None,
            "confidence": 0.8,
        },
        {
            "name": "Artist",
            "kind": "text",
            "description": "Sans-serif title",
            "position": "lower third",
            "colors": ["#ffffff"],
            "text": "ARTIST",
            "confidence": 0.7,
        },
    ],
    "palette": ["#F72585", "#06B6D4", "#05070d"],
    "typography": "Bold geometric sans",
    "spectrumType": "Circle",
    "effects": ["Bloom"],
    "limitations": ["Exact font is not identifiable"],
}


class FakeVision:
    def __init__(self, contents: list[str]) -> None:
        self.contents = contents
        self.calls: list[dict] = []

    async def describe(self, **kwargs) -> VisionDescription:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        return VisionDescription(
            content=self.contents[index],
            provider="openai",
            model="gpt-4o-mini",
        )


def test_parse_analysis_clamps_and_normalises() -> None:
    payload = json.loads(json.dumps(ANALYSIS))
    payload["summary"] = "  " + "x" * 900
    payload["layers"][0]["confidence"] = 4
    analysis = parse_analysis(json.dumps(payload))
    assert isinstance(analysis, ReferenceAnalysis)
    assert len(analysis.summary) == 400
    assert analysis.layers[0].confidence == 1.0
    assert analysis.layers[2].text == "ARTIST"


def test_parse_analysis_strips_markdown_fences() -> None:
    analysis = parse_analysis("```json\n" + json.dumps(ANALYSIS) + "\n```")
    assert analysis.spectrum_type == "Circle"


@pytest.mark.asyncio
async def test_analysis_repairs_invalid_json_once() -> None:
    vision = FakeVision(["not json", json.dumps(ANALYSIS)])
    analysis = await analyze_reference(
        gateway=vision,
        image_data_url=PNG_DATA_URL,
        prompt="Rebuild this reference",
    )
    assert len(vision.calls) == 2
    assert "previous response was invalid" in vision.calls[1]["prompt"]
    assert analysis.layers


@pytest.mark.asyncio
async def test_analysis_fails_after_retries() -> None:
    vision = FakeVision(["nope"])
    with pytest.raises(ExternalServiceError):
        await analyze_reference(
            gateway=vision,
            image_data_url=PNG_DATA_URL,
            prompt="Rebuild",
            max_attempts=2,
        )
    assert len(vision.calls) == 2


@pytest.mark.asyncio
async def test_empty_analysis_is_rejected() -> None:
    vision = FakeVision(["{}"])
    with pytest.raises(ExternalServiceError):
        await analyze_reference(
            gateway=vision,
            image_data_url=PNG_DATA_URL,
            prompt="Rebuild",
            max_attempts=1,
        )


def test_context_and_disclosure() -> None:
    analysis = parse_analysis(json.dumps(ANALYSIS))
    context = analysis_to_context(analysis)
    assert context["spectrumType"] == "Circle"
    assert context["layers"][1]["kind"] == "spectrum"

    notes = approximation_notes(analysis)
    assert notes[0] == APPROXIMATION_NOTES
    assert "Exact font is not identifiable" in notes
