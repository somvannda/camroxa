#!/usr/bin/env python3
"""Fix the empty album avoid list and add the cheap liveness probe."""
from __future__ import annotations

import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deploy" / ".venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(ROOT / "scripts" / "deploy"))

from deploy import (  # noqa: E402
    ensure_deploy_key,
    load_production_secrets,
    resolve_production_ssh,
    ssh_connect,
)

FILES = [
    "platform_api/services/batch_service.py",
    "platform_api/routers/health.py",
]
PRODUCTION_HOST = "82.197.71.248"

CHECK = r'''
import asyncio
import asyncpg
from platform_api.config import get_settings
from platform_api.services.batch_service import BatchService

class Repo:
    pass

async def main():
    s = get_settings()
    dsn = s.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        row = await pool.fetchrow("select user_id from batches order by created_at desc limit 1")
        service = BatchService.__new__(BatchService)
        repo = Repo(); repo._pool = pool
        service._batch_repo = repo
        names = await service._recent_album_names(str(row["user_id"]))
        print("recent_albums:", len(names), names[:5])
    finally:
        await pool.close()

asyncio.run(main())
'''


def git_rev() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except Exception:
        return "unknown"


def main() -> int:
    secrets = load_production_secrets()
    host, user, password = resolve_production_ssh(secrets)
    if host != PRODUCTION_HOST:
        raise SystemExit(f"Refusing non-production host: {host}")

    rev = git_rev()
    print(f"Deploying album-avoid fix from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-albums-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-albums.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 30); do
  if curl -sf -o /dev/null http://127.0.0.1:8100/health; then break; fi
  sleep 1
done
for unit in camxora-worker-draft@1 camxora-worker-draft@2 camxora-worker-draft@3 camxora-worker-draft@4 \\
            camxora-worker-suno@1 camxora-worker-suno@2; do
  systemctl restart "$unit" || echo "restart failed: $unit"
done
sleep 3
echo "api: $(systemctl is-active camxora-api)"
curl -s -o /dev/null -w "livez %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/livez
curl -s -o /dev/null -w "health %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/health

cat > /tmp/album_check.py <<'PY'
{CHECK}
PY
cd $REPO
PYTHONPATH=$REPO $REPO/platform_api/.venv/bin/python /tmp/album_check.py 2>&1 | tail -3
rm -f /tmp/album_check.py
echo "ALBUM_AVOID_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-albums.tar.gz", confirm=True)
        finally:
            sftp.close()
        _, stdout, stderr = client.exec_command(script, get_pty=True, timeout=300)
        print(stdout.read().decode("utf-8", errors="replace"))
        err = stderr.read().decode("utf-8", errors="replace")
        if err.strip():
            print("STDERR:", err.strip()[-2000:])
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
