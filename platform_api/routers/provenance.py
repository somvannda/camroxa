"""Release Passport API: AI-provenance evidence and destination verdicts.

A track's evidence is the source of truth. The tier and the passport are always
recomputed from it, so a policy change (for example Tidal's 2026-12-09 removal of
wholly AI tracks) re-evaluates old tracks instead of leaving a stale label.

Every route is scoped to a ``songs`` row owned by the caller, so a passport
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
    distributor_declaration,
    passport_to_dict,
    passport_to_json,
)
from platform_api.services.release_passport_batch import (
    build_batch_policy_summary,
    input_from_row,
    load_json,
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
    "song_id, user_id, title, artist, isrc, contributions, models, originality, "
    "declared_tier, tier, passport_generated_at, created_at, updated_at"
)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _input_from_payload(song_id: UUID, payload: ProvenanceUpsertPayload) -> ProvenanceInput:
    return ProvenanceInput(
        asset_id=str(song_id),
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
        "song_id": str(row["song_id"]),
        "title": row["title"],
        "artist": row["artist"],
        "isrc": row["isrc"],
        "contributions": load_json(row["contributions"], {}),
        "models": load_json(row["models"], []),
        "originality": load_json(row["originality"], {}),
        "declared_tier": row["declared_tier"],
        "tier": row["tier"],
        "passport_generated_at": row["passport_generated_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _require_owned_song(pool: Any, song_id: UUID, user_id: str) -> None:
    owned = await pool.fetchval(
        "SELECT 1 FROM songs WHERE id = $1 AND user_id = $2::uuid",
        song_id,
        user_id,
    )
    if not owned:
        raise HTTPException(status_code=404, detail="Track not found.")


async def _fetch_row(pool: Any, song_id: UUID, user_id: str) -> Mapping[str, Any] | None:
    return await pool.fetchrow(
        f"SELECT {_SELECT_COLUMNS} FROM track_provenance WHERE song_id = $1 AND user_id = $2::uuid",
        song_id,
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
        SELECT p.song_id, p.title, p.tier, p.declared_tier, p.updated_at,
               s.title AS song_title, s.batch_id
        FROM track_provenance p
        JOIN songs s ON s.id = p.song_id
        WHERE p.user_id = $1::uuid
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

    summary = await build_batch_policy_summary(pool, ctx.user_id, batch_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Batch not found.")
    return summary


@router.get("/tracks/{song_id}")
async def get_track_provenance(
    song_id: UUID,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    await _require_owned_song(pool, song_id, ctx.user_id)
    row = await _fetch_row(pool, song_id, ctx.user_id)
    passport = build_release_passport(input_from_row(song_id, row))
    return {
        "song_id": str(song_id),
        "provenance": _evidence_payload(row),
        "passport": passport_to_dict(passport),
        "declaration": asdict(distributor_declaration(passport)),
    }


@router.put("/tracks/{song_id}")
async def upsert_track_provenance(
    song_id: UUID,
    payload: ProvenanceUpsertPayload,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    await _require_owned_song(pool, song_id, ctx.user_id)
    data = _input_from_payload(song_id, payload)
    passport = build_release_passport(data)
    snapshot = passport_to_dict(passport)

    row = await pool.fetchrow(
        f"""
        INSERT INTO track_provenance (
            user_id, song_id, title, artist, isrc, contributions, models,
            originality, declared_tier, tier, passport_snapshot,
            passport_generated_at, updated_at
        )
        VALUES (
            $1::uuid, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8::jsonb, $9, $10,
            $11::jsonb, NOW(), NOW()
        )
        ON CONFLICT (user_id, song_id) DO UPDATE SET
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
        song_id,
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
        "song_id": str(song_id),
        "provenance": _evidence_payload(row),
        "passport": snapshot,
        "declaration": asdict(distributor_declaration(passport)),
    }


@router.post("/tracks/{song_id}/preview")
async def preview_track_passport(
    song_id: UUID,
    payload: ProvenanceUpsertPayload,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> dict[str, Any]:
    """Compute a passport from unsaved evidence so the editor can show the tier live."""

    await _require_owned_song(pool, song_id, ctx.user_id)
    passport = build_release_passport(_input_from_payload(song_id, payload))
    return {
        "song_id": str(song_id),
        "passport": passport_to_dict(passport),
        "declaration": asdict(distributor_declaration(passport)),
    }


@router.get("/tracks/{song_id}/passport")
async def download_track_passport(
    song_id: UUID,
    ctx: CurrentUserDep,
    pool: DbPoolDep,
) -> Response:
    await _require_owned_song(pool, song_id, ctx.user_id)
    row = await _fetch_row(pool, song_id, ctx.user_id)
    passport = build_release_passport(input_from_row(song_id, row))
    return Response(
        content=passport_to_json(passport),
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="release-passport-{song_id}.json"'
            )
        },
    )
