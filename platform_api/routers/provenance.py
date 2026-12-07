"""Release Passport API: AI-provenance evidence and destination verdicts.

A track's evidence is the source of truth. The tier and the passport are always
recomputed from it, so a policy change (for example Tidal's 2026-12-09 removal of
wholly AI tracks) re-evaluates old tracks instead of leaving a stale label.

Every route is scoped to a ``suno_tasks`` row owned by the caller, so a passport
can never be attached to somebody else's track.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Annotated, Any, Mapping
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator

from platform_api.dependencies import get_db_pool
from platform_api.middleware.auth import AuthContext, get_current_user
from platform_api.services.release_passport import (
    CONTRIBUTION_ROLES,
    CONTRIBUTION_VALUES,
    TIDAL_AI_BAN_EFFECTIVE,
    TIER_LABELS,
    AiTier,
    ContributionRole,
    ModelUse,
    OriginalitySignals,
    ProvenanceInput,
    build_release_passport,
    count_tiers,
    passport_to_dict,
    passport_to_json,
    worst_tier,
)

router = APIRouter(prefix="/provenance", tags=["release-passport"])

CurrentUserDep = Annotated[AuthContext, Depends(get_current_user)]
DbPoolDep = Annotated[Any, Depends(get_db_pool)]


class ModelUsePayload(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    model: str | None = Field(default=None, max_length=120)
    role: ContributionRole | None = None
    licensed: bool | None = None


class OriginalityPayload(BaseModel):
    template_reuse: float | None = Field(default=None, ge=0, le=1)
    batch_similarity: float | None = Field(default=None, ge=0, le=1)
    uploads_last_24h: int | None = Field(default=None, ge=0, le=100_000)


class ProvenanceUpsertPayload(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    isrc: str | None = Field(default=None, max_length=32)
    contributions: dict[str, str] = Field(default_factory=dict)
    models: list[ModelUsePayload] = Field(default_factory=list, max_length=20)
    originality: OriginalityPayload | None = None
    declared_tier: AiTier | None = None

    @field_validator("contributions")
    @classmethod
    def _validate_contributions(cls, value: dict[str, str]) -> dict[str, str]:
        for role, entry in value.items():
            if role not in CONTRIBUTION_ROLES:
                raise ValueError(f"Unknown contribution role: {role}")
            if entry not in CONTRIBUTION_VALUES:
                raise ValueError(f"Invalid value for {role}: {entry}")
        return value


_SELECT_COLUMNS = (
    "task_id, user_id, title, artist, isrc, contributions, models, originality, "
    "declared_tier, tier, passport_generated_at, created_at, updated_at"
)


def _load_json(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    return value


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _models_from_row(value: Any) -> tuple[ModelUse, ...]:
    raw = _load_json(value, [])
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


def _originality_from_row(value: Any) -> OriginalitySignals | None:
    raw = _load_json(value, {})
    if not isinstance(raw, dict) or not raw:
        return None
    return OriginalitySignals(
        template_reuse=raw.get("template_reuse"),
        batch_similarity=raw.get("batch_similarity"),
        uploads_last_24h=raw.get("uploads_last_24h"),
    )


def _input_from_row(task_id: UUID, row: Mapping[str, Any] | None) -> ProvenanceInput:
    if row is None:
        return ProvenanceInput(asset_id=str(task_id), contributions={})
    contributions = _load_json(row["contributions"], {})
    if not isinstance(contributions, dict):
        contributions = {}
    return ProvenanceInput(
        asset_id=str(task_id),
        title=row["title"],
        artist=row["artist"],
        isrc=row["isrc"],
        contributions=contributions,
        models=_models_from_row(row["models"]),
        originality=_originality_from_row(row["originality"]),
        declared_tier=row["declared_tier"],
    )


def _input_from_payload(task_id: UUID, payload: ProvenanceUpsertPayload) -> ProvenanceInput:
    return ProvenanceInput(
        asset_id=str(task_id),
        title=payload.title,
        artist=payload.artist,
        isrc=payload.isrc,
        contributions=dict(payload.contributions),
        models=tuple(
            ModelUse(
                provider=model.provider,
                model=model.model,
                role=model.role,
                licensed=model.licensed,
            )
            for model in payload.models
        ),
        originality=(
            OriginalitySignals(
                template_reuse=payload.originality.template_reuse,
                batch_similarity=payload.originality.batch_similarity,
                uploads_last_24h=payload.originality.uploads_last_24h,
            )
            if payload.originality is not None
            else None
        ),
        declared_tier=payload.declared_tier,
    )


def _evidence_payload(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "task_id": str(row["task_id"]),
        "title": row["title"],
        "artist": row["artist"],
        "isrc": row["isrc"],
        "contributions": _load_json(row["contributions"], {}),
        "models": _load_json(row["models"], []),
        "originality": _load_json(row["originality"], {}),
        "declared_tier": row["declared_tier"],
        "tier": row["tier"],
        "passport_generated_at": row["passport_generated_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _require_owned_task(pool: Any, task_id: UUID, user_id: str) -> None:
    owned = await pool.fetchval(
        "SELECT 1 FROM suno_tasks WHERE id = $1 AND user_id = $2",
        task_id,
        user_id,
    )
    if not owned:
        raise HTTPException(status_code=404, detail="Track not found.")


async def _fetch_row(pool: Any, task_id: UUID, user_id: str) -> Mapping[str, Any] | None:
    return await pool.fetchrow(
        f"SELECT {_SELECT_COLUMNS} FROM track_provenance WHERE task_id = $1 AND user_id = $2",
        task_id,
        user_id,
    )


@router.get("/policy")
async def get_release_policy(_ctx: CurrentUserDep) -> dict[str, Any]:
    """The policy version the engine currently encodes, for the UI to display."""

    return {
        "version": "2026-12-07",
        "passport_schema": "camxora.release-passport/1",
        "tiers": TIER_LABELS,
        "roles": list(CONTRIBUTION_ROLES),
        "values": sorted(CONTRIBUTION_VALUES),
        "tidal_ai_ban_effective": TIDAL_AI_BAN_EFFECTIVE.isoformat(),
        "highlights": [
            "Fully Gen AI tracks are excluded from YouTube Premium / YouTube Music subscription payouts.",
            "YouTube recommendations reduce low-quality AI tracks; AI-assisted work stays eligible.",
            "Tidal rejects wholly AI-generated deliveries from 2026-12-09.",
            "Disclosure is declared through the distributor (DDEX / CSV) and checked by YouTube detection.",
        ],
    }


@router.get("/tracks")
async def list_track_provenance(
    ctx: CurrentUserDep,
    pool: DbPoolDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Recent passports for the caller, for a dashboard or release queue."""

    rows = await pool.fetch(
        """
        SELECT p.task_id, p.title, p.tier, p.declared_tier, p.updated_at,
               t.title AS task_title, t.batch_id
        FROM track_provenance p
        JOIN suno_tasks t ON t.id = p.task_id
        WHERE p.user_id = $1
        ORDER BY p.updated_at DESC
        LIMIT $2 OFFSET $3
        """,
        ctx.user_id,
        limit,
        offset,
    )
    return {"items": [dict(row) for row in rows], "limit": limit, "offset": offset}


