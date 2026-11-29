#!/usr/bin/env python3
"""Warm the public catalog on API start and decorate rows concurrently."""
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
    "platform_api/main.py",
    "platform_api/services/streaming_catalog_service.py",
]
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
    print(f"Deploying catalog warm-up from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-warm-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-warm.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 30); do
  if curl -sf -o /dev/null http://127.0.0.1:8100/health; then break; fi
  sleep 1
done
echo "active: $(systemctl is-active camxora-api)"
sleep 9
echo '--- warm log ---'
journalctl -u camxora-api --since '2 minutes ago' --no-pager 2>/dev/null | grep -i 'catalog cache warmed' | tail -2
echo '--- home timings shortly after restart ---'
for i in 1 2 3; do
  curl -s -o /dev/null -w "home %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/api/v3/public/streaming/home
done
curl -s -o /dev/null -w "health %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/health
echo "CATALOG_WARM_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-warm.tar.gz", confirm=True)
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
