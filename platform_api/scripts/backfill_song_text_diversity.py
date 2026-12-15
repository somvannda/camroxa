"""Backfill existing song titles/lyrics into the shared diversity registry.

Usage (from repo root, with PLATFORM_DATABASE_URL set or platform_api/.env):
    python -m platform_api.scripts.backfill_song_text_diversity
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


async def _main() -> int:
    _load_env()
    import asyncpg

    from platform_api.services.song_diversity_service import (
        backfill_registry_from_songs,
    )

    dsn = os.environ.get("PLATFORM_DATABASE_URL", "").strip()
    if not dsn:
        print("PLATFORM_DATABASE_URL is not set.", file=sys.stderr)
        return 2
    dsn = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        stats = await backfill_registry_from_songs(pool=pool)
    finally:
        await pool.close()
    print(json.dumps(stats, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
