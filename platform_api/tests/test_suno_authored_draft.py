"""Tests for Option B: SLAI description -> Suno lyrics/title -> custom mode."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from platform_api.ai.models import TextRouting
from platform_api.ai.purposes.draft_routing import DraftRouting
from platform_api.exceptions import ExternalServiceError
from platform_api.ports.generation_port import DraftRequest
from platform_api.services import song_diversity_service as diversity
from platform_api.services.generation_service import (
    GenerationService,
    build_suno_lyrics_description_prompts,
    clean_suno_lyrics_description,
    describe_suno_authored_lyrics_failure,
    normalize_suno_authored_lyrics,
    validate_suno_lyrics_description,
)


class _CreditService:
    def __init__(self) -> None:
        self.balance = 1000
        self.deductions: list[tuple[str, int, str, str]] = []
        self.refunds: list[tuple[str, int, str, str]] = []
        self.metadata_patches: list[tuple[str, str, dict[str, Any]]] = []

    async def deduct(self, user_id: str, amount: int, reason: str, ref_id: str, metadata: Any = None) -> bool:
        del metadata
        if self.balance < amount:
            return False
        self.balance -= amount
        self.deductions.append((user_id, amount, reason, ref_id))
        return True

    async def refund(self, user_id: str, amount: int, reason: str, ref_id: str, metadata: Any = None) -> None:
        del metadata
        self.balance += amount
        self.refunds.append((user_id, amount, reason, ref_id))

    async def patch_transaction_metadata(self, user_id: str, ref_id: str, patch: dict[str, Any]) -> bool:
        self.metadata_patches.append((user_id, ref_id, patch))
        return True


class _PricingRepo:
    def __init__(self) -> None:
        self._prices = {
            ("deepseek", "title"): 1,
            ("deepseek", "album"): 1,
            ("deepseek", "lyric"): 2,
            ("slai", "title"): 1,
            ("slai", "album"): 1,
            ("slai", "lyric"): 2,
        }

    async def get_price(self, ai_service: str, operation_type: str, sub_model: str | None = None) -> int | None:
        return self._prices.get((ai_service, operation_type))


class _TaskRepo:
    def __init__(self) -> None:
        self.tasks: list[Any] = []

    async def find_by_hash(self, user_id: Any, request_hash: str) -> Any:
        return None

    async def create(self, task: Any) -> Any:
        self.tasks.append(task)
        return task


class _PoolWrapper:
    async def execute(self, fn: Any) -> Any:
        return await fn("fake-key")


class _TextGateway:
    def __init__(self, *, albums: list[str] | None = None, descriptions: list[str] | None = None) -> None:
        self.albums = list(albums or ["Album One"])
        self.descriptions = list(descriptions or ["A night-shift baker watches sunrise over the river."])
        self.calls: list[dict[str, Any]] = []
        self._album_idx = 0
        self._description_idx = 0

    async def generate_text(self, *, system_prompt: str, user_prompt: str, **kwargs: Any) -> str:
        self.calls.append({"system": system_prompt, "user": user_prompt, **kwargs})
        if '"album"' in system_prompt and "one key" in system_prompt:
            album = self.albums[min(self._album_idx, len(self.albums) - 1)]
            self._album_idx += 1
            return json.dumps({"album": album})
        if "lyrics-generation api" in system_prompt.lower():
            text = self.descriptions[min(self._description_idx, len(self.descriptions) - 1)]
            self._description_idx += 1
            return text
        raise AssertionError(f"Unexpected text gateway call: {system_prompt[:120]}")


class _SunoClient:
    def __init__(self, responses: list[tuple[str, str]] | None = None) -> None:
        self.responses = list(
            responses
            or [
                (
                    "[Verse 1]\nLine one of the verse\nLine two of the verse\nLine three of the verse\n"
                    "Line four of the verse\n[Chorus]\nLine five of the chorus\nLine six of the chorus\n"
                    "Line seven of the chorus\nLine eight of the chorus\n[Outro]\nLine nine of the outro\n"
                    "Line ten of the outro\n",
                    "Suno Generated Title",
                )
            ]
        )
        self.prompts: list[str] = []
        self._idx = 0

    async def generate_lyrics_blocking(self, *, prompt: str, **_: Any) -> tuple[str, str]:
        self.prompts.append(prompt)
        text, title = self.responses[min(self._idx, len(self.responses) - 1)]
        self._idx += 1
        return text, title

    async def submit_task(self, **_: Any) -> dict[str, Any]:
        return {"taskId": "suno-task"}


class _Registry:
    def __init__(self) -> None:
        self.collisions: dict[str, int] = {}
        self.similar_lyrics: list[Any] = []
        self.claims: list[dict[str, Any]] = []
        self.finalized: list[list[Any]] = []
        self.released: list[list[Any]] = []
        self._next = 1
        self.snapshot = diversity.AvoidSnapshot(
            titles=("Old Title",), openings=("Old opening line",), prompts=("Old song idea",)
        )

    async def get_avoid_snapshot(self, user_id: str | None = None) -> diversity.AvoidSnapshot:
        del user_id
        return self.snapshot

    async def reserve_text_claim(self, *, kind: str, text: str, **kwargs: Any) -> diversity.RegistryClaim:
        del text
        remaining = int(self.collisions.get(kind, 0))
        if remaining > 0:
            self.collisions[kind] = remaining - 1
            return diversity.RegistryClaim(claimed=False)
        claim = diversity.RegistryClaim(claim_id=self._next, token=f"tok-{self._next}")
        self._next += 1
        self.claims.append({"kind": kind, "claim": claim, **kwargs})
        return claim

    async def finalize_claims(self, claims: list[Any]) -> None:
        self.finalized.append(list(claims))

    async def release_claims(self, claims: list[Any]) -> None:
        self.released.append(list(claims))

    async def check_lyrics_similarity(self, lyrics: str, **kwargs: Any) -> Any:
        del lyrics, kwargs
        if self.similar_lyrics:
            return self.similar_lyrics.pop(0)
        return None


def _make_service(
    *,
    gateway: _TextGateway | None = None,
    suno: _SunoClient | None = None,
) -> tuple[GenerationService, _CreditService, _TextGateway, _SunoClient]:
    credit = _CreditService()
    service = GenerationService(
        credit_service=credit,
        pricing_repo=_PricingRepo(),
        task_repo=_TaskRepo(),
        llm_client=object(),  # type: ignore[arg-type]
        suno_client=suno or _SunoClient(),
        fal_client=object(),  # type: ignore[arg-type]
        slai_client=object(),  # type: ignore[arg-type]
    )
    service._deepseek_pool_wrapper = _PoolWrapper()
    service._suno_pool_wrapper = _PoolWrapper()
    service._slai_pool_wrapper = _PoolWrapper()
    service._llm_pool_wrapper = _PoolWrapper()
    gw = gateway or _TextGateway()
    service._text_gateway = gw
    return service, credit, gw, service._suno_client


def _bind_registry(monkeypatch: pytest.MonkeyPatch, registry: _Registry) -> None:
    monkeypatch.setattr(diversity, "get_avoid_snapshot", registry.get_avoid_snapshot)
    monkeypatch.setattr(diversity, "reserve_text_claim", registry.reserve_text_claim)
    monkeypatch.setattr(diversity, "finalize_claims", registry.finalize_claims)
    monkeypatch.setattr(diversity, "release_claims", registry.release_claims)
    monkeypatch.setattr(diversity, "check_lyrics_similarity", registry.check_lyrics_similarity)


def _request(**overrides: Any) -> DraftRequest:
    base: dict[str, Any] = {
        "language": "en",
        "creativity_level": 50,
        "description": "EDM workout anthem, driving kick, energetic vocal, 128 BPM.",
        "structure": "[Verse]\n[Chorus]",
        "suno_authored_lyrics": True,
        "batch_id": str(uuid4()),
        "song_id": str(uuid4()),
        "song_number": 1,
    }
    base.update(overrides)
    return DraftRequest(**base)


def _routing() -> DraftRouting:
    return DraftRouting(
        title=TextRouting(provider="slai", sub_model="gpt-5.6-sol"),
        album=TextRouting(provider="slai", sub_model="gpt-5.6-sol"),
        lyric=TextRouting(provider="slai", sub_model="gpt-5.6-sol"),
    )


@pytest.mark.asyncio
async def test_suno_authored_draft_returns_suno_title_and_lyrics(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _Registry()
    _bind_registry(monkeypatch, registry)
    gateway = _TextGateway(
        albums=["Pulse Ignition"],
        descriptions=["A night-shift baker watches the sunrise over the river and starts again."],
    )
    suno = _SunoClient(
        responses=[(
            "[Verse 1]\nFlour on the window sill\nWarm bread in the dark\n"
            "The radio hums low\nStreetlights fade apart\n"
            "[Chorus]\nMorning comes in slow\nI found my way to start\n"
            "Every small mistake\nBecomes a kind of art\n[Outro]\nI open up the door\nAnd let the daylight in\n",
            "Window Sill Sunrise",
        )]
    )
    service, credit, gateway, suno = _make_service(gateway=gateway, suno=suno)

    result = await service.submit_draft(
        "user-1",
        _request(),
        provider="slai",
        model="gpt-5.6-sol",
        draft_routing=_routing(),
        executed_out={},
    )

    assert result.title == "Window Sill Sunrise"
    assert result.album == "Pulse Ignition"
    assert "[Chorus]" in result.lyrics
    assert "Morning comes in slow" in result.lyrics
    assert suno.prompts == [
        "A night-shift baker watches the sunrise over the river and starts again."
    ]
    assert len(credit.deductions) == 1
    assert len(credit.refunds) == 0
    assert [entry["kind"] for entry in registry.claims] == [
        diversity.KIND_PROMPT,
        diversity.KIND_TITLE,
        diversity.KIND_LYRICS,
    ]
    assert len(registry.finalized) == 1
    assert registry.released == []
    description_call = next(
        call for call in gateway.calls if "lyrics-generation api" in call["system"].lower()
    )
    assert "Old Title" in description_call["user"]
    assert "Old opening line" in description_call["user"]
    assert "Old song idea" in description_call["user"]
    assert "section shape" not in description_call["user"].lower()
    assert "Verse, Chorus" not in description_call["user"]
    assert "[Verse]" not in description_call["user"]


@pytest.mark.asyncio
async def test_suno_authored_draft_retries_title_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _Registry()
    registry.collisions[diversity.KIND_TITLE] = 1
    _bind_registry(monkeypatch, registry)
    gateway = _TextGateway(
        descriptions=["First fresh idea about a rooftop kite.", "Second fresh idea about a midnight ferry."]
    )
    suno = _SunoClient(
        responses=[
            (
                "[Verse 1]\nFirst song line one\nFirst song line two\nFirst song line three\nFirst song line four\n"
                "[Chorus]\nFirst chorus line one\nFirst chorus line two\nFirst chorus line three\nFirst chorus line four\n"
                "[Outro]\nFirst outro line one\nFirst outro line two\n",
                "Taken Title",
            ),
            (
                "[Verse 1]\nSecond song line one\nSecond song line two\nSecond song line three\nSecond song line four\n"
                "[Chorus]\nSecond chorus line one\nSecond chorus line two\nSecond chorus line three\nSecond chorus line four\n"
                "[Outro]\nSecond outro line one\nSecond outro line two\n",
                "Fresh Ferry Title",
            ),
        ]
    )
    service, credit, gateway, suno = _make_service(gateway=gateway, suno=suno)

    result = await service.submit_draft(
        "user-1",
        _request(),
        provider="slai",
        model="gpt-5.6-sol",
        draft_routing=_routing(),
    )

    assert result.title == "Fresh Ferry Title"
    assert len(suno.prompts) == 2
    assert len(gateway.descriptions) == 2
    assert credit.refunds == []
    assert len(registry.finalized) == 1
    assert registry.released  # first attempt's prompt/title claim was released


@pytest.mark.asyncio
async def test_suno_authored_draft_retries_similar_lyrics(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _Registry()
    registry.similar_lyrics = [diversity.SimilarityMatch(0.9)]
    _bind_registry(monkeypatch, registry)
    gateway = _TextGateway(
        descriptions=["Idea one about a paper boat.", "Idea two about a kitchen at 3am."]
    )
    suno = _SunoClient(
        responses=[
            (
                "[Verse 1]\nSame line one\nSame line two\nSame line three\nSame line four\n"
                "[Chorus]\nSame chorus one\nSame chorus two\nSame chorus three\nSame chorus four\n"
                "[Outro]\nSame outro one\nSame outro two\n",
                "First Title",
            ),
            (
                "[Verse 1]\nNew line one\nNew line two\nNew line three\nNew line four\n"
                "[Chorus]\nNew chorus one\nNew chorus two\nNew chorus three\nNew chorus four\n"
                "[Outro]\nNew outro one\nNew outro two\n",
                "Second Title",
            ),
        ]
    )
    service, credit, gateway, suno = _make_service(gateway=gateway, suno=suno)

    result = await service.submit_draft(
        "user-1",
        _request(),
        provider="slai",
        model="gpt-5.6-sol",
        draft_routing=_routing(),
    )

    assert result.title == "Second Title"
    assert len(suno.prompts) == 2
    assert registry.released
    assert credit.refunds == []


@pytest.mark.asyncio
async def test_suno_authored_draft_exhausted_refunds_and_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _Registry()
    registry.collisions[diversity.KIND_TITLE] = 10
    _bind_registry(monkeypatch, registry)
    gateway = _TextGateway(
        descriptions=[
            "Idea one about a paper boat on a flooded street.",
            "Idea two about a kitchen at 3am and a burnt toast.",
            "Idea three about a lighthouse keeper learning to swim.",
        ]
    )
    suno = _SunoClient(
        responses=[
            (
                "[Verse 1]\nAttempt one line a\nAttempt one line b\nAttempt one line c\n"
                "Attempt one line d\n[Chorus]\nAttempt one chorus a\nAttempt one chorus b\n"
                "Attempt one chorus c\nAttempt one chorus d\n[Outro]\nAttempt one outro a\nAttempt one outro b\n",
                "Taken Title",
            ),
            (
                "[Verse 1]\nAttempt two line a\nAttempt two line b\nAttempt two line c\n"
                "Attempt two line d\n[Chorus]\nAttempt two chorus a\nAttempt two chorus b\n"
                "Attempt two chorus c\nAttempt two chorus d\n[Outro]\nAttempt two outro a\nAttempt two outro b\n",
                "Taken Title Two",
            ),
            (
                "[Verse 1]\nAttempt three line a\nAttempt three line b\nAttempt three line c\n"
                "Attempt three line d\n[Chorus]\nAttempt three chorus a\nAttempt three chorus b\n"
                "Attempt three chorus c\nAttempt three chorus d\n[Outro]\nAttempt three outro a\nAttempt three outro b\n",
                "Taken Title Three",
            ),
        ]
    )
    service, credit, _gateway, _suno = _make_service(gateway=gateway, suno=suno)

    with pytest.raises(ExternalServiceError, match="failed after all attempts"):
        await service.submit_draft(
            "user-1",
            _request(),
            provider="slai",
            model="gpt-5.6-sol",
            draft_routing=_routing(),
        )

    assert len(credit.refunds) == 1
    assert credit.balance == 1000
    assert registry.finalized == []
    assert registry.released
    assert len(suno.prompts) == 3


def test_description_prompt_builder_has_limits_and_avoid_context() -> None:
    system, user = build_suno_lyrics_description_prompts(
        style_description="EDM workout anthem, 128 BPM",
        mood="determined",
        language="en",
        avoid_titles=["Existing Title"],
        avoid_openings=["Existing opening"],
        avoid_prompts=["Existing idea"],
        retry_feedback="too long",
        angle="a repaired bicycle",
    )
    assert "200" in system or "180" in system
    assert "EDM workout anthem" in user
    assert "Existing Title" in user
    assert "Existing opening" in user
    assert "Existing idea" in user
    assert "from scratch" not in user  # no leftover corny instruction
    assert "too long" in user
    assert "a repaired bicycle" in user
    assert "Language" in user
    assert "section shape" not in user.lower()
    assert "structure" not in user.lower()


def test_description_clean_and_validation() -> None:
    assert clean_suno_lyrics_description('  "Prompt: A song idea."  ') == "A song idea."
    assert clean_suno_lyrics_description("```text\nA song idea.\n```") == "A song idea."
    assert validate_suno_lyrics_description("") is not None
    assert validate_suno_lyrics_description("x" * 201) is not None
    assert validate_suno_lyrics_description("x" * 200) is None


def test_suno_authored_lyrics_normalization_and_validation() -> None:
    raw = "[Verse]\nLine one\nLine two\nLine three\nLine four\nLine five\nLine six\nLine seven\nLine eight\n"
    cleaned = normalize_suno_authored_lyrics(raw)
    assert cleaned.startswith("[Verse]")
    assert describe_suno_authored_lyrics_failure(cleaned) is None
    assert describe_suno_authored_lyrics_failure("") is not None
    assert describe_suno_authored_lyrics_failure("x" * 5001) is not None


@pytest.mark.asyncio
async def test_channel_theme_draft_is_hook_first(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _Registry()
    _bind_registry(monkeypatch, registry)
    suno = _SunoClient(
        responses=[("[Verse]\nEngines on\n[Chorus]\nFeel the bass\nTurn it up\n", "Redline")]
    )
    service, _credit, gateway, suno = _make_service(
        gateway=_TextGateway(descriptions=["Chant hook about a late highway run"]), suno=suno
    )
    result = await service.submit_draft(
        "user-1",
        _request(
            mood="Channel theme: Night Drive.",
            music_theme={"name": "Night Drive", "setting": "highway", "energy": "steady"},
        ),
        provider="slai",
        model="gpt-5.6-sol",
        draft_routing=_routing(),
        executed_out={},
    )
    # Three lines would fail the song-length rules; a chant is valid here.
    assert result.lyrics.startswith("[Hook]\nFeel the bass\nTurn it up\n\n[Build]\n\n[Drop]")
    prompts = " ".join(call["system"] + call["user"] for call in gateway.calls)
    assert "Night Drive" in prompts
    assert "Creative seed" not in prompts and "emotional arc" not in prompts
    assert "night-drive clich" not in prompts
