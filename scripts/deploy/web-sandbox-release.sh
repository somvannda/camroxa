#!/usr/bin/env bash
# Runs on the sandbox server as root: build one release of the camxora.com app
# beside the running one, switch to it, and switch back if it is not healthy.
#   web-sandbox-release.sh <commit>
set -euo pipefail
COMMIT="${1:?commit required}"
[[ "${COMMIT}" =~ ^[0-9a-f]{40}$ ]] || { echo "bad commit"; exit 1; }
ROOT="${CAMXORA_WEB_ROOT:-/opt/camxora/web}"
UNIT_DIR="${CAMXORA_UNIT_DIR:-/etc/systemd/system}"
API_ENV="${CAMXORA_API_ENV:-/opt/camxora/repo/platform_api/.env}"
ARCHIVE="${CAMXORA_WEB_ARCHIVE:-/tmp/camxora-src.tar.gz}"
VERIFIER="${CAMXORA_WEB_VERIFIER:-/tmp/camxora-verify-manifest.py}"
RUN_USER="${CAMXORA_WEB_USER:-camxora}"
PORT=3103
SERVICE=camxora-web
# Public key of the sandbox Turnstile widget (also in lib/turnstile-sitekey.ts).
SANDBOX_TURNSTILE=0x4AAAAAAERrvCRyn8xcIet3
RELEASE="${ROOT}/releases/$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:8}"
PREVIOUS="$(readlink -f "${ROOT}/current" 2>/dev/null || true)"

healthy() {
  for _ in $(seq 1 30); do
    if curl -sf "http://127.0.0.1:${PORT}/health" | grep -q '"environment":"sandbox"'; then return 0; fi
    sleep 1
  done
  return 1
}

trap 'code=$?; if [[ $code -ne 0 && -d "${RELEASE}" && "$(readlink -f "${ROOT}/current" 2>/dev/null || true)" != "${RELEASE}" ]]; then rm -rf "${RELEASE}"; fi' EXIT

mkdir -p "${RELEASE}"
tar -xzf "${ARCHIVE}" -C "${RELEASE}"
python3 "${VERIFIER}" --repo "${RELEASE}" --manifest "${RELEASE}/.deploy-manifest.json"
grep -q "${COMMIT}" "${RELEASE}/.deploy-manifest.json" || { echo "archive is not ${COMMIT}"; exit 1; }

KEY="$(grep -m1 -E '^(PLATFORM_)?CLOUDFLARE_TURNSTILE_SITE_KEY=' "${API_ENV}" 2>/dev/null | cut -d= -f2- || true)"
cat > "${RELEASE}/camxora.com/.env.production" <<ENVEOF
PLATFORM_API_URL=http://127.0.0.1:8100
NEXT_PUBLIC_CAMXORA_ENV=sandbox
NEXT_PUBLIC_CLOUDFLARE_TURNSTILE_SITE_KEY=${KEY:-${SANDBOX_TURNSTILE}}
ENVEOF
chown -R "${RUN_USER}:${RUN_USER}" "${ROOT}"
echo "Building the website (a few minutes)..."
sudo -u "${RUN_USER}" -H bash -c "cd '${RELEASE}/camxora.com' && npm ci --no-audit --no-fund && npm run build"

cat > "${UNIT_DIR}/${SERVICE}.service" <<UNIT
[Unit]
Description=Camxora web app (camxora.com, sandbox)
After=network.target camxora-api.service

[Service]
User=${RUN_USER}
Group=${RUN_USER}
WorkingDirectory=${ROOT}/current/camxora.com
Environment=NODE_ENV=production
ExecStart=${ROOT}/current/camxora.com/node_modules/.bin/next start -p ${PORT} -H 127.0.0.1
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
ln -sfn "${RELEASE}" "${ROOT}/current"
systemctl daemon-reload
systemctl enable "${SERVICE}" >/dev/null 2>&1
systemctl restart "${SERVICE}"
if ! healthy; then
  echo "The new release is not healthy."
  journalctl -u "${SERVICE}" -n 30 --no-pager || true
  if [[ -n "${PREVIOUS}" && -d "${PREVIOUS}" ]]; then
    ln -sfn "${PREVIOUS}" "${ROOT}/current"
    systemctl restart "${SERVICE}"
    healthy && echo "Switched back to the release before."
  else
    systemctl disable --now "${SERVICE}" || true
    rm -f "${ROOT}/current"
  fi
  exit 1
fi
# Keep the running release and the two before it.
ls -1dt "${ROOT}"/releases/*/ | tail -n +4 | xargs -r rm -rf
echo "WEB_SANDBOX_RELEASED ${COMMIT}"
