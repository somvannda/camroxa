#!/usr/bin/env python3
"""Repair finished-but-stuck batches left at ``processing`` by the Suno callback.

``BatchService.on_suno_task_completed`` used to set a song to ``suno_success``
and then call ``update_song_draft`` to copy Suno's title/lyrics. That repo
method hard-codes ``status = 'draft_ready'``, so finished songs regressed and
their batches stayed at ``processing`` with no queued work left to move them.

This tool rewrites the songs that have a **successful latest Suno task** back
to ``suno_success`` and recomputes each affected batch with the same logic as
``BatchService._derive_batch_status``. It only touches songs in batches that
are still ``processing``.

Dry run by default. ``--apply`` additionally requires ``--confirm-songs`` to
match the dry-run count, so a stale plan cannot rewrite the wrong rows.

Usage:
    python scripts/deploy/repair_stuck_suno_batches_production.py
    python scripts/deploy/repair_stuck_suno_batches_production.py \
        --apply --confirm-songs 350

Exit codes: 0 = nothing to do or applied cleanly, 1 = dry run found work,
2 = error or confirmation mismatch.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "scripts" / "deploy"
sys.path.insert(0, str(DEPLOY / ".venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(DEPLOY))

from deploy import ensure_deploy_key, load_production_secrets, resolve_production_ssh, ssh_connect  # noqa: E402

PRODUCTION_HOST = "82.197.71.248"
DATABASE = "camxora_platform"

CANDIDATES_CTE = """
WITH candidates AS (
    SELECT s.id AS song_id, s.batch_id
    FROM songs s
    JOIN batches b ON b.id = s.batch_id
    WHERE b.status = 'processing'
      AND s.status = 'draft_ready'
      AND (
            SELECT st.status
            FROM suno_tasks st
            WHERE st.song_id = s.id
            ORDER BY st.created_at DESC
            LIMIT 1
          ) = 'success'
)
"""

DRY_RUN_SQL = (
    CANDIDATES_CTE
    + """
SELECT count(*) AS songs_to_repair,
       count(DISTINCT batch_id) AS batches_affected
FROM candidates;
"""
)

PER_BATCH_SQL = (
    CANDIDATES_CTE
    + """
SELECT batch_id, count(*) AS songs
FROM candidates
GROUP BY batch_id
ORDER BY batch_id;
"""
)

APPLY_SQL = """
CREATE TEMP TABLE _repair_songs (
    song_id uuid NOT NULL,
    batch_id uuid NOT NULL
) ON COMMIT DROP;

WITH candidates AS (
    SELECT s.id AS song_id, s.batch_id
    FROM songs s
    JOIN batches b ON b.id = s.batch_id
    WHERE b.status = 'processing'
      AND s.status = 'draft_ready'
      AND (
            SELECT st.status
            FROM suno_tasks st
            WHERE st.song_id = s.id
            ORDER BY st.created_at DESC
            LIMIT 1
          ) = 'success'
),
repaired AS (
    UPDATE songs s
    SET status = 'suno_success', updated_at = now()
    FROM candidates c
    WHERE s.id = c.song_id
      AND s.status = 'draft_ready'
    RETURNING s.id AS song_id, s.batch_id
)
INSERT INTO _repair_songs (song_id, batch_id)
SELECT song_id, batch_id FROM repaired;

WITH affected AS (
    SELECT DISTINCT batch_id FROM _repair_songs
),
counters AS (
    SELECT b.id AS batch_id,
           b.auto_gsuno,
           count(s.id) AS total_songs,
           count(*) FILTER (
               WHERE s.status IN ('draft_ready', 'suno_pending', 'suno_success', 'suno_failed')
           ) AS drafts_completed,
           count(*) FILTER (WHERE s.status = 'draft_failed') AS drafts_failed,
           (
               SELECT count(DISTINCT st.song_id)
               FROM suno_tasks st
               WHERE st.batch_id = b.id AND st.song_id IS NOT NULL
           ) AS suno_submitted,
           count(*) FILTER (WHERE s.status = 'suno_success') AS suno_completed,
           count(*) FILTER (WHERE s.status = 'suno_failed') AS suno_failed
    FROM batches b
    JOIN affected a ON a.batch_id = b.id
    LEFT JOIN songs s ON s.batch_id = b.id
    GROUP BY b.id, b.auto_gsuno
)
UPDATE batches b
SET status = CASE
        WHEN c.total_songs <= 0 THEN 'pending'
        WHEN c.drafts_completed = 0 AND c.drafts_failed = 0 THEN 'pending'
        WHEN NOT c.auto_gsuno THEN
            CASE
                WHEN c.drafts_completed = c.total_songs AND c.drafts_failed = 0 THEN 'completed'
                WHEN c.drafts_completed = 0 AND c.drafts_failed = c.total_songs THEN 'failed'
                WHEN c.drafts_completed + c.drafts_failed >= c.total_songs THEN 'partial'
                ELSE 'processing'
            END
        WHEN c.suno_submitted = 0 THEN
            CASE
                WHEN c.drafts_completed = 0 AND c.drafts_failed = c.total_songs THEN 'failed'
                WHEN c.drafts_completed + c.drafts_failed >= c.total_songs THEN
                    CASE WHEN c.drafts_failed > 0 THEN 'partial' ELSE 'processing' END
                ELSE 'processing'
            END
        WHEN c.suno_completed + c.suno_failed < c.drafts_completed THEN 'processing'
        WHEN c.drafts_failed = 0
             AND c.suno_failed = 0
             AND c.suno_completed = c.drafts_completed THEN 'completed'
        WHEN c.suno_completed > 0 OR c.drafts_failed > 0 THEN 'partial'
        ELSE 'failed'
    END,
    updated_at = now()
