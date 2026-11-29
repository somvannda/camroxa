#!/usr/bin/env python3
"""Ship migration 212 (progress lookup indexes) and restart the API."""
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

FILES = ["platform_api/migrations/versions/212_progress_lookup_indexes.py"]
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
    print(f"Deploying migration 212 from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-idx-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-idx.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 60); do
  if curl -sf -o /dev/null http://127.0.0.1:8100/livez; then break; fi
  sleep 1
done
sleep 2
echo "api: $(systemctl is-active camxora-api)"
echo "alembic: $(sudo -u postgres psql -d camxora_platform -tAc 'select version_num from alembic_version' 2>/dev/null | tr -d ' ')"
echo "indexes:"
sudo -u postgres psql -d camxora_platform -tAc "select indexname from pg_indexes where indexname like '%user_batch%' or indexname = 'idx_batches_user_created' order by 1" 2>/dev/null

echo '--- EXPLAIN (songs by user+batch) ---'
sudo -u postgres psql -d camxora_platform -tAc "
explain (analyze, timing off, summary on)
select batch_id from songs where user_id = '2baeaae8-0121-4d98-872d-eff832237f46'
  and batch_id in (select id from batches where user_id = '2baeaae8-0121-4d98-872d-eff832237f46' order by created_at desc limit 100);" 2>/dev/null | grep -E 'Scan|Execution Time'
echo "PROGRESS_INDEX_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-idx.tar.gz", confirm=True)
        finally:
            sftp.close()
        _, stdout, stderr = client.exec_command(script, get_pty=True, timeout=600)
        print(stdout.read().decode("utf-8", errors="replace"))
        err = stderr.read().decode("utf-8", errors="replace")
        if err.strip():
            print("STDERR:", err.strip()[-2000:])
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
