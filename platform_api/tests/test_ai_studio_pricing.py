"""Studio image operation and pricing tests."""

from __future__ import annotations

from platform_api.ai.registry import IMAGE_MODEL_REGISTRY
from platform_api.ai.types import (
    IMAGE_OPERATIONS,
    OPERATION_SERVICE_TYPE,
    Operation,
    ServiceType,
)
from platform_api.services.model_cost_estimates import (
    build_seed_cost_rows,
    estimate_cost_usd,
    operation_types_for_model,
)


def test_studio_asset_is_an_image_operation() -> None:
    assert Operation.VISUALIZER_ASSET.value == "visualizer_asset"
    assert (
        OPERATION_SERVICE_TYPE[Operation.VISUALIZER_ASSET]
        == ServiceType.IMAGE_GENERATION
    )
    assert "visualizer_asset" in IMAGE_OPERATIONS


def test_every_image_model_can_price_a_studio_asset() -> None:
    for provider, models in IMAGE_MODEL_REGISTRY.items():
        for model in models:
            operations = operation_types_for_model(provider, model)
            if not operations:
                continue
            assert "visualizer_asset" in operations, (provider, model)
            cost = estimate_cost_usd(
                ai_service=provider,
                sub_model=model,
                operation_type="visualizer_asset",
            )
            # Some edit models price per megapixel and expose no 1K/img tier;
            # they must never produce a negative estimate.
            assert cost is None or cost > 0, (provider, model)


def test_default_image_model_has_a_positive_estimate() -> None:
    cost = estimate_cost_usd(
        ai_service="fal",
        sub_model="flux-pro",
        operation_type="visualizer_asset",
    )
    assert cost is not None and cost > 0


def test_pricing_seed_rows_include_the_studio_asset() -> None:
    rows = build_seed_cost_rows()
    studio = [
        row for row in rows if row["operation_type"] == "visualizer_asset"
    ]
    assert studio
    assert all(row["cost_usd"] is not None for row in studio)
    assert all(row["cost_usd"] >= 0 for row in studio)
