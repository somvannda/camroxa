"""Per-batch Original custom mode toggle (SLAI title/lyrics + structure templates)."""

from __future__ import annotations

from alembic import op

revision = "222"
down_revision = "221"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE batches
        ADD COLUMN IF NOT EXISTS use_original_custom_mode BOOLEAN NOT NULL DEFAULT FALSE
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE batches
        DROP COLUMN IF EXISTS use_original_custom_mode
        """
    )
