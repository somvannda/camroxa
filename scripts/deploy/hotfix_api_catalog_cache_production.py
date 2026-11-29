#!/usr/bin/env python3
"""Deploy the public-catalog cache and 4 API workers to production.

The catalog endpoints rebuilt cover URLs and storage config per row, which pegged
both uvicorn workers during ordinary web-player traffic (API p90 was ~21 s while
the box sat at load 1). This ships the cache/reuse changes and raises the worker
count from 2 to 4. Additive and path-scoped: no musicapi, no schema, no env edits.
"""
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
    "platform_api/services/ttl_cache.py",
    "platform_api/services/streaming_catalog_service.py",
    "platform_api/services/storage_service.py",
]
WORKERS = 4
PRODUCTION_HOST = "82.197.71.248"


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
    print(f"Deploying catalog cache from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-catalog-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-catalog-cache.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

BEFORE=$(systemctl show -p ExecStart --value camxora-api | grep -o -- '--workers [0-9]*' | awk '{{print $2}}')
echo "workers before: ${{BEFORE:-unknown}}"
if [ "${{BEFORE:-0}}" -lt {WORKERS} ]; then
  sed -i 's/--workers [0-9]\\+/--workers {WORKERS}/' /etc/systemd/system/camxora-api.service
  systemctl daemon-reload
fi

systemctl restart camxora-api
for i in $(seq 30); do
  if curl -sf -o /dev/null http://127.0.0.1:8100/health; then break; fi
  sleep 1
done
echo "active: $(systemctl is-active camxora-api)"
echo "workers after: $(systemctl show -p ExecStart --value camxora-api | grep -o -- '--workers [0-9]*')"
echo "worker processes: $(pgrep -fc spawn_main)"
echo "pg max_connections: $(sudo -u postgres psql -tAc 'show max_connections')"
echo "pg connections: $(sudo -u postgres psql -tAc 'select count(*) from pg_stat_activity')"

echo '--- public home (1st builds, rest cached) ---'
for i in 1 2 3 4; do
  curl -s -o /dev/null -w "home %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/api/v3/public/streaming/home
done
echo '--- health ---'
curl -s -o /dev/null -w "health %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/health
echo "CATALOG_CACHE_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-catalog-cache.tar.gz", confirm=True)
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
