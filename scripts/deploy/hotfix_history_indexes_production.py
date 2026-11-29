#!/usr/bin/env python3
"""Ship migration 213 (history lateral indexes) and measure the endpoint."""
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

FILES = ["platform_api/migrations/versions/213_history_lateral_indexes.py"]
PRODUCTION_HOST = "82.197.71.248"

PROBE = r'''
import asyncio
from datetime import datetime, timedelta, timezone

import asyncpg
import jwt

from platform_api.config import get_settings


async def main() -> None:
    settings = get_settings()
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        row = await pool.fetchrow(
            "select id, email, role, token_version from users where id = "
            "(select user_id from batches group by user_id order by count(*) desc limit 1)"
        )
        now = datetime.now(timezone.utc)
        print(jwt.encode(
            {
                "user_id": str(row["id"]),
                "email": row["email"],
                "role": row["role"],
                "token_version": int(row["token_version"] or 0),
                "exp": now + timedelta(minutes=3),
                "iat": now,
                "type": "access",
            },
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        ))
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
    print(f"Deploying history indexes from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-histidx-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-histidx.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 40); do
  if curl -sf --max-time 3 -o /dev/null http://127.0.0.1:8100/livez; then break; fi
  sleep 1
done
echo "api: $(systemctl is-active camxora-api)"
echo "alembic: $(sudo -u postgres psql -d camxora_platform -tAc 'select version_num from alembic_version' 2>/dev/null)"
echo "indexes:"
sudo -u postgres psql -d camxora_platform -tAc "select indexname from pg_indexes where indexname like '%_song_latest' order by 1" 2>/dev/null

sleep 2
cat > /tmp/history_probe.py <<'PY'
{PROBE}
PY
cd $REPO
TOKEN=$(PYTHONPATH=$REPO $REPO/platform_api/.venv/bin/python /tmp/history_probe.py 2>/dev/null | tail -1)
rm -f /tmp/history_probe.py
if [ -z "$TOKEN" ]; then echo "token generation failed"; else
  echo '--- /api/v1/music/history?limit=25 x6 ---'
  for i in 1 2 3 4 5 6; do
    curl -s -o /dev/null -w "history %{{http_code}} %{{time_total}}s\\n" \
      -H "Authorization: Bearer $TOKEN" \
      "http://127.0.0.1:8100/api/v1/music/history?limit=25"
  done
fi
echo "HISTORY_INDEX_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-histidx.tar.gz", confirm=True)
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
