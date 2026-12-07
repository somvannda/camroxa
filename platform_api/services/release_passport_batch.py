"""Batch-level Release Passport loading and aggregation.

The single-track engine lives in :mod:`platform_api.services.release_passport`
and stays database-free. This module is the one place that reads the evidence
rows, so the passport router and the upload gate cannot drift apart.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Mapping
from uuid import UUID

from platform_api.services.release_passport import (
    TIER_LABELS,
    ModelUse,
    OriginalitySignals,
    ProvenanceInput,
    ReleasePassport,
    build_release_passport,
    count_tiers,
    worst_tier,
)

_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def load_json(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    return value


def models_from_row(value: Any) -> tuple[ModelUse, ...]:
    raw = load_json(value, [])
    if not isinstance(raw, list):
        return ()
    models: list[ModelUse] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        provider = str(item.get("provider") or "").strip()
        if not provider:
            continue
        models.append(
            ModelUse(
                provider=provider,
                model=item.get("model"),
                role=item.get("role"),
                licensed=item.get("licensed"),
            )
        )
    return tuple(models)


def originality_from_row(value: Any) -> OriginalitySignals | None:
    raw = load_json(value, {})
    if not isinstance(raw, dict) or not raw:
        return None
    return OriginalitySignals(
        template_reuse=raw.get("template_reuse"),
        batch_similarity=raw.get("batch_similarity"),
        uploads_last_24h=raw.get("uploads_last_24h"),
    )


def input_from_row(song_id: UUID, row: Mapping[str, Any] | None) -> ProvenanceInput:
    if row is None:
        return ProvenanceInput(asset_id=str(song_id), contributions={})
    contributions = load_json(row["contributions"], {})
    if not isinstance(contributions, dict):
        contributions = {}
    return ProvenanceInput(
        asset_id=str(song_id),
        title=row["title"],
        artist=row["artist"],
        isrc=row["isrc"],
        contributions=contributions,
        models=models_from_row(row["models"]),
        originality=originality_from_row(row["originality"]),
        declared_tier=row["declared_tier"],
    )


async def batch_is_owned(pool: Any, user_id: str, batch_id: UUID) -> bool:
    owned = await pool.fetchval(
        "SELECT 1 FROM batches WHERE id = $1 AND user_id = $2::uuid",
        batch_id,
        user_id,
    )
    return bool(owned)


async def load_batch_passports(
    pool: Any, user_id: str, batch_id: UUID
) -> list[ReleasePassport]:
    """Build a passport for every track in a batch, including un-attested ones."""

    rows = await pool.fetch(
        """
        SELECT s.id AS song_id, s.title AS song_title,
               p.title, p.artist, p.isrc, p.contributions, p.models,
               p.originality, p.declared_tier
        FROM songs s
        LEFT JOIN track_provenance p
          ON p.song_id = s.id AND p.user_id = s.user_id
        WHERE s.batch_id = $1 AND s.user_id = $2::uuid
        ORDER BY s.batch_index, s.id
        """,
        batch_id,
        user_id,
    )

    passports: list[ReleasePassport] = []
    for row in rows:
        contributions = load_json(row["contributions"], {})
        if not isinstance(contributions, dict):
            contributions = {}
        data = ProvenanceInput(
            asset_id=str(row["song_id"]),
            title=row["title"] or row["song_title"],
            artist=row["artist"],
            isrc=row["isrc"],
            contributions=contributions,
            models=models_from_row(row["models"]),
            originality=originality_from_row(row["originality"]),
            declared_tier=row["declared_tier"],
        )
        passports.append(build_release_passport(data))
    return passports


def summarise_batch(
    batch_id: UUID, passports: list[ReleasePassport]
) -> dict[str, Any]:
    tiers = [passport.tier for passport in passports]
    summary_tier = worst_tier(tiers)

    warnings: dict[str, dict[str, Any]] = {}
    for passport in passports:
        for warning in passport.warnings:
            warnings.setdefault(warning.code, asdict(warning))
    ordered_warnings = sorted(
        warnings.values(),
        key=lambda item: _SEVERITY_ORDER.get(str(item["severity"]), 3),
    )

    return {
        "batch_id": str(batch_id),
        "track_count": len(passports),
        "tier": summary_tier,
        "tier_label": TIER_LABELS[summary_tier],
        "counts": count_tiers(tiers),
        "tracks": [
            {
                "song_id": passport.asset["id"],
                "title": passport.asset["title"],
                "tier": passport.tier,
                "tier_label": passport.tier_label,
                "confidence": passport.confidence,
            }
            for passport in passports
        ],
        "warnings": ordered_warnings,
    }


async def build_batch_policy_summary(
    pool: Any, user_id: str, batch_id: UUID
) -> dict[str, Any] | None:
    """Aggregate summary for an owned batch, or ``None`` when it is not theirs."""

    if not await batch_is_owned(pool, user_id, batch_id):
        return None
    return summarise_batch(batch_id, await load_batch_passports(pool, user_id, batch_id))
