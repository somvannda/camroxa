"""Channel music brief: parsing, prompts, Suno options and batch wiring."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from platform_api.clients.suno_client import SunoClient
from platform_api.exceptions import ValidationError
from platform_api.services.batch_service import BatchService
from platform_api.services.generation_service import build_mood_writing_context
from platform_api.services.music_brief import (
    DEFAULT_THEMES,
    MusicBrief,
    MusicTheme,
    apply_thumbnail_theme,
    arrange_hook_first_lyrics,
    brief_from_config,
    build_brief_lyrics_prompts,
    build_brief_song_description,
    normalize_music_config,
    theme_writing_context,
)

SONG = """[Verse 1]
Long road ahead and the engine is running hot tonight
Headlights cut the dark
[Pre-Chorus]
Hold it, hold it
[Chorus]
Feel the bass
Turn it up
Feel the bass
[Outro]
Gone"""


def test_brief_is_opt_in():
    assert brief_from_config({}) is None
    assert brief_from_config(None) is None
    assert brief_from_config({"themes": [{"name": "Gym"}]}) is None
    assert brief_from_config({"enabled": "true"}) is None
    assert brief_from_config({"enabled": True}).themes == DEFAULT_THEMES


def test_normalize_round_trips_and_fills_known_themes():
    stored = normalize_music_config(
        {"enabled": True, "themes": ["gym", "Gym", {"name": "Boat", "energy": "calm"}]}
    )
    assert [t["name"] for t in stored["themes"]] == ["gym", "Boat"]
    assert stored["themes"][0]["setting"] == "last set, heavy lift"
    assert normalize_music_config(stored) == stored
    assert normalize_music_config({}) == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"vocal_mode": "opera"},
        {"style_weight": 1.5},
        {"variety": "lots"},
        {"weirdness": True},
        {"duration_sec": 5},
        {"themes": []},
        {"themes": "Gym"},
        {"negative_tags": "x" * 1001},
    ],
)
def test_normalize_rejects_bad_values(bad):
    with pytest.raises(ValidationError):
        normalize_music_config({"enabled": True, **bad})


def test_duration_can_be_left_to_suno():
    assert brief_from_config({"enabled": True, "duration_sec": 0}).duration_sec is None


def test_theme_rotation_uses_unused_then_oldest():
    brief = MusicBrief(themes=(MusicTheme("A"), MusicTheme("B"), MusicTheme("C")))
    assert brief.least_recent_theme([]).name == "A"
    assert brief.least_recent_theme(["A"]).name == "B"
    assert brief.least_recent_theme(["C", "B", "A"]).name == "A"
    assert brief.least_recent_theme(["A", "C", "B", "A"]).name == "B"


def test_mixed_mode_alternates_and_description_mode_drops_custom_only_controls():
    brief = MusicBrief()
    assert [brief.is_instrumental(i) for i in range(4)] == [False, True, False, True]
    custom = brief.suno_options(0)
    assert (custom.style_weight, custom.variety, custom.duration) == (0.75, 0.0, 180)
    simple = brief.suno_options(1, description_mode=True)
    assert simple.instrumental is True
    assert simple.negative_tags is None and simple.style_weight is None


def test_hook_opens_the_song_and_a_drop_follows():
    arranged = arrange_hook_first_lyrics(SONG)
    assert arranged.startswith("[Hook]\nFeel the bass\nTurn it up\n\n[Build]\n\n[Drop]")
    assert arranged.count("[Drop]") == 2
    assert "Verse" not in arranged and "Hold it" not in arranged
    assert arrange_hook_first_lyrics("[Verse]\n" + "x" * 80) == ""


def test_prompts_ask_for_a_hook_not_a_story():
    system, user = build_brief_lyrics_prompts(
        theme=DEFAULT_THEMES[0], style_description="EDM", avoid_titles=["Old Title"]
    )
    assert "No story" in system and "emotional arc" not in system
    assert "Night Drive" in user and "Old Title" in user


def test_theme_context_is_not_told_to_avoid_its_own_theme():
    themed = build_mood_writing_context(theme_writing_context(DEFAULT_THEMES[0]))
    assert "night-drive clich" not in themed
    # Channels without a brief keep the existing guard.
    assert "night-drive clich" in build_mood_writing_context("Bittersweet Love")


def test_simple_description_leads_with_theme_so_a_cap_cannot_cut_it():
    text = build_brief_song_description(
        "s" * 4000, theme=DEFAULT_THEMES[2], negative_tags="ballad"
    )
    assert "Theme: Gym" in text[:200] and "Avoid: ballad." in text[:2000]


def test_thumbnail_override_names_only_the_theme():
    prompt = apply_thumbnail_theme('Write "BOSS BASS"', DEFAULT_THEMES[0])
    assert 'exactly "NIGHT DRIVE BASS"' in prompt


async def _payload(**kwargs):
    sent = {}

    class Http:
        async def post(self, path, json):
            sent.update(json)
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"code": 200, "data": {"taskId": "t1"}},
            )

        async def aclose(self):
            return None

    client = SunoClient.__new__(SunoClient)
    client._callback_base_url = ""
    client._build_client = lambda api_key: Http()
    await client.submit_task(model="V6", title="T", lyrics="L", style="S", api_key="k", **kwargs)
    return sent


async def test_client_sends_variety_zero_and_duration():
    payload = await _payload(variety=0.0, duration=180, negative_tags="ballad")
    assert payload["variety"] == 0.0
    assert payload["duration"] == 180
    assert payload["negativeTags"] == "ballad"


async def test_client_drops_custom_only_controls_in_description_mode():
    payload = await _payload(variety=0.0, duration=180, description="an idea")
    assert payload["customMode"] is False
    assert "variety" not in payload and "duration" not in payload


class FakeConn:
    def __init__(self, stored=None, recent=()):
        self.stored, self.recent, self.saved = stored, list(recent), None

    @asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, sql, *args):
        if sql.startswith("UPDATE"):
            self.saved = self.stored = args[1]

    async def fetchval(self, sql, *args):
        return self.stored

    async def fetch(self, sql, *args):
        return [{"music_theme": name} for name in self.recent]


def _service(conn, *, enabled=True, **config):
    @asynccontextmanager
    async def acquire():
        yield conn

    service = BatchService.__new__(BatchService)
    service._batch_repo = SimpleNamespace(_pool=SimpleNamespace(acquire=acquire))
    service._profile_repo = SimpleNamespace(
        get_by_id=AsyncMock(
            return_value=SimpleNamespace(music_config={"enabled": enabled, **config})
        )
    )
    return service


async def test_batch_theme_is_chosen_once_and_reused():
    conn = FakeConn(recent=["Night Drive"])
    service = _service(conn)
    batch = SimpleNamespace(id=uuid4(), ok_profile_id=uuid4())
    brief = await service._channel_music_brief(batch)
    first = await service._batch_music_theme(batch, brief)
    assert first.name == "Subwoofer Test" == conn.saved
    conn.recent = ["Subwoofer Test"]
    assert await service._batch_music_theme(batch, brief) == first


async def test_channel_without_brief_keeps_existing_prompts():
    service = _service(FakeConn(), enabled=False)
    batch = SimpleNamespace(id=uuid4(), ok_profile_id=uuid4())
    assert await service._channel_music_brief(batch) is None
    assert await service._themed_thumbnail_prompt(batch, "p") == "p"
    assert await service._themed_thumbnail_text(batch, "NEW MUSIC") == "NEW MUSIC"
