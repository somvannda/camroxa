"""Register the Pro AI image relay models and seed their credit pricing.

Pro AI (pro-ai.cc) is an OpenAI-compatible image relay. Two GPT Image models
are registered under the new ``proai`` provider:

  - ``gpt-image-2.6``       background images (requested at quality=high)
  - ``gpt-image-2.6-flare`` thumbnails (requested at quality=high)

Plan (admin request, 2026-12-27):
  - provider cost  $0.015 / image
  - selling price  $0.02  / image  (4 credits at the $0.005 Global Credit Value)
  - provider cost  3 credits (30,000 micro-units) at the same GCV
  - list price     4 credits (40,000 micro-units) -> 25% margin

Rows are seeded for every image operation so the models can be routed to any
image slot (background_image, thumbnail_image, channel_logo, channel_cover,
visualizer_asset). Routing itself stays an admin choice in AI Routing.

Idempotent: re-running inserts nothing that already exists.

Revision ID: 226
Revises: 225
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "226"
down_revision = "225"
branch_labels = None
depends_on = None

_PROVIDER = "proai"
_MODELS = ("gpt-image-2.6", "gpt-image-2.6-flare")
_IMAGE_OPERATIONS = (
    "channel_logo",
    "channel_cover",
    "background_image",
    "thumbnail_image",
    "visualizer_asset",
)
# $0.02 sell / $0.015 cost at the $0.005 Global Credit Value.
# credit_pricing stores micro-units: 1 credit = 10,000 units.
_SELL_CREDIT_UNITS = 40_000  # 4.00 credits = $0.02
_COST_CREDIT_UNITS = 30_000  # 3.00 credits = $0.015
_COST_USD = 0.015


def upgrade() -> None:
    for model in _MODELS:
        for operation in _IMAGE_OPERATIONS:
            op.execute(
                sa.text(
                    """
                    INSERT INTO credit_pricing (
                        ai_service,
                        operation_type,
                        sub_model,
                        credits_per_operation,
                        external_cost_cents,
                        needs_review,
                        created_at,
                        updated_at
                    )
                    SELECT
                        :provider,
                        :operation,
                        :model,
                        :sell_units,
                        :cost_units,
                        FALSE,
                        NOW(),
                        NOW()
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM credit_pricing AS existing
                        WHERE existing.ai_service = :provider
                          AND existing.operation_type = :operation
                          AND existing.sub_model = :model
                    )
                    """
                ).bindparams(
                    provider=_PROVIDER,
                    operation=operation,
                    model=model,
                    sell_units=_SELL_CREDIT_UNITS,
                    cost_units=_COST_CREDIT_UNITS,
                )
            )
            op.execute(
                sa.text(
                    """
                    INSERT INTO ai_model_costs (
                        ai_service,
                        sub_model,
                        operation_type,
                        cost_usd,
                        notes,
                        source,
                        created_at,
                        updated_at
                    )
                    SELECT
                        :provider,
                        :model,
                        :operation,
                        :cost_usd,
                        'Auto-estimated from registry cost tier',
                        'registry',
                        NOW(),
                        NOW()
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM ai_model_costs AS existing
                        WHERE existing.ai_service = :provider
                          AND existing.sub_model = :model
                          AND existing.operation_type = :operation
                    )
                    """
                ).bindparams(
                    provider=_PROVIDER,
                    operation=operation,
                    model=model,
                    cost_usd=_COST_USD,
                )
            )


def downgrade() -> None:
    for model in _MODELS:
        op.execute(
            sa.text(
                """
                DELETE FROM ai_model_costs
                WHERE ai_service = :provider
                  AND sub_model = :model
                """
            ).bindparams(provider=_PROVIDER, model=model)
        )
        op.execute(
            sa.text(
                """
                DELETE FROM credit_pricing
                WHERE ai_service = :provider
                  AND sub_model = :model
                """
            ).bindparams(provider=_PROVIDER, model=model)
        )
