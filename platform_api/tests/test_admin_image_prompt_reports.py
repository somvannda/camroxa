from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException

from platform_api.routers.admin_image_prompts import (
    _build_image_prompt_report,
    get_image_prompt_reports,
)


def test_build_image_prompt_report_nests_profile_and_style_usage() -> None:
    now = datetime(2026, 12, 3, 10, 30, tzinfo=timezone.utc)
    report = _build_image_prompt_report(
        totals={
            "prompt_uses": 7,
            "profiles": 1,
            "prompts_used": 2,
            "repeat_uses": 5,
            "first_used_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
            "last_used_at": now,
        },
        profiles=[
            {
                "profile_id": "profile-1",
                "profile_name": "Night Drive",
                "user_email": "owner@example.com",
                "user_display_name": "Owner",
                "logo_available": True,
                "prompt_uses": 7,
                "distinct_prompts": 2,
                "repeat_uses": 5,
                "first_used_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
                "last_used_at": now,
            }
        ],
        profile_styles=[
            {
                "profile_id": "profile-1",
                "style_id": "style-bg",
                "kind": "background",
                "name": "Neon Night",
                "uses": 4,
                "days_used": 3,
                "first_used_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
                "last_used_at": now,
            }
        ],
        styles=[
            {
                "style_id": "style-bg",
                "kind": "background",
                "name": "Neon Night",
                "uses": 4,
                "profile_count": 1,
                "first_used_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
                "last_used_at": now,
            }
        ],
        style_profiles=[
            {
                "style_id": "style-bg",
                "profile_id": "profile-1",
                "profile_name": "Night Drive",
                "user_email": "owner@example.com",
                "user_display_name": "Owner",
                "logo_available": True,
                "uses": 4,
                "first_used_at": datetime(2026, 11, 1, tzinfo=timezone.utc),
                "last_used_at": now,
            }
        ],
        by_day=[{"usage_date": date(2026, 12, 3), "uses": 2}],
        generated_at=now,
        kind="background",
        days=30,
    )

    assert report.filters.kind == "background"
    assert report.filters.days == 30
    assert report.totals.repeat_uses == 5
    assert len(report.profiles) == 1
    profile = report.profiles[0]
    assert profile.profile_name == "Night Drive"
    assert profile.logo_available is True
    assert len(profile.styles) == 1
    assert profile.styles[0].name == "Neon Night"
    assert profile.styles[0].days_used == 3
    assert len(report.styles) == 1
    assert report.styles[0].profiles[0].profile_id == "profile-1"
    assert report.by_day[0].usage_date == date(2026, 12, 3)
    assert report.by_day[0].uses == 2


def test_build_image_prompt_report_handles_missing_relations() -> None:
    report = _build_image_prompt_report(
        totals={},
        profiles=[
            {
                "profile_id": "profile-2",
                "profile_name": "No styles",
                "prompt_uses": 1,
                "distinct_prompts": 1,
                "repeat_uses": 0,
            }
        ],
        profile_styles=[],
        styles=[],
        style_profiles=[],
        by_day=[{"usage_date": "2026-12-01", "uses": 1}, {"usage_date": "bad", "uses": 1}],
        generated_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
        kind=None,
        days=None,
    )

    assert report.totals.prompt_uses == 0
    assert report.profiles[0].styles == []
    assert [(row.usage_date, row.uses) for row in report.by_day] == [
        (date(2026, 12, 1), 1)
    ]


class _ReportRepo:
    async def report_totals(self, *, kind, since):
        return {"prompt_uses": 0}

    async def report_profiles(self, *, kind, since):
        return []

    async def report_profile_styles(self, *, kind, since):
        return []

    async def report_styles(self, *, kind, since):
        return []

    async def report_style_profiles(self, *, kind, since):
        return []

    async def report_by_day(self, *, kind, since):
        return []


@pytest.mark.asyncio
async def test_reports_rejects_non_positive_days() -> None:
    with pytest.raises(HTTPException) as exc:
        await get_image_prompt_reports(None, _ReportRepo(), kind=None, days=0)

    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_reports_rejects_unknown_kind() -> None:
    with pytest.raises(HTTPException) as exc:
        await get_image_prompt_reports(None, _ReportRepo(), kind="cover", days=None)

    assert exc.value.status_code == 422
