"""Release Passport evidence for a generated track.

YouTube Music now sorts releases into No / Partly / Fully Gen AI and a Fully Gen
AI tier is excluded from subscription payouts; Tidal rejects wholly AI tracks
from 2026-12-09. The evidence is the source of truth: the tier and passport are
recomputed from it, never edited in place. ``passport_snapshot`` freezes what the
creator saw at save time as an audit trail.

Revision ID: 221
Revises: 220
Create Date: 2026-12-07
"""

from __future__ import annotations

from alembic import op

revision = "221"
down_revision = "220"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS track_provenance (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            task_id UUID NOT NULL REFERENCES suno_tasks(id) ON DELETE CASCADE,
            title TEXT,
            artist TEXT,
            isrc TEXT,
            -- Per-role evidence: lyrics, composition, vocals, instrumentation,
            -- production, artwork, video -> human | ai | ai_assisted | none | unknown.
            contributions JSONB NOT NULL DEFAULT '{}'::jsonb,
            -- Provider/model records with the licence signal used by distributors.
            models JSONB NOT NULL DEFAULT '[]'::jsonb,
            -- Optional batch signals: template_reuse, batch_similarity, uploads_last_24h.
            originality JSONB NOT NULL DEFAULT '{}'::jsonb,
            declared_tier TEXT
                CHECK (declared_tier IN ('none', 'partly', 'fully', 'unknown')),
            tier TEXT NOT NULL DEFAULT 'unknown'
                CHECK (tier IN ('none', 'partly', 'fully', 'unknown')),
            passport_snapshot JSONB,
            passport_generated_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, task_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_track_provenance_user_updated
            ON track_provenance (user_id, updated_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_track_provenance_tier
            ON track_provenance (tier)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS track_provenance")