FROM counters c
WHERE b.id = c.batch_id;

SELECT count(*) AS songs_repaired,
       count(DISTINCT batch_id) AS batches_touched
FROM _repair_songs;
"""

VERIFY_SQL = """
SELECT count(*) FILTER (WHERE b.status = 'processing') AS processing_batches,
       count(*) FILTER (
           WHERE b.status = 'processing' AND s.status = 'draft_ready'
       ) AS draft_ready_in_processing
FROM batches b
JOIN songs s ON s.batch_id = b.id;
"""


def _run_psql(
    client: object,
    sql: str,
    *,
    transaction: bool = False,
    tuples_only: bool = False,
) -> str:
    statement = sql.strip()
    if transaction:
        statement = "BEGIN;\n" + statement + "\nCOMMIT;\n"
    flags = "-q -t -A -F '|' " if tuples_only else ""
    cmd = (
        f"sudo -u postgres psql -d {DATABASE} "
        f"{flags}-v ON_ERROR_STOP=1 -P pager=off -f -"
    )
    stdin, stdout, stderr = client.exec_command(cmd, timeout=180)  # type: ignore[attr-defined]
    stdin.write(statement)
    stdin.channel.shutdown_write()
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    status = stdout.channel.recv_exit_status()
    if status != 0:
        raise RuntimeError(f"psql failed (exit {status}):\n{err.strip() or out.strip()}")
    if err.strip():
        print(err.strip(), file=sys.stderr)
    return out


def _parse_counts(output: str) -> tuple[int, int]:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("empty psql output")
    parts = lines[-1].split("|")
    if len(parts) != 2:
        raise RuntimeError(f"unexpected psql output:\n{output}")
    return int(parts[0]), int(parts[1])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the repair (default is a dry run)",
    )
    parser.add_argument(
        "--confirm-songs",
        type=int,
        default=None,
        help="required with --apply; must equal the dry-run song count",
    )
    args = parser.parse_args()

    secrets = load_production_secrets()
    host, user, password = resolve_production_ssh(secrets)
    if host != PRODUCTION_HOST:
        raise SystemExit(f"Refusing non-production host: {host}")

    if args.apply and args.confirm_songs is None:
        print(
            "error: --apply requires --confirm-songs <dry-run count>",
            file=sys.stderr,
        )
        return 2

    print(f"=== repair stuck Suno batches on {host} ({DATABASE}) ===")
    client = ssh_connect(host, user, ensure_deploy_key(), password)
    try:
        summary = _run_psql(client, DRY_RUN_SQL, tuples_only=True)
        print(summary.strip())
        songs, batches = _parse_counts(summary)

        if songs == 0:
            print("Nothing to repair.")
            return 0

        print("\nPer-batch candidates:")
        print(_run_psql(client, PER_BATCH_SQL, tuples_only=True).strip())

        if not args.apply:
            print(
                f"\nDry run: {songs} song(s) across {batches} batch(es) would be repaired."
                "\nRe-run with --apply --confirm-songs "
                f"{songs} to write."
            )
            return 1

        if args.confirm_songs != songs:
            print(
                f"error: --confirm-songs {args.confirm_songs} does not match "
                f"the current count {songs}; refusing to write.",
                file=sys.stderr,
            )
            return 2

        print("\nApplying repair...")
        print(
            _run_psql(
                client, APPLY_SQL, transaction=True, tuples_only=True
            ).strip()
        )
        print("\nVerification (processing_batches|draft_ready_in_processing):")
        print(_run_psql(client, VERIFY_SQL, tuples_only=True).strip())
        print("\nRepair complete.")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
