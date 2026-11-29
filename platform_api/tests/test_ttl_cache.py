"""Tests for the small TTL cache used by the public catalog."""

from __future__ import annotations

import asyncio

import pytest

from platform_api.services import ttl_cache as ttl_module
from platform_api.services.ttl_cache import TTLCache


def test_caches_within_ttl() -> None:
    cache = TTLCache()
    assert cache.get("k") is None
    cache.set("k", {"value": 1}, ttl_seconds=60)
    assert cache.get("k") == {"value": 1}


def test_expires_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = TTLCache()
    monkeypatch.setattr(ttl_module.time, "monotonic", lambda: 1.0)
    cache.set("k", "v", ttl_seconds=10)
    monkeypatch.setattr(ttl_module.time, "monotonic", lambda: 5.0)
    assert cache.get("k") == "v"
    monkeypatch.setattr(ttl_module.time, "monotonic", lambda: 11.0)
    assert cache.get("k") is None


def test_zero_ttl_is_not_cached() -> None:
    cache = TTLCache()
    cache.set("k", "v", ttl_seconds=0)
    assert cache.get("k") is None


async def test_get_or_create_builds_once() -> None:
    cache = TTLCache()
    calls = []

    async def factory() -> str:
        calls.append(1)
        return "value"

    first = await cache.get_or_create("k", 60, factory)
    second = await cache.get_or_create("k", 60, factory)
    assert first == second == "value"
    assert len(calls) == 1


async def test_get_or_create_is_single_flight() -> None:
    cache = TTLCache()
    calls = 0

    async def factory() -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        return "value"

    results = await asyncio.gather(*(cache.get_or_create("k", 60, factory) for _ in range(10)))
    assert results == ["value"] * 10
    assert calls == 1


async def test_failures_are_not_cached() -> None:
    cache = TTLCache()
    attempts = 0

    async def failing() -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await cache.get_or_create("k", 60, failing)
    with pytest.raises(RuntimeError):
        await cache.get_or_create("k", 60, failing)
    assert attempts == 2


def test_clear_drops_entries() -> None:
    cache = TTLCache()
    cache.set("a", 1, ttl_seconds=60)
    cache.set("b", 2, ttl_seconds=60)
    cache.clear()
    assert cache.get("a") is None
    assert cache.get("b") is None
