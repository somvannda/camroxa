"""Tests for the shared song-text diversity registry and helpers."""

from __future__ import annotations

from typing import Any

import pytest

from platform_api.services import song_diversity_service as diversity


def test_normalize_text_and_hash_are_case_punctuation_insensitive() -> None:
    assert diversity.normalize_text("  Hello, WORLD!! ") == "hello world"
    norm_a, hash_a = diversity.fingerprint("Neon, Heartline!", kind=diversity.KIND_TITLE)
    norm_b, hash_b = diversity.fingerprint("neon heartline", kind=diversity.KIND_TITLE)
    assert norm_a == norm_b == "neon heartline"
    assert hash_a == hash_b
    assert len(hash_a) == 64


def test_normalize_lyrics_ignores_section_headers() -> None:
    lyrics = "[Verse 1]\nCity lights are calling\n\n[Chorus]\nRun into the morning"
    norm = diversity.normalize_lyrics(lyrics)
    assert "verse" not in norm
    assert "chorus" not in norm
    assert "city lights are calling" in norm
    assert "run into the morning" in norm


def test_text_similarity_identical_near_and_distinct() -> None:
    a = "[Verse]\nI packed your name in a box\nI locked the door"
    b = "[Chorus]\nI packed your name in a box\nI locked the door"
    c = "[Verse]\nSun cuts the bleachers gold\nCold rail in my palm"
    assert diversity.text_similarity(a, b, kind=diversity.KIND_LYRICS) == 1.0
    assert diversity.text_similarity(a, c, kind=diversity.KIND_LYRICS) < 0.2
    assert diversity.best_text_similarity(
        "A woman races her shadow up stadium steps",
        ["A woman races her old tram uphill", "A roller-rink DJ spins a final set"],
        kind=diversity.KIND_PROMPT,
    ) > 0.0


def test_simhash_hamming_is_stable_near_zero_for_identical() -> None:
    text = "one two three four five six seven eight nine ten"
    norm = diversity.normalize_lyrics(text)
    a = diversity.simhash64(norm)
    b = diversity.simhash64(norm)
    assert diversity.hamming64(a, b) == 0
    other = diversity.simhash64("completely different words about rain and trains")
    assert diversity.hamming64(a, other) > 0
    # Must fit a signed 64-bit BIGINT column.
    assert -(2**63) <= a < 2**63


def test_extract_opening_line_and_chorus_hook() -> None:
    lyrics = "[Verse]\nFirst verse line\nSecond verse line\n[Chorus]\nMain hook line\nAnother line"
    assert diversity.extract_opening_line(lyrics) == "First verse line"
    assert diversity.extract_hook(lyrics) == "Main hook line"


class _FakePool:
    def __init__(self) -> None:
        self.fetchrow_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.execute_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fetchrow_result: Any = {"id": 7}

    async def fetchrow(self, query: str, *args: Any) -> Any:
        self.fetchrow_calls.append((query, args))
        return self.fetchrow_result

    async def execute(self, query: str, *args: Any) -> str:
        self.execute_calls.append((query, args))
        return "UPDATE 1"


@pytest.mark.asyncio
async def test_reserve_finalize_release_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakePool()
    monkeypatch.setattr(diversity, "_get_pool", lambda: pool)
    claim = await diversity.reserve_text_claim(
        kind=diversity.KIND_TITLE,
        text="Fresh Title",
        user_id="00000000-0000-0000-0000-000000000001",
    )
    assert claim.claimed is True
    assert claim.claim_id == 7
    assert claim.token
    assert "INSERT INTO song_text_registry" in pool.fetchrow_calls[0][0]
    assert pool.fetchrow_calls[0][1][0] == diversity.KIND_TITLE

    await diversity.finalize_claims([claim])
    assert "status = 'final'" in pool.execute_calls[0][0]
    assert pool.execute_calls[0][1] == (7, claim.token)

    pool.execute_calls.clear()
    await diversity.release_claims([claim])
    assert "DELETE FROM song_text_registry" in pool.execute_calls[0][0]


