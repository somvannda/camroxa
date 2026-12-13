"""The upload gate reports the batch's Release Passport verdict."""

from __future__ import annotations

from types import SimpleNamespace

from platform_api.services.youtube_connection_service import YouTubeConnectionService


def _job() -> SimpleNamespace:
    return SimpleNamespace(
        job_uid="job-1",
        status="pending",
        profile_id="profile-1",
        batch_id="batch-1",
        role="OK",
        file_path="C:/run/merged.mp4",
    )


def test_fully_ai_upload_says_ad_revenue_only() -> None:
    result = YouTubeConnectionService._to_merge_upload_result(
        _job(),
        None,
        {
            "tier": "fully",
            "tier_label": "Fully Gen AI",
            "warnings": [
                {
                    "code": "FULLY_AI_SUBSCRIPTION_EXCLUDED",
                    "severity": "critical",
                    "message": "Excluded from subscription payouts.",
                }
            ],
        },
    )

    assert result.ai_tier == "fully"
    assert result.ai_tier_label == "Fully Gen AI"
    assert result.subscription_payout_eligible is False
    assert "ad revenue only" in result.message
    assert result.policy_warnings[0]["code"] == "FULLY_AI_SUBSCRIPTION_EXCLUDED"


def test_partly_ai_upload_stays_subscription_eligible() -> None:
    result = YouTubeConnectionService._to_merge_upload_result(
        _job(),
        None,
        {"tier": "partly", "tier_label": "Partly Gen AI", "warnings": []},
    )

    assert result.subscription_payout_eligible is True
    assert "ad revenue only" not in result.message


def test_unknown_tier_is_not_certified() -> None:
    result = YouTubeConnectionService._to_merge_upload_result(
        _job(),
        None,
        {"tier": "unknown", "tier_label": "Unknown", "warnings": []},
    )

    assert result.subscription_payout_eligible is None
    assert result.ai_tier == "unknown"


def test_missing_provenance_leaves_the_upload_unchanged() -> None:
    result = YouTubeConnectionService._to_merge_upload_result(_job(), None, None)

    assert result.ai_tier is None
    assert result.subscription_payout_eligible is None
    assert result.policy_warnings == ()
    assert result.message == "Merged upload job queued."