@router.get("/batches/{batch_id}")
async def get_batch_release_passport(
    batch_id: UUID,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    """Aggregate verdict for a batch, for the export / upload screen."""

    owned = await pool.fetchval(
        "SELECT 1 FROM batches WHERE id = $1 AND user_id = $2",
        batch_id,
        ctx.user_id,
    )
    if not owned:
        raise HTTPException(status_code=404, detail="Batch not found.")

    rows = await pool.fetch(
        """
        SELECT t.id AS task_id, t.title AS task_title,
               p.title, p.artist, p.isrc, p.contributions, p.models,
               p.originality, p.declared_tier
        FROM suno_tasks t
        LEFT JOIN track_provenance p
          ON p.task_id = t.id AND p.user_id = t.user_id
        WHERE t.batch_id = $1 AND t.user_id = $2
        ORDER BY t.created_at, t.id
        """,
        batch_id,
        ctx.user_id,
    )

    passports = []
    for row in rows:
        contributions = _load_json(row["contributions"], {})
        if not isinstance(contributions, dict):
            contributions = {}
        data = ProvenanceInput(
            asset_id=str(row["task_id"]),
            title=row["title"] or row["task_title"],
            artist=row["artist"],
            isrc=row["isrc"],
            contributions=contributions,
            models=_models_from_row(row["models"]),
            originality=_originality_from_row(row["originality"]),
            declared_tier=row["declared_tier"],
        )
        passports.append(build_release_passport(data))

    tiers = [passport.tier for passport in passports]
    summary_tier = worst_tier(tiers)

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    warnings: dict[str, dict[str, Any]] = {}
    for passport in passports:
        for warning in passport.warnings:
            warnings.setdefault(warning.code, asdict(warning))
    ordered_warnings = sorted(
        warnings.values(),
        key=lambda item: severity_order.get(str(item["severity"]), 3),
    )

    return {
        "batch_id": str(batch_id),
        "track_count": len(passports),
        "tier": summary_tier,
        "tier_label": TIER_LABELS[summary_tier],
        "counts": count_tiers(tiers),
        "tracks": [
            {
                "task_id": passport.asset["id"],
                "title": passport.asset["title"],
                "tier": passport.tier,
                "tier_label": passport.tier_label,
                "confidence": passport.confidence,
            }
            for passport in passports
        ],
        "warnings": ordered_warnings,
    }


@router.get("/tracks/{task_id}")
async def get_track_provenance(
    task_id: UUID,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    await _require_owned_task(pool, task_id, ctx.user_id)
    row = await _fetch_row(pool, task_id, ctx.user_id)
    passport = build_release_passport(_input_from_row(task_id, row))
    return {
        "task_id": str(task_id),
        "provenance": _evidence_payload(row),
        "passport": passport_to_dict(passport),
    }


@router.put("/tracks/{task_id}")
async def upsert_track_provenance(
    task_id: UUID,
    payload: ProvenanceUpsertPayload,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    await _require_owned_task(pool, task_id, ctx.user_id)
    data = _input_from_payload(task_id, payload)
    passport = build_release_passport(data)
    snapshot = passport_to_dict(passport)

    row = await pool.fetchrow(
        f"""
        INSERT INTO track_provenance (
            user_id, task_id, title, artist, isrc, contributions, models,
            originality, declared_tier, tier, passport_snapshot,
            passport_generated_at, updated_at
        )
        VALUES (
            $1, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8::jsonb, $9, $10,
            $11::jsonb, NOW(), NOW()
        )
        ON CONFLICT (user_id, task_id) DO UPDATE SET
            title = EXCLUDED.title,
            artist = EXCLUDED.artist,
            isrc = EXCLUDED.isrc,
            contributions = EXCLUDED.contributions,
            models = EXCLUDED.models,
            originality = EXCLUDED.originality,
            declared_tier = EXCLUDED.declared_tier,
            tier = EXCLUDED.tier,
            passport_snapshot = EXCLUDED.passport_snapshot,
            passport_generated_at = EXCLUDED.passport_generated_at,
            updated_at = NOW()
        RETURNING {_SELECT_COLUMNS}
        """,
        ctx.user_id,
        task_id,
        data.title,
        data.artist,
        data.isrc,
        _dumps(dict(data.contributions)),
        _dumps([asdict(model) for model in data.models]),
        _dumps(asdict(data.originality) if data.originality else {}),
        data.declared_tier,
        passport.tier,
        _dumps(snapshot),
    )
    return {
        "task_id": str(task_id),
        "provenance": _evidence_payload(row),
        "passport": snapshot,
    }


@router.get("/tracks/{task_id}/passport")
async def download_track_passport(
    task_id: UUID,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> Response:
    await _require_owned_task(pool, task_id, ctx.user_id)
    row = await _fetch_row(pool, task_id, ctx.user_id)
    passport = build_release_passport(_input_from_row(task_id, row))
    return Response(
        content=passport_to_json(passport),
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="release-passport-{task_id}.json"'
            )
        },
    )
