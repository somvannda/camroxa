"""History no longer waits for the Suno reconcile."""

from __future__ import annotations

import asyncio

from platform_api.routers.music_history import schedule_history_reconcile


async def test_reconcile_is_single_flight_per_user() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[tuple[str, int]] = []

    class Service:
        async def reconcile_pending_suno_tasks(self, *, user_id: str, limit: int) -> None:
            calls.append((user_id, limit))
            started.set()
            await release.wait()

    assert schedule_history_reconcile(Service(), "user-1", 25) is True
    await started.wait()
    # A second poll while the first is still running must not spawn another.
    assert schedule_history_reconcile(Service(), "user-1", 25) is False
    release.set()
    await asyncio.sleep(0.05)
    assert calls == [("user-1", 25)]


async def test_reconcile_failure_is_swallowed() -> None:
    class Service:
        async def reconcile_pending_suno_tasks(self, *, user_id: str, limit: int) -> None:
            raise RuntimeError("provider down")

    assert schedule_history_reconcile(Service(), "user-2", 10) is True
    await asyncio.sleep(0.05)
    # The next poll is allowed to try again.
    assert schedule_history_reconcile(Service(), "user-2", 10) is True
