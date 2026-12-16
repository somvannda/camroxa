"""Allow a 16:9 and a 9:16 background image job to coexist per album/channel."""

from __future__ import annotations

from alembic import op

revision = "223"
down_revision = "222"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_image_jobs_album_channel_kind")
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_image_jobs_album_channel_kind_resolution
        ON image_jobs (batch_id, profile_id, kind, channel_role, resolution)
        WHERE batch_id IS NOT NULL AND profile_id IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM image_jobs
        WHERE id IN (
            SELECT id
            FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY batch_id, profile_id, kind, channel_role
                           ORDER BY created_at ASC, id ASC
                       ) AS rn
                FROM image_jobs
                WHERE batch_id IS NOT NULL
                  AND profile_id IS NOT NULL
            ) ranked
            WHERE rn > 1
        )
        """
    )
    op.execute("DROP INDEX IF EXISTS uq_image_jobs_album_channel_kind_resolution")
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_image_jobs_album_channel_kind
        ON image_jobs (batch_id, profile_id, kind, channel_role)
        WHERE batch_id IS NOT NULL AND profile_id IS NOT NULL
        """
    )
