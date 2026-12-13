"""Release Passport policy engine: tiering, payouts and destination verdicts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import UUID

from platform_api.services.release_passport import (
    CONTRIBUTION_ROLES,
    ModelUse,
    OriginalitySignals,
    ProvenanceInput,
    build_release_passport,
    classify_tier,
    count_tiers,
    distributor_declaration,
    is_ai_tier,
    is_contribution_role,
    is_contribution_value,
    passport_to_json,
    platform_verdicts,
    worst_tier,
)
from platform_api.services.release_passport_batch import (
    batch_title_similarity,
    summarise_batch,
    title_similarity,
)

POST_BAN = datetime(2026, 12, 10, tzinfo=timezone.utc)
PRE_BAN = datetime(2026, 12, 7, tzinfo=timezone.utc)


def _fully_ai() -> dict[str, str]:
    return {
        "lyrics": "ai",
        "composition": "ai",
        "vocals": "ai",
        "instrumentation": "ai",
    }


def _human_audio() -> dict[str, str]:
    return {
        "lyrics": "human",
        "composition": "human",
        "vocals": "human",
        "instrumentation": "human",
        "production": "ai_assisted",
    }


def _verdict(passport, platform_id: str):
    return next(item for item in passport.platforms if item.id == platform_id)


def test_fully_ai_track_is_fully_and_ad_only() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-1", contributions=_fully_ai()), now=POST_BAN
    )

    assert passport.tier == "fully"
    assert passport.tier_label == "Fully Gen AI"
    assert passport.confidence == "high"
    assert _verdict(passport, "youtube").royalties == "ad_only"
    assert _verdict(passport, "youtube_music").royalties == "ad_only"
    assert _verdict(passport, "tidal").distribution == "blocked"
    assert _verdict(passport, "tidal").royalties == "ineligible"
    assert any(w.code == "FULLY_AI_SUBSCRIPTION_EXCLUDED" for w in passport.warnings)
    assert any(w.code == "TIDAL_REJECTION" for w in passport.warnings)


def test_tidal_only_demonetizes_before_the_ban_date() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-1", contributions=_fully_ai()), now=PRE_BAN
    )

    tidal = _verdict(passport, "tidal")
    assert tidal.distribution == "restricted"
    assert not any(w.code == "TIDAL_REJECTION" for w in passport.warnings)


def test_human_vocals_over_ai_backing_is_partly() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-2",
            contributions={
                "lyrics": "human",
                "composition": "ai",
                "vocals": "human",
                "instrumentation": "ai",
            },
        ),
        now=POST_BAN,
    )

    assert passport.tier == "partly"
    assert _verdict(passport, "youtube").royalties == "eligible"
    assert _verdict(passport, "tidal").distribution == "allowed"


def test_human_audio_with_ai_video_is_partly() -> None:
    contributions = _human_audio()
    contributions["video"] = "ai"

    passport = build_release_passport(
        ProvenanceInput(asset_id="task-3", contributions=contributions), now=POST_BAN
    )

    assert passport.tier == "partly"
    assert "visuals" in " ".join(passport.rationale)


def test_ai_mastering_and_pitch_correction_are_no_gen_ai() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-4", contributions=_human_audio()), now=POST_BAN
    )

    assert passport.tier == "none"
    assert _verdict(passport, "youtube").discovery == "favored"
    assert _verdict(passport, "tidal").distribution == "allowed"


def test_ai_assisted_lyrics_is_partly() -> None:
    contributions = _human_audio()
    contributions["lyrics"] = "ai_assisted"

    passport = build_release_passport(
        ProvenanceInput(asset_id="task-5", contributions=contributions), now=POST_BAN
    )

    assert passport.tier == "partly"


def test_missing_audio_evidence_is_unknown() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-6", contributions={"video": "human"}), now=POST_BAN
    )

    assert passport.tier == "unknown"
    assert passport.confidence == "low"
    assert _verdict(passport, "youtube").royalties == "unknown"
    assert any(w.code == "EVIDENCE_INCOMPLETE" for w in passport.warnings)


def test_unknown_creative_role_is_unknown() -> None:
    contributions = _human_audio()
    contributions["vocals"] = "unknown"

    passport = build_release_passport(
        ProvenanceInput(asset_id="task-7", contributions=contributions), now=POST_BAN
    )

    assert passport.tier == "unknown"


def test_unattested_roles_default_to_none_with_a_warning() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-8",
            contributions={
                "lyrics": "none",
                "composition": "human",
                "instrumentation": "human",
            },
        ),
        now=POST_BAN,
    )

    assert passport.tier == "none"
    assert passport.confidence == "medium"
    assert "vocals" in passport.assumed_roles
    assert any(w.code == "EVIDENCE_ASSUMED" for w in passport.warnings)


def test_declared_tier_mismatch_is_critical() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-9",
            contributions=_fully_ai(),
            declared_tier="partly",
        ),
        now=POST_BAN,
    )

    mismatch = [w for w in passport.warnings if w.code == "DECLARED_TIER_MISMATCH"]
    assert mismatch and mismatch[0].severity == "critical"


def test_ai_vocals_raise_a_likeness_warning() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-10", contributions=_fully_ai()), now=POST_BAN
    )

    assert any(w.code == "AI_VOCALS" for w in passport.warnings)


def test_unlicensed_model_restricts_spotify_and_apple() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-11",
            contributions=_human_audio(),
            models=(ModelUse(provider="UnclearedGen", licensed=False),),
        ),
        now=POST_BAN,
    )

    assert _verdict(passport, "spotify").distribution == "restricted"
    assert _verdict(passport, "apple_music").distribution == "restricted"
    assert any(w.code == "UNLICENSED_MODEL" for w in passport.warnings)


def test_unverified_model_licence_is_informational() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-12",
            contributions=_human_audio(),
            models=(ModelUse(provider="SomeGen"),),
        ),
        now=POST_BAN,
    )

    warning = next(w for w in passport.warnings if w.code == "MODEL_LICENSE_UNKNOWN")
    assert warning.severity == "info"


def test_originality_signals_raise_channel_risk() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-13",
            contributions=_human_audio(),
            originality=OriginalitySignals(template_reuse=0.9, uploads_last_24h=25),
        ),
        now=POST_BAN,
    )

    assert any(w.code == "ORIGINALITY_RISK" for w in passport.warnings)
    originality = next(item for item in passport.checklist if item.id == "originality")
    assert originality.done is False


def test_checklist_tracks_missing_declaration() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-14", contributions=_fully_ai()), now=POST_BAN
    )

    declaration = next(item for item in passport.checklist if item.id == "declaration")
    assert declaration.done is False


def test_passport_json_is_serialisable_and_labelled() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-15",
            title="Night Drive",
            artist="Camxora",
            contributions=_human_audio(),
        ),
        now=POST_BAN,
    )

    payload = json.loads(passport_to_json(passport))
    assert payload["schema"] == "camxora.release-passport/1"
    assert payload["asset"]["title"] == "Night Drive"
    assert payload["platforms"][0]["id"] == "youtube"
    assert payload["generated_at"] == POST_BAN.isoformat()


def test_platform_verdicts_cover_every_target() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-16", contributions=_human_audio()), now=POST_BAN
    )
    ids = {item.id for item in passport.platforms}
    assert ids == {
        "youtube",
        "youtube_music",
        "tidal",
        "spotify",
        "apple_music",
        "deezer",
    }


def test_verdicts_depend_on_the_ban_date() -> None:
    models: tuple[ModelUse, ...] = ()
    before = platform_verdicts("fully", models, PRE_BAN)
    after = platform_verdicts("fully", models, POST_BAN)
    assert next(v for v in before if v.id == "tidal").distribution == "restricted"
    assert next(v for v in after if v.id == "tidal").distribution == "blocked"


def test_classification_narrows_unknown_values_to_unknown() -> None:
    classification = classify_tier({"lyrics": "ai", "vocals": "not-a-value"})
    assert classification.tier == "unknown"
    assert classification.resolved["vocals"] == "unknown"


def test_validators_accept_only_known_values() -> None:
    assert is_contribution_role("vocals")
    assert not is_contribution_role("bass")
    assert is_contribution_value("ai_assisted")
    assert not is_contribution_value("maybe")
    assert is_ai_tier("fully")
    assert not is_ai_tier("partial")
    assert set(CONTRIBUTION_ROLES) == {
        "lyrics",
        "composition",
        "vocals",
        "instrumentation",
        "production",
        "artwork",
        "video",
    }


def test_worst_tier_uses_the_most_restrictive_batch_member() -> None:
    assert worst_tier(["none", "partly", "unknown"]) == "unknown"
    assert worst_tier(["none", "partly", "fully"]) == "fully"
    assert worst_tier(["none", "none"]) == "none"
    assert worst_tier([]) == "unknown"
    assert worst_tier(["nonsense"]) == "unknown"


def test_count_tiers_counts_every_bucket() -> None:
    assert count_tiers(["none", "partly", "partly", "bad"]) == {
        "none": 1,
        "partly": 2,
        "fully": 0,
        "unknown": 1,
    }


def test_summarise_batch_uses_the_worst_tier_and_dedupes_warnings() -> None:
    fully = build_release_passport(
        ProvenanceInput(asset_id="task-a", contributions=_fully_ai()), now=POST_BAN
    )
    partly = build_release_passport(
        ProvenanceInput(
            asset_id="task-b",
            contributions={
                "lyrics": "human",
                "composition": "ai",
                "vocals": "human",
                "instrumentation": "ai",
            },
        ),
        now=POST_BAN,
    )

    summary = summarise_batch(UUID("00000000-0000-0000-0000-000000000001"), [fully, partly])

    assert summary["tier"] == "fully"
    assert summary["track_count"] == 2
    codes = [warning["code"] for warning in summary["warnings"]]
    assert codes.count("FULLY_AI_SUBSCRIPTION_EXCLUDED") == 1
    assert summary["counts"] == {"none": 0, "partly": 1, "fully": 1, "unknown": 0}


def test_distributor_declaration_for_fully_ai() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-d1", contributions=_fully_ai()), now=POST_BAN
    )
    declaration = distributor_declaration(passport)

    assert declaration.contains_ai == "all"
    assert declaration.distrokid_audio == "all"
    assert declaration.distrokid_lyrics_ai is True
    assert declaration.distrokid_music_ai is True
    assert declaration.tidal_delivery == "reject"
    assert any("Tidal rejects" in note for note in declaration.notes)


def test_distributor_declaration_for_partly_ai() -> None:
    passport = build_release_passport(
        ProvenanceInput(
            asset_id="task-d2",
            contributions={
                "lyrics": "human",
                "composition": "ai",
                "vocals": "human",
                "instrumentation": "ai",
            },
        ),
        now=POST_BAN,
    )
    declaration = distributor_declaration(passport)

    assert declaration.contains_ai == "partly"
    assert declaration.distrokid_audio == "part"
    assert declaration.distrokid_lyrics_ai is False
    assert declaration.distrokid_music_ai is True
    assert declaration.tidal_delivery == "allow"


def test_distributor_declaration_for_no_gen_ai() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-d3", contributions=_human_audio()), now=POST_BAN
    )
    declaration = distributor_declaration(passport)

    assert declaration.contains_ai == "none"
    assert declaration.distrokid_audio == "none"
    assert declaration.distrokid_lyrics_ai is False
    assert declaration.distrokid_music_ai is False
    assert declaration.tidal_delivery == "allow"


def test_distributor_declaration_for_unknown_evidence() -> None:
    passport = build_release_passport(
        ProvenanceInput(asset_id="task-d4", contributions={"video": "human"}), now=POST_BAN
    )
    declaration = distributor_declaration(passport)

    assert declaration.contains_ai == "unknown"
    assert declaration.distrokid_audio == "unknown"
    assert declaration.distrokid_lyrics_ai is None
    assert declaration.distrokid_music_ai is None
    assert declaration.tidal_delivery == "allow"
    assert any("incomplete" in note for note in declaration.notes)


def test_title_similarity_catches_near_duplicates() -> None:
    assert title_similarity("Midnight Drive", "midnight drive") == 1.0
    assert title_similarity("Midnight Drive (Official)", "Midnight Drive") == 1.0
    assert title_similarity("Midnight Drive", "Midnight Rain") < 0.5
    assert title_similarity("", "") == 1.0
    assert title_similarity("Midnight", "") == 0.0


def test_batch_title_similarity_uses_the_most_similar_pair() -> None:
    assert batch_title_similarity(["Midnight Drive", "Midnight Drive", "Neon Rain"]) == 1.0
    assert batch_title_similarity(["Alpha", "Beta", "Gamma"]) < 0.2
    assert batch_title_similarity(["Only one title"]) == 0.0
    assert batch_title_similarity([]) == 0.0


