"""Batch-level Release Passport loading and aggregation.

The single-track engine lives in :mod:`platform_api.services.release_passport`
and stays database-free. This module is the one place that reads the evidence
rows, so the passport router and the upload gate cannot drift apart.
"""

from __future__ import annotations

import json
import re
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


async def _load_batch_rows(pool: Any, user_id: str, batch_id: UUID) -> list[Any]:
    return await pool.fetch(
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


def _merge_originality(
    stored: OriginalitySignals | None, fallback: OriginalitySignals | None
) -> OriginalitySignals | None:
    """Stored evidence wins; the batch signals fill only the missing fields."""

    if stored is None and fallback is None:
        return None
    return OriginalitySignals(
        template_reuse=(
            stored.template_reuse
            if stored and stored.template_reuse is not None
            else fallback.template_reuse
            if fallback
            else None
        ),
        batch_similarity=(
            stored.batch_similarity
            if stored and stored.batch_similarity is not None
            else fallback.batch_similarity
            if fallback
            else None
        ),
        uploads_last_24h=(
            stored.uploads_last_24h
            if stored and stored.uploads_last_24h is not None
            else fallback.uploads_last_24h
            if fallback
            else None
        ),
    )


def _build_passports(
    rows: list[Any], fallback: OriginalitySignals | None = None
) -> list[ReleasePassport]:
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
            originality=_merge_originality(
                originality_from_row(row["originality"]), fallback
            ),
            declared_tier=row["declared_tier"],
        )
        passports.append(build_release_passport(data))
    return passports


async def load_batch_passports(
    pool: Any, user_id: str, batch_id: UUID
) -> list[ReleasePassport]:
    """Build a passport for every track in a batch, including un-attested ones."""

    return _build_passports(await _load_batch_rows(pool, user_id, batch_id))


_TITLE_TOKEN_RE = re.compile(r"[a-z0-9]+")
_TITLE_NOISE_RE = re.compile(
    r"\((?:official|lyrics?|audio|video|hd|4k|visuali[sz]er)[^)]*\)|\[[^\]]*\]",
    re.IGNORECASE,
)


def _title_tokens(title: str | None) -> set[str]:
    text = _TITLE_NOISE_RE.sub(" ", str(title or ""))
    return set(_TITLE_TOKEN_RE.findall(text.lower()))


def title_similarity(left: str | None, right: str | None) -> float:
    """Token Jaccard similarity between two titles, 0..1."""

    a = _title_tokens(left)
    b = _title_tokens(right)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def batch_title_similarity(titles: list[str | None]) -> float:
    """The most similar pair in the batch; the signal that catches duplicates."""

    values = [title for title in titles if str(title or "").strip()]
    if len(values) < 2:
        return 0.0
    return max(
        title_similarity(values[i], values[j])
        for i in range(len(values))
        for j in range(i + 1, len(values))
    )


async def batch_uploads_last_24h(pool: Any, user_id: str) -> int:
    count = await pool.fetchval(
        """
        SELECT count(*) FROM songs
        WHERE user_id = $1::uuid AND created_at >= NOW() - INTERVAL '24 hours'
        """,
        user_id,
    )
    return int(count or 0)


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

    rows = await _load_batch_rows(pool, user_id, batch_id)
    # First pass only to read titles; then rebuild with the computed signals so
    # the ORIGINALITY_RISK warning reflects the real catalogue, not client input.
    draft = _build_passports(rows)
    signals = OriginalitySignals(
        batch_similarity=batch_title_similarity(
            [passport.asset["title"] for passport in draft]
        ),
        uploads_last_24h=await batch_uploads_last_24h(pool, user_id),
    )
    passports = _build_passports(rows, signals)
    return summarise_batch(batch_id, passports)
