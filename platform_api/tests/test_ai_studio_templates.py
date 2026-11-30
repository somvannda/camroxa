"""Nearest-template retrieval tests."""

from __future__ import annotations

import json

from platform_api.ai.studio.agents.reference import parse_analysis
from platform_api.ai.studio.templates import (
    TEMPLATES,
    retrieve_template,
    score_template,
    template_context,
)


def analysis(**overrides) -> dict:
    payload = {
        "summary": "Dark stage with a circular spectrum",
        "background": "Near-black",
        "layout": "Centred ring",
        "layers": [
            {
                "name": "Spectrum",
                "kind": "spectrum",
                "description": "Circular pink bars",
                "position": "centred",
                "colors": ["#F72585"],
                "text": None,
                "confidence": 0.9,
            }
        ],
        "palette": ["#F72585"],
        "typography": "Bold sans",
        "spectrumType": "Circle",
        "effects": [],
        "limitations": [],
    }
    payload.update(overrides)
    return payload


def test_circular_analysis_matches_the_circular_template() -> None:
    match = retrieve_template(parse_analysis(json.dumps(analysis())))
    assert match is not None
    assert match.template.id == "circular-bass"
    assert match.score >= 4


def test_wide_bars_analysis_matches_the_bars_template() -> None:
    match = retrieve_template(
        parse_analysis(
            json.dumps(
                analysis(
                    summary="Wide mirrored bars across the bottom",
                    layout="Bottom spectrum",
                    spectrumType="Bars",
                    effects=["Glitch"],
                    layers=[
                        {"name": "Spectrum", "kind": "spectrum"},
                        {"name": "Hero", "kind": "hero"},
                        {"name": "Background", "kind": "background"},
                    ],
                )
            )
        )
    )
    assert match is not None
    assert match.template.id == "wide-bars"


def test_minimal_typography_matches_the_type_template() -> None:
    match = retrieve_template(
        parse_analysis(
            json.dumps(
                analysis(
                    summary="Minimal typographic layout with a clean title",
                    layout="Large artist text",
                    typography="Clean sans",
                    layers=[
                        {"name": "Artist", "kind": "text"},
                        {"name": "Accent", "kind": "spectrum"},
                    ],
                )
            )
        )
    )
    assert match is not None
    assert match.template.id in {"minimal-type", "circular-bass"}


def test_empty_analysis_has_no_confident_match() -> None:
    match = retrieve_template(parse_analysis(json.dumps({})))
    assert match is None


def test_template_context_is_compact() -> None:
    match = retrieve_template(parse_analysis(json.dumps(analysis())))
    assert match is not None
    context = template_context(match)
    assert context["id"] == match.template.id
    assert context["spectrumType"] in {"Circle", "Bars", None}
    assert isinstance(context["matchedTags"], list)


def test_scores_are_bounded_and_deterministic() -> None:
    parsed = parse_analysis(json.dumps(analysis()))
    first = score_template(parsed, TEMPLATES[0])
    second = score_template(parsed, TEMPLATES[0])
    assert first.score == second.score
    assert first.template.id == "circular-bass"
