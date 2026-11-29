#!/usr/bin/env python3
"""Deploy MMDDYY run folders + non-repeating album names to production.

Run folders were ``YYYY-MM-DD_Album`` and uniqueness only worked when the API
host could list the user's Windows folder, which it never can - so every rerun
of the same channel on the same day reused the same folder. Albums were named
with an empty avoid list, so the same description kept returning the same name.

Scoped platform_api deploy: two files, no schema, no musicapi.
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
    "platform_api/services/batch_service.py",
    "platform_api/services/run_directory_planner.py",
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
    print(f"Deploying run-folder naming from {rev} to {host}")

    archive = Path(tempfile.mkdtemp(prefix="camxora-naming-")) / "api.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel in FILES:
            path = ROOT / rel
            if not path.is_file():
                raise FileNotFoundError(path)
            tar.add(path, arcname=rel.replace("\\", "/"))

    script = f"""
set -e
REPO=/opt/camxora/repo
tar -xzf /tmp/camxora-naming.tar.gz -C $REPO
chown -R camxora:camxora $REPO/platform_api

systemctl restart camxora-api
for i in $(seq 30); do
  if curl -sf -o /dev/null http://127.0.0.1:8100/health; then break; fi
  sleep 1
done
for unit in camxora-worker-draft@1 camxora-worker-draft@2 camxora-worker-draft@3 camxora-worker-draft@4 \\
            camxora-worker-suno@1 camxora-worker-suno@2 \\
            camxora-worker-images@1 camxora-worker-images@2; do
  systemctl restart "$unit" || echo "restart failed: $unit"
done

echo "api: $(systemctl is-active camxora-api)"
echo "workers: $(systemctl is-active camxora-worker-draft@1 camxora-worker-suno@1 camxora-worker-images@1 | tr '\\n' ' ')"
curl -s -o /dev/null -w "health %{{http_code}} %{{time_total}}s\\n" http://127.0.0.1:8100/health

cd $REPO
PYTHONPATH=$REPO $REPO/platform_api/.venv/bin/python -c "
from datetime import date
from platform_api.services.run_directory_planner import build_run_folder_label, plan_relative_run_directories
base = build_run_folder_label(run_date=date.today(), album='Neon Pulse')
print('label:', base)
print('first:', plan_relative_run_directories(ok_profile_folder='bass-nova', alt_profile_folder='beattok', run_label=base).ok_run_dir)
print('rerun:', plan_relative_run_directories(ok_profile_folder='bass-nova', alt_profile_folder='beattok', run_label=base, existing_ok_entries=[base]).ok_run_dir)
"
echo "RUN_NAMING_DEPLOY_DONE {rev}"
"""

    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(archive), "/tmp/camxora-naming.tar.gz", confirm=True)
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
