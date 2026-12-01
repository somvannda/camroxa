"""AI Studio asset dedupe keys.

Revision ID: 218
Revises: 217
Create Date: 2026-11-30

A stable hash of prompt, geometry, transparency intent and model lets a build
reuse an existing stored image for the same user instead of paying the provider
again.
"""

from __future__ import annotations

from alembic import op

revision = "218"
down_revision = "217"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE ai_studio_assets
        ADD COLUMN IF NOT EXISTS dedupe_key TEXT
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_assets_dedupe
        ON ai_studio_assets(user_id, dedupe_key)
        WHERE dedupe_key IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_ai_studio_assets_dedupe")
    op.execute(
        """
        ALTER TABLE ai_studio_assets
        DROP COLUMN IF EXISTS dedupe_key
        """
    )
