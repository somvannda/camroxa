#!/usr/bin/env bash
# Daily housekeeping for the production host: audit-log retention, journal cap
# and DB-dump retention. Safe to run repeatedly.
set -euo pipefail

AUDIT_DAYS="${AUDIT_RETENTION_DAYS:-90}"
DUMP_DAYS="${DUMP_RETENTION_DAYS:-7}"
DB="${PLATFORM_DB_NAME:-camxora_platform}"
BACKUP_DIRS="${BACKUP_DIRS:-/opt/camxora/backups/platform /opt/camxora/backups/musicapi}"

log() { echo "[maintenance] $*"; }

# 1. audit_logs: delete in batches so one statement never locks for long.
while :; do
  deleted=$(sudo -u postgres psql -d "$DB" -tAc "
    with gone as (
      delete from audit_logs
      where ctid in (
        select ctid from audit_logs
        where created_at < now() - interval '${AUDIT_DAYS} days'
        limit 50000
      )
      returning 1
    ) select count(*) from gone;")
  log "audit rows deleted: ${deleted:-0}"
  [ "${deleted:-0}" = "0" ] && break
done
sudo -u postgres psql -d "$DB" -tAc "vacuum (analyze) audit_logs" >/dev/null
log "audit_logs pruned to ${AUDIT_DAYS} days"

# 2. journal: keep the recent window bounded.
journalctl --vacuum-size=500M >/dev/null 2>&1 || true
log "journal vacuumed to 500M"

# 3. database dumps older than the retention window.
for dir in $BACKUP_DIRS; do
  [ -d "$dir" ] || continue
  find "$dir" -type f -mtime "+${DUMP_DAYS}" -delete 2>/dev/null || true
done
log "database dumps older than ${DUMP_DAYS} days removed"
