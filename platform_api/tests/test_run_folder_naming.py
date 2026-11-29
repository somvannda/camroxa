"""Run folders are MMDDYY_Album and never reuse a previous folder name."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from platform_api.services.batch_service import BatchService
from platform_api.services.run_directory_planner import (
    build_run_folder_label,
    plan_relative_run_directories,
)


def test_label_is_mmddyy_plus_album() -> None:
    assert (
        build_run_folder_label(run_date=date(2026, 11, 28), album="Midnight Voltage")
        == "112826_Midnight-Voltage"
    )


def test_label_without_album_is_the_date() -> None:
    assert build_run_folder_label(run_date=date(2026, 11, 28)) == "112826"


def test_label_accepts_a_legacy_iso_string() -> None:
    assert build_run_folder_label(run_date="2026-11-28", album="Neon Pulse") == (
        "112826_Neon-Pulse"
    )


def test_same_day_rerun_gets_the_next_suffix() -> None:
    label = build_run_folder_label(run_date=date(2026, 11, 28), album="Neon Pulse")
    planned = plan_relative_run_directories(
        ok_profile_folder="bass-nova",
        alt_profile_folder="beattok-remixes",
        run_label=label,
        existing_ok_entries=[label, f"{label}_02"],
        existing_alt_entries=[label],
    )
    assert planned.ok_run_dir == r"bass-nova\112826_Neon-Pulse_03"
    assert planned.alt_run_dir == r"beattok-remixes\112826_Neon-Pulse_02"


def test_other_dates_do_not_consume_the_suffix() -> None:
    label = build_run_folder_label(run_date=date(2026, 11, 28), album="Neon Pulse")
    planned = plan_relative_run_directories(
        ok_profile_folder="bass-nova",
        alt_profile_folder="beattok-remixes",
        run_label=label,
        existing_ok_entries=["112726_Neon-Pulse", "112726_Neon-Pulse_02"],
    )
    assert planned.ok_run_dir == r"bass-nova\112826_Neon-Pulse"


class _Pool:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    async def fetch(self, query, *args):
        self.queries.append((query, args))
        return self.rows


class _ProfileRepo:
    def __init__(self, profiles):
        self._profiles = profiles

    async def get_by_id(self, profile_id):
        return self._profiles.get(str(profile_id))


async def test_batch_planner_reads_previous_run_folders_from_the_database() -> None:
    ok_id, alt_id = uuid4(), uuid4()
    service = BatchService.__new__(BatchService)
    service._batch_repo = SimpleNamespace(_pool=_Pool(
        [
            {
                "ok_profile_id": ok_id,
                "ok_run_dir": r"bass-nova\112826_Neon-Pulse",
                "alt_profile_id": alt_id,
                "alt_run_dir": r"beattok-remixes\112826_Neon-Pulse",
            }
        ]
    ))
    service._profile_repo = _ProfileRepo(
        {
            str(ok_id): SimpleNamespace(folder_name="bass-nova", name="Bass Nova"),
            str(alt_id): SimpleNamespace(folder_name="beattok-remixes", name="Beattok"),
        }
    )

    ok_dir, alt_dir = await service._resolve_batch_run_directories(
        ok_profile_id=ok_id,
        alt_profile_id=alt_id,
        from_date=date(2026, 11, 28),
        ok_run_dir=None,
        alt_run_dir=None,
        ok_album="Neon Pulse",
        alt_album=None,
        settings={},
    )

    assert ok_dir == r"bass-nova\112826_Neon-Pulse_02"
    assert alt_dir == r"beattok-remixes\112826_Neon-Pulse-II"


async def test_recent_album_names_deduplicate() -> None:
    service = BatchService.__new__(BatchService)
    service._batch_repo = SimpleNamespace(_pool=_Pool(
        [
            {"ok_album": "Neon Afterglow", "alt_album": "Neon Afterglow Alt"},
            {"ok_album": "neon afterglow", "alt_album": None},
        ]
    ))
    names = await service._recent_album_names(str(uuid4()))
    assert names == ["Neon Afterglow", "Neon Afterglow Alt"]


def test_distinct_fallback_never_repeats_a_recent_name() -> None:
    service = BatchService.__new__(BatchService)
    assert service._distinct_fallback_album("Neon Afterglow", []) == "Neon Afterglow"
    assert (
        service._distinct_fallback_album("Neon Afterglow", ["Neon Afterglow"])
        == "Neon Afterglow Vol. 2"
    )
    assert (
        service._distinct_fallback_album(
            "Neon Afterglow", ["Neon Afterglow", "Neon Afterglow Vol. 2"]
        )
        == "Neon Afterglow Vol. 3"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_fallback_name_drops_json_tokens() -> None:
    service = BatchService.__new__(BatchService)
    assert service._fallback_simple_album("Neon Pulse JSON") == "Neon Pulse"
    assert service._fallback_simple_album("Neon Pulse null true") == "Neon Pulse"


async def test_recent_album_names_query_uses_make_interval() -> None:
    service = BatchService.__new__(BatchService)
    pool = _Pool([])
    service._batch_repo = SimpleNamespace(_pool=pool)
    await service._recent_album_names(str(uuid4()))
    query = pool.queries[0][0]
    assert "make_interval(days => $2)" in query
