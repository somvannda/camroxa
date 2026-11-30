"""Register the AI Visualizer Studio image operation and seed its pricing.

``visualizer_asset`` generates one standalone image asset for an AI Studio
composition. It is an image operation, so it shares the image model roadmap and
fallback chain.

Pricing: live installations already price ``background_image`` for every image
model. The studio asset has the same provider economics, so this migration
clones those rows into ``visualizer_asset`` in both pricing tables. A fresh
install with no image prices stays empty here; the admin pricing generator adds
the operation from the registry once costs are generated.

Revision ID: 217
Revises: 216
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "217"
down_revision = "216"
branch_labels = None
depends_on = None

_OPERATION = "visualizer_asset"
_SOURCE_OPERATION = "background_image"


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO credit_pricing (
            id, ai_service, operation_type, sub_model,
            credits_per_operation, external_cost_cents, needs_review,
            created_at, updated_at
        )
        SELECT
            gen_random_uuid(),
            cp.ai_service,
            '{_OPERATION}',
            COALESCE(cp.sub_model, ''),
            cp.credits_per_operation,
            cp.external_cost_cents,
            cp.needs_review,
            NOW(),
            NOW()
        FROM credit_pricing cp
        WHERE cp.operation_type = '{_SOURCE_OPERATION}'
          AND NOT EXISTS (
              SELECT 1 FROM credit_pricing existing
              WHERE existing.ai_service = cp.ai_service
                AND existing.operation_type = '{_OPERATION}'
                AND COALESCE(existing.sub_model, '') = COALESCE(cp.sub_model, '')
          )
        """
    )
    op.execute(
        f"""
        INSERT INTO ai_model_costs (
            ai_service, sub_model, operation_type, cost_usd, notes, source,
            created_at, updated_at
        )
        SELECT
            mc.ai_service,
            COALESCE(mc.sub_model, ''),
            '{_OPERATION}',
            mc.cost_usd,
            COALESCE(mc.notes, 'Cloned from {_SOURCE_OPERATION}'),
            mc.source,
            NOW(),
            NOW()
        FROM ai_model_costs mc
        WHERE mc.operation_type = '{_SOURCE_OPERATION}'
          AND NOT EXISTS (
              SELECT 1 FROM ai_model_costs existing
              WHERE existing.ai_service = mc.ai_service
                AND existing.operation_type = '{_OPERATION}'
                AND COALESCE(existing.sub_model, '') = COALESCE(mc.sub_model, '')
          )
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DELETE FROM credit_pricing
        WHERE operation_type = '{_OPERATION}'
        """
    )
    op.execute(
        f"""
        DELETE FROM ai_model_costs
        WHERE operation_type = '{_OPERATION}'
        """
    )
