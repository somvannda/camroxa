"""Seed AI Studio per-call credit pricing.

One visualizer build can call several models: prompt understanding, design,
QA repair, optional vision, and one or more image generations. AI Studio bills
each provider call, so this migration adds two text operations and seeds them
from the closest existing text pricing:

- ``ai_studio_text``   <- ``channel_name``
- ``ai_studio_vision`` <- ``channel_description``

Exact model rows are copied, plus a provider-wide fallback (``sub_model = ''``)
so a newly routed model is not unbillable. Image assets keep using
``visualizer_asset`` from migration 217.

Revision ID: 219
Revises: 218
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "219"
down_revision = "218"
branch_labels = None
depends_on = None

_PAIRS = (
    ("ai_studio_text", "channel_name"),
    ("ai_studio_vision", "channel_description"),
)


def upgrade() -> None:
    for target, source in _PAIRS:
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
                '{target}',
                COALESCE(cp.sub_model, ''),
                cp.credits_per_operation,
                cp.external_cost_cents,
                cp.needs_review,
                NOW(),
                NOW()
            FROM credit_pricing cp
            WHERE cp.operation_type = '{source}'
              AND NOT EXISTS (
                  SELECT 1 FROM credit_pricing existing
                  WHERE existing.ai_service = cp.ai_service
                    AND existing.operation_type = '{target}'
                    AND COALESCE(existing.sub_model, '') = COALESCE(cp.sub_model, '')
              )
            """
        )
        op.execute(
            f"""
            INSERT INTO credit_pricing (
                id, ai_service, operation_type, sub_model,
                credits_per_operation, external_cost_cents, needs_review,
                created_at, updated_at
            )
            SELECT DISTINCT ON (cp.ai_service)
                gen_random_uuid(),
                cp.ai_service,
                '{target}',
                '',
                cp.credits_per_operation,
                cp.external_cost_cents,
                cp.needs_review,
                NOW(),
                NOW()
            FROM credit_pricing cp
            WHERE cp.operation_type = '{source}'
              AND NOT EXISTS (
                  SELECT 1 FROM credit_pricing existing
                  WHERE existing.ai_service = cp.ai_service
                    AND existing.operation_type = '{target}'
                    AND COALESCE(existing.sub_model, '') = ''
              )
            ORDER BY cp.ai_service, cp.needs_review ASC, cp.credits_per_operation
            """
        )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM credit_pricing
        WHERE operation_type IN ('ai_studio_text', 'ai_studio_vision')
        """
    )
