#!/usr/bin/env python3
"""Ship marketplace starter flags and pin Bass Drive / Night Drive / Beattok."""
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
    "platform_api/migrations/versions/214_marketplace_starter_flag.py",
    "platform_api/repositories/marketplace_repo.py",
    "platform_api/models/marketplace_schemas.py",
    "platform_api/routers/marketplace.py",
]
PRODUCTION_HOST = "82.197.71.248"
STARTERS = ("Bass Drive", "Night Drive", "Beattok")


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
    print(f"Deploying marketplace starters from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-starters-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    names = ", ".join(f"'{name}'" for name in STARTERS)
    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-starters.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 40); do
  if curl -sf --max-time 3 -o /dev/null http://127.0.0.1:8100/livez; then break; fi
  sleep 1
done
echo "api: $(systemctl is-active camxora-api)"
echo "alembic: $(sudo -u postgres psql -d camxora_platform -tAc 'select version_num from alembic_version' 2>/dev/null)"

sudo -u postgres psql -d camxora_platform -c "update marketplace_items set is_starter = (name in ({names}))" 2>/dev/null
echo "starters:"
sudo -u postgres psql -d camxora_platform -tAc "select name from marketplace_items where is_starter order by name" 2>/dev/null
echo "MARKETPLACE_STARTERS_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-starters.tar.gz", confirm=True)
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
