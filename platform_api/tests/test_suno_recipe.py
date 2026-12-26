"""Song descriptions that carry a complete Suno setup."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from platform_api.ai.purposes.vocal_profile import resolve_suno_style_from_description
from platform_api.exceptions import ValidationError
from platform_api.models.domain import Batch, Song
from platform_api.ports.generation_port import DraftRequest
from platform_api.services import song_diversity_service as diversity
from platform_api.services.batch_service import BatchService, SunoSanitizedPayload
from platform_api.services.suno_lyrics_sanitize import sanitize_text_for_suno
from platform_api.services.suno_recipe import parse_recipe, render_layout

_PATH = Path(__file__).parents[1] / "migrations/versions/225_suno_recipes.py"
_SPEC = importlib.util.spec_from_file_location("suno_recipes_migration", _PATH)
presets_module = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(presets_module)
PRESETS = presets_module.PRESETS

RECIPE = {"layout": PRESETS[2][2], "negative_tags": "ballad", "style_weight": 0.5, "weirdness": 0.5}
SUNO_LYRICS = "[Verse]\nA long verse line\n[Chorus]\nEngine on fire\nTurn it up higher"


@pytest.mark.parametrize(("name", "style", "layout"), PRESETS)
def test_presets_reach_suno_unchanged(name: str, style: str, layout: str) -> None:
    assert len(name) <= 100
    assert resolve_suno_style_from_description(style) == style
    assert sanitize_text_for_suno(style) == style
    lyrics = render_layout(layout, SUNO_LYRICS)
    assert "{" not in lyrics
    assert "Engine on fire\nTurn it up higher" in lyrics
    assert "long verse" not in lyrics
    assert sanitize_text_for_suno(lyrics) == lyrics


@pytest.mark.parametrize("layout", [preset[2] for preset in PRESETS])
def test_new_hooks_are_not_rejected_as_repeats(layout: str) -> None:
    first = diversity.normalize_lyrics(render_layout(layout, SUNO_LYRICS))
    second = diversity.normalize_lyrics(
        render_layout(layout, "[Chorus]\nMidnight in the lane\nPressure in the frame")
    )
    score = diversity.text_similarity(first, second, kind=diversity.KIND_LYRICS)
    assert score < diversity.LYRICS_SIMILARITY_THRESHOLD


@pytest.mark.parametrize("raw", [None, {}, "x", {"layout": "[Drop]"}])
def test_ordinary_descriptions_have_no_recipe(raw: object) -> None:
    assert parse_recipe(raw) is None


def test_no_hook_line_means_no_lyrics() -> None:
    assert render_layout(PRESETS[0][2], "[Chorus]\n") == ""


def _service(recipe: dict | None, music_config: dict | None = None) -> BatchService:
    description = SimpleNamespace(
        content="Bass style.", vocal_profile=None, genres=[], suno_recipe=recipe
    )
    service = BatchService.__new__(BatchService)
    service._prompt_service = SimpleNamespace(
        get_description_for_access=AsyncMock(return_value=description)
    )
    service._profile_repo = SimpleNamespace(
        get_by_id=AsyncMock(return_value=SimpleNamespace(music_config=music_config or {})),
        get_by_id_for_user=AsyncMock(return_value=SimpleNamespace()),
    )
    service._enforcement_service = None
    service._ai_routing_service = None
    service._settings_service = None
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("recipe", [RECIPE, None])
async def test_draft_gets_layout_and_theme_only_for_recipes(recipe: dict | None) -> None:
    service = _service(recipe)
    service._song_music_theme = AsyncMock(return_value=None)
    song = Song(id=uuid4(), batch_id=uuid4(), user_id=uuid4(), description_id=uuid4())
    request = DraftRequest(language="en", creativity_level=50, description="", structure="")

    resolved = await service._resolve_song_prompt_content(song, request)

    assert resolved.lyrics_layout == (RECIPE["layout"] if recipe else None)
    assert bool(resolved.music_theme) is bool(recipe)
    assert resolved.suno_authored_lyrics is bool(recipe)


@pytest.mark.asyncio
async def test_recipe_settings_win_over_the_channel_brief() -> None:
    service = _service(RECIPE, {"enabled": True, "vocal_mode": "instrumental"})
    submit = AsyncMock(return_value=str(uuid4()))
    service._generation_service = SimpleNamespace(submit_suno=submit)
    batch = Batch(id=uuid4(), user_id=uuid4(), ok_profile_id=uuid4(), song_count=2)
    service._batch_repo = AsyncMock()
    service._batch_repo.get_latest_suno_task_for_song.return_value = None
    service._batch_repo.get_batch_by_id.return_value = batch
    service._resolve_batch_run_dir = lambda *_: ""
    service._sanitize_suno_payload = AsyncMock(
        return_value=SunoSanitizedPayload("T", "[Hook]\nla", "Bass style.", (), (), False)
    )
    service._assert_suno_payload_has_no_block_terms = AsyncMock()
    song = Song(
        id=uuid4(), batch_id=batch.id, user_id=batch.user_id, batch_index=1, description_id=uuid4()
    )

    await service._submit_song_to_suno(song=song, batch=batch, user_id=str(batch.user_id), model="V6")

    sent = submit.await_args.args[1]
    assert (sent.instrumental, sent.lyrics, sent.style) == (False, "[Hook]\nla", "Bass style.")
    assert (sent.negative_tags, sent.style_weight, sent.weirdness_constraint) == ("ballad", 0.5, 0.5)
    assert (sent.variety, sent.duration) == (None, None)


@pytest.mark.asyncio
async def test_simple_mode_refuses_a_recipe_instead_of_dropping_it() -> None:
    from datetime import date

    service = _service(RECIPE)
    with pytest.raises(ValidationError, match="Custom mode"):
        await service.create_batch(
            user_id=str(uuid4()),
            ok_profile_id=str(uuid4()),
            alt_profile_id=str(uuid4()),
            song_count=1,
            description_id=str(uuid4()),
            structure_mode="suno",
            from_date=date(2026, 12, 26),
            to_date=date(2026, 12, 26),
        )


def test_repository_reads_jsonb_returned_as_text() -> None:
    import json
    from datetime import datetime

    from platform_api.repositories.prompt_repo import _row_to_description

    now = datetime(2026, 12, 26)
    row = dict(
        id=uuid4(), name="A", content="x", genres=[], match_key=None, vocal_profile=None,
        suno_recipe=json.dumps(RECIPE), is_active=True, user_id=None, created_at=now, updated_at=now,
    )
    assert _row_to_description(row).suno_recipe == RECIPE
