"""Simple mode varies the brief per song so Suno stops converging."""

from __future__ import annotations

from platform_api.services.batch_service import BatchService


def test_each_song_gets_a_distinct_angle() -> None:
    base = "EDM / Workout Gym, Eurodance, 142 BPM."
    descriptions = [
        BatchService._varied_simple_description(base, index) for index in range(10)
    ]
    assert all(base in description for description in descriptions)
    assert len(set(descriptions)) == 10


def test_angle_rotates_after_the_pool_is_exhausted() -> None:
    base = "bass"
    first = BatchService._varied_simple_description(base, 0)
    wrapped = BatchService._varied_simple_description(base, 12)
    assert first == wrapped


def test_empty_description_stays_empty() -> None:
    assert BatchService._varied_simple_description("  ", 3) == ""
