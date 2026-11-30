"""Let the catalog pin a "Start here" set of templates.

Revision ID: 214
Revises: 213
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "214"
down_revision = "213"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE marketplace_items "
        "ADD COLUMN IF NOT EXISTS is_starter BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE marketplace_items DROP COLUMN IF EXISTS is_starter")
