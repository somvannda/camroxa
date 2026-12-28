#!/usr/bin/env python3
"""Deploy the camxora.com app to https://sandbox.camxora.com.

Packages one commit, builds it beside the running release, switches when it is
healthy, then points the sandbox host at it. The API, its database, the music
site and production are not touched.
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from apply_nginx import ENV_CONFIG, upload_conf  # noqa: E402
from deploy import (  # noqa: E402
    build_source_bundle,
    ensure_deploy_key,
    ensure_paramiko,
    load_sandbox_secrets,
    resolve_sandbox_ssh,
    ssh_connect,
    upload_source,
)
from deploy_guards import acquire_remote_lock, release_remote_lock  # noqa: E402

SITE = "https://sandbox.camxora.com"
RELEASE_SCRIPT = Path(__file__).resolve().parent / "web-sandbox-release.sh"


def run(client, command: str) -> int:
    """Run a remote command and print its output as it arrives."""
    channel = client.get_transport().open_session()
    channel.set_combine_stderr(True)
    channel.exec_command(command)
    with channel.makefile("r") as output:
        for line in output:
            print(line.rstrip(), flush=True)
    return channel.recv_exit_status()


def nginx_command(site: str, uploaded: str) -> str:
    """Swap the site file and restore the old one if nginx refuses the new."""
    return (
        f"set -e; cp -p {site} {site}.before-web; cp {uploaded} {site}; rm -f {uploaded}; "
        f"if nginx -t; then systemctl reload nginx; "
        f"else mv {site}.before-web {site}; echo 'nginx refused the new settings; old ones restored'; exit 1; fi"
    )


def public_check() -> None:
    for path, needle in (("/health", '"camxora.com"'), ("/api/v3/public/streaming/genres", '"items"')):
        request = urllib.request.Request(SITE + path, headers={"User-Agent": "camxora-deploy"})
        with urllib.request.urlopen(request, timeout=30) as reply:
            if needle not in reply.read().decode("utf-8", "replace"):
                raise SystemExit(f"{SITE}{path} answers, but not with the new site.")
        print(f"OK {SITE}{path}")


def main() -> int:
    ensure_paramiko()
    host, user, password = resolve_sandbox_ssh(load_sandbox_secrets())
    print(f"Target sandbox host: {host}")
    bundle = build_source_bundle(roots=("camxora.com",), files=())
    client = ssh_connect(host, user, ensure_deploy_key(), password)
    client.get_transport().set_keepalive(20)
    try:
        lock = acquire_remote_lock(client)
        try:
            upload_source(client, bundle)
            sftp = client.open_sftp()
            with sftp.file("/tmp/web-sandbox-release.sh", "wb") as remote:
                remote.write(RELEASE_SCRIPT.read_bytes().replace(b"\r\n", b"\n"))
            sftp.close()
            if run(client, f"bash /tmp/web-sandbox-release.sh {bundle.commit}") != 0:
                raise SystemExit("The website was not switched. The old sandbox site still runs.")
            upload_conf(client, "sandbox")
            config = ENV_CONFIG["sandbox"]
            if run(client, nginx_command(config["remote_site"], config["remote_tmp"])) != 0:
                raise SystemExit("The website runs, but the web address was not switched.")
        finally:
            release_remote_lock(client, lock)
    finally:
        client.close()
    public_check()
    print(f"\nTHE NEW WEBSITE IS ON {SITE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
