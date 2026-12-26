"""Per-channel music brief and the theme each batch used."""

from __future__ import annotations

from alembic import op

revision = "224"
down_revision = "223"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE channel_profiles
        ADD COLUMN IF NOT EXISTS music_config JSONB NOT NULL DEFAULT '{}'::jsonb
        """
    )
    op.execute("ALTER TABLE batches ADD COLUMN IF NOT EXISTS music_theme VARCHAR(80)")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_batches_profile_music_theme
        ON batches (ok_profile_id, created_at DESC)
        WHERE music_theme IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_batches_profile_music_theme")
    op.execute("ALTER TABLE batches DROP COLUMN IF EXISTS music_theme")
    op.execute("ALTER TABLE channel_profiles DROP COLUMN IF EXISTS music_config")