@pytest.mark.asyncio
async def test_reserve_returns_collision_when_db_returns_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakePool()
    pool.fetchrow_result = None
    monkeypatch.setattr(diversity, "_get_pool", lambda: pool)
    claim = await diversity.reserve_text_claim(kind=diversity.KIND_TITLE, text="Taken Title")
    assert claim.claimed is False
    assert claim.claim_id is None


@pytest.mark.asyncio
async def test_reserve_gracefully_degrades_when_db_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(diversity, "_get_pool", lambda: None)
    claim = await diversity.reserve_text_claim(kind=diversity.KIND_LYRICS, text="Line one\nLine two")
    assert claim.claimed is True
    assert claim.unavailable is True
    await diversity.finalize_claims([claim])
    await diversity.release_claims([claim])


class _SnapshotPool:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        if "opening_line" in query:
            return [
                {"opening_line": "Old opener", "hook": "Old hook"},
                {"opening_line": "Another opener", "hook": ""},
            ]
        if "SELECT text FROM song_text_registry" in query and "kind = $1 AND status = 'final' AND user_id" in query:
            return [{"text": "User Title"}]
        if args and args[0] == diversity.KIND_PROMPT:
            return [{"text": "Old prompt"}]
        if args and args[0] == diversity.KIND_TITLE:
            return [{"text": "Global Title"}]
        return []


@pytest.mark.asyncio
async def test_get_avoid_snapshot_combines_global_and_user_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _SnapshotPool()
    monkeypatch.setattr(diversity, "_get_pool", lambda: pool)
    snapshot = await diversity.get_avoid_snapshot(
        "00000000-0000-0000-0000-000000000001"
    )
    assert snapshot.titles == ("User Title", "Global Title")
    assert snapshot.openings == ("Old opener", "Another opener", "Old hook")
    assert snapshot.prompts == ("Old prompt",)
    assert len(pool.queries) == 4


@pytest.mark.asyncio
async def test_check_lyrics_similarity_finds_newer_match(monkeypatch: pytest.MonkeyPatch) -> None:
    class _SimPool:
        async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
            del query, args
            return [
                {
                    "song_id": None,
                    "hash": "other-hash",
                    "norm": "i packed your name in a box i locked the door",
                    "simhash": None,
                }
            ]

    monkeypatch.setattr(diversity, "_get_pool", lambda: _SimPool())
    match = await diversity.check_lyrics_similarity(
        "[Verse]\nI packed your name in a box\nI locked the door"
    )
    assert match is not None
    assert match.similarity >= diversity.LYRICS_SIMILARITY_THRESHOLD


@pytest.mark.asyncio
async def test_backfill_registry_inserts_titles_and_lyrics() -> None:
    class _BackfillPool:
        def __init__(self) -> None:
            self.inserted: list[tuple[Any, ...]] = []

        async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
            del query, args
            return [
                {
                    "id": "00000000-0000-0000-0000-000000000010",
                    "user_id": "00000000-0000-0000-0000-000000000011",
                    "batch_id": "00000000-0000-0000-0000-000000000012",
                    "title": "Old Song",
                    "lyrics": "[Verse]\nOld lyric line one\nOld lyric line two",
                }
            ]

        async def execute(self, query: str, *args: Any) -> str:
            assert "ON CONFLICT (kind, hash) DO NOTHING" in query
            self.inserted.append(args)
            return "INSERT 0 1"

    pool = _BackfillPool()
    stats = await diversity.backfill_registry_from_songs(pool=pool)
    assert stats == {"songs": 1, "inserted": 2, "skipped": 0}
    assert pool.inserted[0][0] == diversity.KIND_TITLE
    assert pool.inserted[1][0] == diversity.KIND_LYRICS
    assert pool.inserted[1][4] == "Old lyric line one"  # opening_line
    assert isinstance(pool.inserted[1][6], int)  # simhash
