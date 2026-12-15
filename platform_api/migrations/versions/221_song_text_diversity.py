"""Shared song text registry for cross-user title/lyrics/description uniqueness.

Revision ID: 221
Revises: 220
Create Date: 2026-12-15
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
        CREATE TABLE IF NOT EXISTS song_text_registry (
            id BIGSERIAL PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('title', 'lyrics', 'prompt')),
            hash TEXT NOT NULL,
            text TEXT NOT NULL,
            norm TEXT NOT NULL,
            opening_line TEXT NOT NULL DEFAULT '',
            hook TEXT NOT NULL DEFAULT '',
            simhash BIGINT,
            language TEXT,
            user_id UUID,
            batch_id UUID,
            song_id UUID,
            source TEXT NOT NULL DEFAULT 'custom_draft',
            provider TEXT,
            model TEXT,
            status TEXT NOT NULL DEFAULT 'reserved'
                CHECK (status IN ('reserved', 'final')),
            reservation_token TEXT,
            reserved_at TIMESTAMPTZ,
            finalized_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_song_text_registry_kind_hash
            ON song_text_registry(kind, hash)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_song_text_registry_recent
            ON song_text_registry(kind, finalized_at DESC)
            WHERE status = 'final'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_song_text_registry_song
            ON song_text_registry(song_id, kind)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_song_text_registry_user
            ON song_text_registry(user_id, finalized_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_song_text_registry_created
            ON song_text_registry(kind, created_at DESC)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_song_text_registry_created")
    op.execute("DROP INDEX IF EXISTS idx_song_text_registry_user")
    op.execute("DROP INDEX IF EXISTS idx_song_text_registry_song")
    op.execute("DROP INDEX IF EXISTS idx_song_text_registry_recent")
    op.execute("DROP INDEX IF EXISTS ux_song_text_registry_kind_hash")
    op.execute("DROP TABLE IF EXISTS song_text_registry")
