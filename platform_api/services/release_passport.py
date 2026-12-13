"""Release Passport: AI-provenance classification and destination eligibility.

YouTube Music sorts every release into one of three disclosure tiers —
``No Gen AI``, ``Partly Gen AI`` or ``Fully Gen AI`` — and since 2026-12-04 a
``Fully Gen AI`` classification is excluded from YouTube Premium / YouTube
Music subscription payouts. Tidal goes further: from 2026-12-09 it rejects and
removes wholly AI-generated tracks while keeping AI-assisted tracks eligible.

This module is deliberately dependency-free and side-effect-free so the same
verdict can run in the API, in a worker, and in unit tests without a database or
a network call.

The rules are a product interpretation of the published platform policies, not
legal advice. Re-read the current platform pages before relying on a verdict for
a commercial release.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Final, Iterable, Literal, Mapping, TypeGuard, cast

ContributionRole = Literal[
    "lyrics",
    "composition",
    "vocals",
    "instrumentation",
    "production",
    "artwork",
    "video",
]
ContributionValue = Literal["human", "ai", "ai_assisted", "none", "unknown"]
AiTier = Literal["none", "partly", "fully", "unknown"]

CONTRIBUTION_ROLES: Final[tuple[ContributionRole, ...]] = (
    "lyrics",
    "composition",
    "vocals",
    "instrumentation",
    "production",
    "artwork",
    "video",
)
CONTRIBUTION_VALUES: Final[frozenset[str]] = frozenset(
    {"human", "ai", "ai_assisted", "none", "unknown"}
)
AI_TIERS: Final[frozenset[str]] = frozenset({"none", "partly", "fully", "unknown"})

# Roles that decide the YouTube audio tier.
_CREATIVE_ROLES: Final[tuple[ContributionRole, ...]] = (
    "lyrics",
    "composition",
    "vocals",
    "instrumentation",
)
_VISUAL_ROLES: Final[tuple[ContributionRole, ...]] = ("artwork", "video")

TIER_LABELS: Final[dict[AiTier, str]] = {
    "none": "No Gen AI",
    "partly": "Partly Gen AI",
    "fully": "Fully Gen AI",
    "unknown": "Unknown",
}

# Tidal removes wholly AI-generated deliveries from this date.
TIDAL_AI_BAN_EFFECTIVE: Final[datetime] = datetime(2026, 12, 9, tzinfo=timezone.utc)

PASSPORT_SCHEMA: Final[str] = "camxora.release-passport/1"


@dataclass(frozen=True, slots=True)
class ModelUse:
    """One generation model used in a release."""

    provider: str
    model: str | None = None
    role: ContributionRole | None = None
    #: ``True`` when the provider licenses its training data for commercial
    #: release, ``False`` when it does not, ``None`` when unverified.
    licensed: bool | None = None


@dataclass(frozen=True, slots=True)
class OriginalitySignals:
    """Batch-level signals that predict the inauthentic-content review."""

    template_reuse: float | None = None
    batch_similarity: float | None = None
    uploads_last_24h: int | None = None


@dataclass(frozen=True, slots=True)
class ProvenanceInput:
    """Everything needed to certify one track."""

    asset_id: str
    contributions: Mapping[str, str]
    title: str | None = None
    artist: str | None = None
    isrc: str | None = None
    models: tuple[ModelUse, ...] = ()
    originality: OriginalitySignals | None = None
    declared_tier: AiTier | None = None


@dataclass(frozen=True, slots=True)
class TierClassification:
    tier: AiTier
    confidence: Literal["high", "medium", "low"]
    rationale: tuple[str, ...]
    resolved: dict[ContributionRole, ContributionValue]
    #: Roles the caller did not attest; they default to ``none`` in the verdict.
    assumed_roles: tuple[ContributionRole, ...]


@dataclass(frozen=True, slots=True)
class PlatformVerdict:
    id: str
    label: str
    distribution: str
    royalties: str
    discovery: str
    requires_disclosure: bool
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PassportWarning:
    code: str
    severity: Literal["info", "warning", "critical"]
    message: str
    action: str | None = None


@dataclass(frozen=True, slots=True)
class ChecklistItem:
    id: str
    label: str
    done: bool
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class ReleasePassport:
    schema: str
    generated_at: str
    asset: dict[str, str | None]
    tier: AiTier
    tier_label: str
    confidence: str
    rationale: tuple[str, ...]
    contributions: dict[str, str]
    assumed_roles: tuple[str, ...]
    models: tuple[dict[str, Any], ...]
    platforms: tuple[PlatformVerdict, ...]
    warnings: tuple[PassportWarning, ...]
    checklist: tuple[ChecklistItem, ...]


@dataclass(frozen=True, slots=True)
class DistributorDeclaration:
    """The answers a distributor / DDEX delivery needs for one release."""

    contains_ai: str
    youtube_tier: AiTier
    distrokid_audio: str
    distrokid_lyrics_ai: bool | None
    distrokid_music_ai: bool | None
    artist_is_ai_persona: bool | None
    tidal_delivery: str
    notes: tuple[str, ...]


def is_contribution_role(value: object) -> TypeGuard[ContributionRole]:
    return isinstance(value, str) and value in CONTRIBUTION_ROLES


def is_contribution_value(value: object) -> TypeGuard[ContributionValue]:
    return isinstance(value, str) and value in CONTRIBUTION_VALUES


def is_ai_tier(value: object) -> TypeGuard[AiTier]:
    return isinstance(value, str) and value in AI_TIERS


def _clamp_score(value: float | None) -> float:
    if value is None:
        return 0.0
    return min(1.0, max(0.0, value))


def classify_tier(contributions: Mapping[str, str]) -> TierClassification:
    """Classify a contribution map into a platform disclosure tier.

    YouTube's own examples drive the edge cases:

    * human vocals over an AI backing track -> ``partly``
    * 100% human audio with an AI-generated music video -> ``partly``
    * Auto-Tune or AI-assisted mastering only -> ``none``
    """

    resolved: dict[ContributionRole, ContributionValue] = {}
    assumed: list[ContributionRole] = []
    for role in CONTRIBUTION_ROLES:
        raw = contributions.get(role)
        if raw is None:
            resolved[role] = "none"
            assumed.append(role)
        elif is_contribution_value(raw):
            resolved[role] = cast(ContributionValue, raw)
        else:
            resolved[role] = "unknown"

    audio_attested = any(role in contributions for role in _CREATIVE_ROLES)
    has_unknown_creative = any(resolved[role] == "unknown" for role in _CREATIVE_ROLES)
    has_ai_creative = any(resolved[role] == "ai" for role in _CREATIVE_ROLES)
    has_ai_assisted_creative = any(
        resolved[role] == "ai_assisted" for role in _CREATIVE_ROLES
    )
    has_human_creative = any(resolved[role] == "human" for role in _CREATIVE_ROLES)
    has_ai_visual = any(
        resolved[role] in {"ai", "ai_assisted"} for role in _VISUAL_ROLES
    )
    has_ai_production = resolved["production"] == "ai"

    rationale: list[str] = []
    tier: AiTier

    if not audio_attested:
        tier = "unknown"
        rationale.append(
            "No audio-creation evidence was supplied, so the tier cannot be certified."
        )
    elif has_unknown_creative:
        tier = "unknown"
        rationale.append(
            "At least one creative role is marked unknown, so the tier cannot be certified."
        )
    elif has_ai_creative:
        if has_human_creative or has_ai_assisted_creative:
            tier = "partly"
            rationale.append(
                "The track combines AI-generated and human or AI-assisted creative work."
            )
        else:
            tier = "fully"
            rationale.append(
                "Every attested creative role (lyrics, composition, vocals, "
                "instrumentation) is AI-generated."
            )
    elif has_ai_assisted_creative:
        tier = "partly"
        rationale.append(
            "Generative AI assisted a creative role that a human then performed or directed."
        )
    elif has_ai_visual or has_ai_production:
        tier = "partly"
        rationale.append(
            "The audio is human-made, but generative AI contributed to the visuals "
            "or a non-mastering production step."
        )
    else:
        tier = "none"
        rationale.append(
            "No generative AI contribution is attested in the audio or visuals; "
            "AI-assisted mastering and pitch correction are not Gen AI under "
            "YouTube's examples."
        )

    evidence_complete = not assumed
    creative_complete = not any(role in _CREATIVE_ROLES for role in assumed)
    confidence: Literal["high", "medium", "low"]
    if tier == "unknown":
        confidence = "low"
    elif creative_complete and (tier != "none" or evidence_complete):
        # Visual/production evidence cannot lower a non-none tier further, so
        # only a "none" verdict needs every role attested before it is
        # considered high confidence.
        confidence = "high"
    else:
        confidence = "medium"

    if not evidence_complete and tier != "unknown":
        rationale.append(
            "Unattested roles defaulted to none: "
            + ", ".join(assumed)
            + ". Mark them explicitly to raise confidence."
        )

    return TierClassification(
        tier=tier,
        confidence=confidence,
        rationale=tuple(rationale),
        resolved=resolved,
        assumed_roles=tuple(assumed),
    )


def platform_verdicts(
    tier: AiTier,
    models: tuple[ModelUse, ...],
    now: datetime,
) -> tuple[PlatformVerdict, ...]:
    """Per-platform distribution, royalty and discovery verdicts."""

    fully_ai = tier == "fully"
    unknown = tier == "unknown"
    ai_involved = tier != "none"
    tidal_ban_active = now >= TIDAL_AI_BAN_EFFECTIVE
    unlicensed_model = any(model.licensed is False for model in models)

    return (
        PlatformVerdict(
            id="youtube",
            label="YouTube (video)",
            distribution="allowed",
            royalties="ad_only" if fully_ai else ("unknown" if unknown else "eligible"),
            discovery="reduced" if fully_ai else ("favored" if tier == "none" else "neutral"),
            requires_disclosure=ai_involved,
            notes=(
                "Fully AI tracks stay online and can earn ad revenue, but are "
                "excluded from the Premium / YouTube Music subscription pool."
                if fully_ai
                else "Subscription payouts are available; ad revenue still depends "
                "on the channel passing the originality and authenticity rules.",
                "Templated, near-identical uploads can demonetize the whole channel "
                "under the inauthentic-content policy, regardless of tier.",
            ),
        ),
        PlatformVerdict(
            id="youtube_music",
            label="YouTube Music",
            distribution="allowed",
            royalties="ad_only" if fully_ai else ("unknown" if unknown else "eligible"),
            discovery="reduced" if fully_ai else ("favored" if tier == "none" else "neutral"),
            requires_disclosure=ai_involved,
            notes=(
                "Recommendations favour human-made music and suppress low-quality AI "
                "tracks; the change targets spam and low quality, not AI as a category.",
                "Fully AI songs may still appear in editorial playlists when the work "
                "is genuinely original, but they are not favoured.",
                "The three-tier declaration (Fully / Partly / No Gen AI) drives the "
                "payout decision, and YouTube also applies its own detection.",
            ),
        ),
        PlatformVerdict(
            id="tidal",
            label="Tidal",
            distribution=(
                "blocked"
                if fully_ai and tidal_ban_active
                else "restricted"
                if fully_ai or unknown
                else "allowed"
            ),
            royalties="ineligible" if fully_ai else ("unknown" if unknown else "eligible"),
            discovery="excluded" if fully_ai else "neutral",
            requires_disclosure=ai_involved,
            notes=(
                "Wholly AI-generated tracks are rejected and removed from "
                "2026-12-09; AI-assisted tracks stay eligible."
                if tidal_ban_active
                else "Wholly AI-generated tracks are labelled and demonetized; a "
                "full rejection starts 2026-12-09.",
                "Tidal rejects deliveries whose metadata declares the track was "
                "generated solely using AI tools.",
            ),
        ),
        PlatformVerdict(
            id="spotify",
            label="Spotify",
            distribution="restricted" if unlicensed_model else "allowed",
            royalties="eligible",
            discovery="reduced" if fully_ai else ("favored" if tier == "none" else "neutral"),
            requires_disclosure=ai_involved,
            notes=(
                "AI credits are submitted through the distributor; disclosure is not "
                "meant to punish responsible AI use.",
                "AI slop and spam are filtered from recommendations, and AI Personas "
                "are excluded by default.",
                "Tracks with a high probability of being AI-generated are far more "
                "likely to fall below the 1,000-stream royalty threshold.",
            ),
        ),
        PlatformVerdict(
            id="apple_music",
            label="Apple Music",
            distribution="restricted" if unlicensed_model else "allowed",
            royalties="eligible",
            discovery="neutral",
            requires_disclosure=ai_involved,
            notes=(
                "Delivery rules are set by the distributor; disclose AI involvement "
                "in the release metadata.",
            ),
        ),
        PlatformVerdict(
            id="deezer",
            label="Deezer",
            distribution="allowed",
            royalties="ineligible" if fully_ai else "eligible",
            discovery="excluded" if fully_ai else ("favored" if tier == "none" else "neutral"),
            requires_disclosure=ai_involved,
            notes=(
                "Fully AI tracks are tagged, removed from algorithmic and editorial "
                "recommendations, and excluded from royalties."
                if fully_ai
                else "AI-assisted tracks stay eligible; fully AI tracks are tagged "
                "and kept out of recommendations.",
            ),
        ),
    )


def _build_warnings(
    data: ProvenanceInput,
    classification: TierClassification,
    now: datetime,
) -> tuple[PassportWarning, ...]:
    warnings: list[PassportWarning] = []
    tier = classification.tier
    resolved = classification.resolved
    tidal_ban_active = now >= TIDAL_AI_BAN_EFFECTIVE

    if tier == "fully":
        warnings.append(
            PassportWarning(
                code="FULLY_AI_SUBSCRIPTION_EXCLUDED",
                severity="critical",
                message=(
                    "Fully AI tracks are excluded from YouTube Premium / YouTube "
                    "Music subscription payouts."
                ),
                action=(
                    "Add a substantive human contribution (vocals, performance, "
                    "arrangement or lyrics) to move the release to Partly Gen AI, "
                    "or plan for ad-only revenue."
                ),
            )
        )
        warnings.append(
            PassportWarning(
                code="RECOMMENDATIONS_REDUCED",
                severity="warning",
                message=(
                    "YouTube and YouTube Music reduce the spread of low-quality AI "
                    "tracks; a fully AI release starts at a discovery disadvantage."
                ),
                action=(
                    "Differentiate structure, arrangement and visuals instead of "
                    "shipping templated batches."
                ),
            )
        )
        if tidal_ban_active:
            warnings.append(
                PassportWarning(
                    code="TIDAL_REJECTION",
                    severity="critical",
                    message=(
                        "Tidal rejects and removes wholly AI-generated tracks from "
                        "2026-12-09."
                    ),
                    action=(
                        "Do not deliver a Fully Gen AI release to Tidal; route it to "
                        "YouTube ads only."
                    ),
                )
            )

    if tier == "unknown":
        warnings.append(
            PassportWarning(
                code="EVIDENCE_INCOMPLETE",
                severity="warning",
                message=(
                    "The provenance evidence is incomplete, so no payout or "
                    "distribution verdict can be certified."
                ),
                action=(
                    "Attest every creative role, including the ones that were not used."
                ),
            )
        )

    if classification.assumed_roles and tier != "unknown":
        warnings.append(
            PassportWarning(
                code="EVIDENCE_ASSUMED",
                severity="info",
                message=(
                    "These roles were not attested and defaulted to none: "
                    + ", ".join(classification.assumed_roles)
                    + "."
                ),
                action=(
                    "Mark each role explicitly so the passport reflects the real "
                    "production."
                ),
            )
        )

    if data.declared_tier is not None and data.declared_tier != tier:
        warnings.append(
            PassportWarning(
                code="DECLARED_TIER_MISMATCH",
                severity="critical",
                message=(
                    f'The planned declaration is "{TIER_LABELS[data.declared_tier]}", '
                    f'but the evidence classifies as "{TIER_LABELS[tier]}".'
                ),
                action=(
                    "Correct the declaration before delivery; a wrong tier now "
                    "changes payout eligibility."
                ),
            )
        )

    for model in data.models:
        if model.licensed is False:
            warnings.append(
                PassportWarning(
                    code="UNLICENSED_MODEL",
                    severity="warning",
                    message=(
                        f"{model.provider} is not cleared for commercial distribution "
                        "by every distributor."
                    ),
                    action=(
                        "Use a licensed-training model or confirm your distributor "
                        "accepts this provider."
                    ),
                )
            )
        elif model.licensed is None:
            warnings.append(
                PassportWarning(
                    code="MODEL_LICENSE_UNKNOWN",
                    severity="info",
                    message=(
                        f"The training-data licence for {model.provider} is not recorded."
                    ),
                    action="Record whether the model is licensed for commercial release.",
                )
            )

    if resolved["vocals"] == "ai":
        warnings.append(
            PassportWarning(
                code="AI_VOCALS",
                severity="warning",
                message=(
                    "AI-generated vocals can match YouTube's new singing-voice "
                    "likeness detection and distributor impersonation rules."
                ),
                action=(
                    "Keep consent and licence records for the voice, and never target "
                    "a real artist's identity."
                ),
            )
        )

    template_reuse = _clamp_score(data.originality.template_reuse if data.originality else None)
    batch_similarity = _clamp_score(
        data.originality.batch_similarity if data.originality else None
    )
    uploads = data.originality.uploads_last_24h if data.originality else 0
    uploads = uploads or 0

    if template_reuse >= 0.7 or batch_similarity >= 0.8 or uploads > 10:
        warnings.append(
            PassportWarning(
                code="ORIGINALITY_RISK",
                severity="warning",
                message=(
                    "This release looks templated or mass-produced relative to the "
                    "rest of the catalogue — the pattern YouTube treats as "
                    "inauthentic content."
                ),
                action=(
                    "Vary structure, arrangement, titles and visuals, and slow the "
                    "upload cadence before publishing the batch."
                ),
            )
        )

    return tuple(warnings)


def _build_checklist(
    data: ProvenanceInput,
    classification: TierClassification,
    warnings: tuple[PassportWarning, ...],
) -> tuple[ChecklistItem, ...]:
    has_model_risk = any(model.licensed is not True for model in data.models)
    voice_done = classification.resolved["vocals"] != "ai" or not has_model_risk
    warning_codes = {warning.code for warning in warnings}

    return (
        ChecklistItem(
            id="evidence",
            label="Every creative role is attested",
            done=not classification.assumed_roles and classification.tier != "unknown",
            detail=(
                "Unattested: " + ", ".join(classification.assumed_roles)
                if classification.assumed_roles
                else None
            ),
        ),
        ChecklistItem(
            id="model_licence",
            label="Every model is cleared for commercial release",
            done=not has_model_risk,
            detail=(
                "Record a licensed-training model before distribution."
                if has_model_risk
                else None
            ),
        ),
        ChecklistItem(
            id="voice_consent",
            label="Voice consent and likeness records are in place",
            done=voice_done,
            detail=(
                "AI vocals need a recorded consent or licence."
                if classification.resolved["vocals"] == "ai"
                else None
            ),
        ),
        ChecklistItem(
            id="declaration",
            label="The release declaration matches the evidence",
            done=(
                data.declared_tier is not None and data.declared_tier == classification.tier
            ),
            detail=(
                f"Planned: {TIER_LABELS[data.declared_tier]}"
                if data.declared_tier is not None
                else "Set the tier you will declare to the distributor."
            ),
        ),
        ChecklistItem(
            id="originality",
            label="Originality checks pass",
            done="ORIGINALITY_RISK" not in warning_codes,
        ),
    )


def build_release_passport(
    data: ProvenanceInput,
    now: datetime | None = None,
) -> ReleasePassport:
    """Build the full, storable Release Passport for one track."""

    moment = now or datetime.now(timezone.utc)
    classification = classify_tier(data.contributions)
    warnings = _build_warnings(data, classification, moment)

    return ReleasePassport(
        schema=PASSPORT_SCHEMA,
        generated_at=moment.isoformat(),
        asset={
            "id": data.asset_id,
            "title": data.title,
            "artist": data.artist,
            "isrc": data.isrc,
        },
        tier=classification.tier,
        tier_label=TIER_LABELS[classification.tier],
        confidence=classification.confidence,
        rationale=classification.rationale,
        contributions={
            str(role): str(value) for role, value in classification.resolved.items()
        },
        assumed_roles=classification.assumed_roles,
        models=tuple(asdict(model) for model in data.models),
        platforms=platform_verdicts(classification.tier, data.models, moment),
        warnings=warnings,
        checklist=_build_checklist(data, classification, warnings),
    )


def passport_to_dict(passport: ReleasePassport) -> dict[str, Any]:
    """JSON-ready representation (tuples and dataclasses flattened)."""

    return asdict(passport)


def passport_to_json(passport: ReleasePassport) -> str:
    return json.dumps(passport_to_dict(passport), ensure_ascii=False, indent=2)


def _role_is_ai(passport: ReleasePassport, role: str) -> bool | None:
    value = passport.contributions.get(role)
    if value in {"ai", "ai_assisted"}:
        return True
    if value == "human":
        return False
    return None


def distributor_declaration(passport: ReleasePassport) -> DistributorDeclaration:
    """Map a passport onto DDEX ``contains_ai`` and distributor upload answers."""

    tier = passport.tier
    contains_ai = {"fully": "all", "partly": "partly", "none": "none"}.get(tier, "unknown")
    audio = {"fully": "all", "partly": "part", "none": "none"}.get(tier, "unknown")

    lyrics_ai = _role_is_ai(passport, "lyrics")
    composition_ai = _role_is_ai(passport, "composition")
    instrumentation_ai = _role_is_ai(passport, "instrumentation")
    if composition_ai is None or instrumentation_ai is None:
        music_ai: bool | None = None
    else:
        music_ai = composition_ai or instrumentation_ai

    notes: list[str] = [
        "Deliver this as the DDEX / YouTube contains_ai value: "
        f"{contains_ai} (Fully / Partly / No Gen AI).",
    ]
    if tier == "fully":
        notes.append(
            "Tidal rejects wholly AI-generated deliveries from 2026-12-09; route this release to YouTube ads instead."
        )
    if lyrics_ai is None or music_ai is None:
        notes.append(
            "Some roles are not attested, so the distributor answers are incomplete."
        )
    notes.append(
        "The artist-is-AI-persona answer is not derivable from the audio evidence; confirm it before delivery."
    )

    return DistributorDeclaration(
        contains_ai=contains_ai,
        youtube_tier=tier,
        distrokid_audio=audio,
        distrokid_lyrics_ai=lyrics_ai,
        distrokid_music_ai=music_ai,
        artist_is_ai_persona=None,
        tidal_delivery="reject" if tier == "fully" else "allow",
        notes=tuple(notes),
    )


#: Risk ordering for a batch. A fully AI track is the worst monetisation case;
#: unknown is worse than partly because it cannot be certified before upload.
_TIER_SEVERITY: Final[dict[AiTier, int]] = {
    "none": 0,
    "partly": 1,
    "unknown": 2,
    "fully": 3,
}


def worst_tier(tiers: Iterable[str]) -> AiTier:
    """The most restrictive tier in a batch (``unknown`` for an empty batch)."""

    values = [tier if is_ai_tier(tier) else "unknown" for tier in tiers]
    if not values:
        return "unknown"
    return max(values, key=lambda tier: _TIER_SEVERITY[tier])


def count_tiers(tiers: Iterable[str]) -> dict[AiTier, int]:
    counts: dict[AiTier, int] = {"none": 0, "partly": 0, "fully": 0, "unknown": 0}
    for tier in tiers:
        key: AiTier = tier if is_ai_tier(tier) else "unknown"
        counts[key] += 1
    return counts


__all__ = [
    "AI_TIERS",
    "CONTRIBUTION_ROLES",
    "CONTRIBUTION_VALUES",
    "PASSPORT_SCHEMA",
    "TIDAL_AI_BAN_EFFECTIVE",
    "TIER_LABELS",
    "AiTier",
    "ChecklistItem",
    "ContributionRole",
    "ContributionValue",
    "DistributorDeclaration",
    "ModelUse",
    "OriginalitySignals",
    "PassportWarning",
    "PlatformVerdict",
    "ProvenanceInput",
    "ReleasePassport",
    "TierClassification",
    "build_release_passport",
    "classify_tier",
    "count_tiers",
    "distributor_declaration",
    "is_ai_tier",
    "is_contribution_role",
    "is_contribution_value",
    "passport_to_dict",
    "passport_to_json",
    "platform_verdicts",
    "worst_tier",
]
