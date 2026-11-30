"""Creative brief agent tests."""

from __future__ import annotations

import json
from typing import Any

import pytest

from platform_api.ai.studio.agents.prompt import (
    CreativeBrief,
    parse_brief_content,
    understand_prompt,
)
from platform_api.exceptions import ExternalServiceError

VALID_BRIEF = {
    "style": "Cyberpunk EDM",
    "subject": "Black futuristic supercar",
    "background": "Neon city at night",
    "composition": "Centered hero with a circular spectrum",
    "spectrum": "Circle",
    "spectrumColors": ["#8B5CF6", "#06B6D4"],
    "effects": ["Glow", "Particles", "Smoke"],
    "audioReactive": True,
    "resolution": "1920x1080",
    "aspectRatio": "16:9",
    "mood": "high energy",
    "assetRequests": [
        {
            "name": "Neon city",
            "category": "background",
            "prompt": "A rain-soaked neon city at night, cinematic",
            "transparent": False,
        }
    ],
    "notes": ["Keep the car centered"],
}


class FakeGateway:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {
            "choices": [
                {
                    "message": {
                        "content": self.content,
                    }
                }
            ]
        }


def test_parse_brief_accepts_desktop_camel_case() -> None:
    brief = parse_brief_content(json.dumps(VALID_BRIEF))
    assert isinstance(brief, CreativeBrief)
    assert brief.style == "Cyberpunk EDM"
    assert brief.spectrum == "Circle"
    assert brief.spectrum_colors == ["#8B5CF6", "#06B6D4"]
    assert brief.asset_requests[0].category == "background"


def test_parse_brief_strips_markdown_fence() -> None:
    brief = parse_brief_content("```json\n" + json.dumps(VALID_BRIEF) + "\n```")
    assert brief.subject == "Black futuristic supercar"


def test_parse_brief_rejects_invalid_json() -> None:
    with pytest.raises(ExternalServiceError):
        parse_brief_content("not json")


@pytest.mark.asyncio
async def test_understand_prompt_uses_gateway_and_context() -> None:
    gateway = FakeGateway(json.dumps(VALID_BRIEF))
    brief = await understand_prompt(
        prompt="Cyberpunk car with a circular bass spectrum",
        options={"style": "Neon", "aspect": "16:9"},
        context={"layers": 3},
        gateway=gateway,
    )
    assert brief.spectrum == "Circle"
    assert gateway.calls
    call = gateway.calls[0]
    assert call["provider"] == "deepseek"
    assert call["prefer_json"] is True
    user_content = call["messages"][1]["content"]
    assert "Cyberpunk car" in user_content
    assert '"layers": 3' in user_content
    system_content = call["messages"][0]["content"]
    assert "Native spectrum types are Circle, Bars, Custom and Image" in system_content
    assert "no beat/onset detector" in system_content
