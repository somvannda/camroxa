"""Provider-wide fallback price for AI Studio image assets.

Migration 217 copied exact ``visualizer_asset`` rows from ``background_image``.
A routed model without an exact row (for example a new FAL model) still needs a
price; this adds a provider-wide fallback per image provider.

Revision ID: 220
Revises: 219
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "220"
down_revision = "219"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO credit_pricing (
            id, ai_service, operation_type, sub_model,
            credits_per_operation, external_cost_cents, needs_review,
            created_at, updated_at
        )
        SELECT DISTINCT ON (cp.ai_service)
            gen_random_uuid(),
            cp.ai_service,
            'visualizer_asset',
            '',
            cp.credits_per_operation,
            cp.external_cost_cents,
            cp.needs_review,
            NOW(),
            NOW()
        FROM credit_pricing cp
        WHERE cp.operation_type = 'visualizer_asset'
          AND COALESCE(cp.sub_model, '') <> ''
          AND NOT EXISTS (
              SELECT 1 FROM credit_pricing existing
              WHERE existing.ai_service = cp.ai_service
                AND existing.operation_type = 'visualizer_asset'
                AND COALESCE(existing.sub_model, '') = ''
          )
        ORDER BY cp.ai_service, cp.needs_review ASC, cp.credits_per_operation
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM credit_pricing
        WHERE operation_type = 'visualizer_asset'
          AND COALESCE(sub_model, '') = ''
        """
    )
