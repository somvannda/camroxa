"""Rendered-frame critique parsing tests."""

from __future__ import annotations

import json

from platform_api.ai.studio.critique import parse_critique_content
from platform_api.ai.studio.models import (
    AiStudioCritiqueEffect,
    AiStudioCritiqueNode,
    AiStudioCritiqueRequest,
)


def request() -> AiStudioCritiqueRequest:
    return AiStudioCritiqueRequest(
        task_id="00000000-0000-0000-0000-000000000001",
        prompt="Cyberpunk supercar visualizer",
        image="data:image/jpeg;base64," + "A" * 64,
        nodes=[
            AiStudioCritiqueNode(
                id="node-haze",
                name="Atmospheric haze",
                kind="noise",
                paths=["behaviour.opacity", "behaviour.scale", "transform.y"],
            )
        ],
        effects=[
            AiStudioCritiqueEffect(id="effect-glow", name="Glow", type="glow-bloom"),
        ],
    )


def test_node_paths_reject_properties_the_node_does_not_expose() -> None:
    content = json.dumps(
        {
            "score": 6,
            "verdict": "Haze hides the subject",
            "issues": [],
            "repairs": [
                {
                    "kind": "node.property",
                    "target": "Atmospheric haze",
                    "property": "behaviour.opacity",
                    "value": 12,
                },
                {
                    "kind": "node.property",
                    "target": "Atmospheric haze",
                    "property": "behaviour.scale",
                    "value": 50,
                },
                {
                    "kind": "node.property",
                    "target": "Atmospheric haze",
                    "property": "behaviour.scale",
                    "value": 10,
                },
                {
                    "kind": "effect.param",
                    "target": "Glow",
                    "param": "strength",
                    "value": 99,
                },
            ],
        }
    )

    report = parse_critique_content(content, request())

    assert [repair.kind for repair in report.repairs] == [
        "node.property",
        "node.property",
        "effect.param",
    ]
    assert report.repairs[0].property == "behaviour.opacity"
    assert report.repairs[0].value == 12
    assert report.repairs[1].property == "behaviour.scale"
    assert report.repairs[1].value == 50
    assert report.repairs[2].value == 3
    assert report.provider is None


def test_unknown_node_property_is_dropped() -> None:
    content = json.dumps(
        {
            "score": 4,
            "verdict": "Flat",
            "issues": [],
            "repairs": [
                {
                    "kind": "node.property",
                    "target": "Atmospheric haze",
                    "property": "appearance.hack",
                    "value": 1,
                }
            ],
        }
    )

    assert parse_critique_content(content, request()).repairs == []
