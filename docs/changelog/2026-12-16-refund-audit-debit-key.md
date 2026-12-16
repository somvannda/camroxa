# Refund audits: count debit-id-keyed worker refunds

**Date:** 2026-12-16
**Branch:** `fix/refund-audit-debit-key`
**Surfaces:** scripts/ops, platform_api (refund audit service)
**Status:** implemented (validated read-only against production)

## Summary

The daily `ops-alert.sh` guard paged **39 failed songs charged without a refund
(7d)** on production `vmi3465860` at 09:53 +07. All 39 had already been
refunded. The worker's failed-submit refund path writes `v3_refund_music` with
`ref_id = <debit transaction id>`, while the audit only matched refunds keyed
by the task/song reference. The 39 tasks were web-music submissions for
`sommakara84@gmail.com` that failed to start during an upstream
`camxora_music_api` 429 "Insufficient credits" window (08:50–08:53 +07 on
2026-12-15); later submissions in the same batch succeeded.

## Root cause

Two refund keying conventions coexist:

- The task-level/ops paths key the refund on the charge's **reference**
  (`suno_tasks.id` for web music, `song_id` for desktop).
- `_refund_v3_music_by_reference` (the worker submit-failure path) keys the
  refund on the **debit row id** so retried worker attempts are idempotent.

`audit_failed_music_refunds.py` grouped refunds by `credit_transactions.ref_id`
only, so the 39 debit-id-keyed refunds were invisible and the charges looked
unrefunded. The companion `refund_failed_music_charges.py` had the same gap and
would have offered to refund those rows a second time.

The same review found two more gaps in the orphan/unkeyed audit scripts:
`refund_orphan_music_charges.py` checked `direction = 'credit'` instead of
`'refund'` and ignored desktop task keys (`suno_tasks.song_id`), so its dry run
reported **78 already-covered desktop charges (780 credits)** that
`audit_orphan_music_charges.py` correctly reported as zero.

## Changes

- `scripts/ops/audit_failed_music_refunds.py`: count refunds keyed directly to
  each debit row (`ref_id = debit.id::text` / `orphan:<debit id>`) as settled
  for that charge; subtract them from the owed count.
- `scripts/ops/refund_failed_music_charges.py`: treat debit-id-keyed and
  `orphan:<debit id>` refunds as already refunded so `--apply` cannot double
  credit.
- `scripts/ops/audit_orphan_music_charges.py` and
  `scripts/ops/refund_orphan_music_charges.py`: recognise the same refund keys;
  fix the refund direction check and match desktop `song_id` charges in the
  refund tool, aligning it with the audit.
- `scripts/ops/audit_unkeyed_music_charges.py` and
  `platform_api/services/refund_audit_service.py`: recognise debit-id-keyed
  refunds there too.
- `platform_api/tests/test_ops_refund_audit_sql.py`: regression guards for the
  refund-key matching in every audit/refund tool.
- `scripts/deploy/sync_platform_api_production.py` + `verify_release_manifest.py`:
  the API-only production sync now also ships and verifies `scripts/ops` (the
  ops-alert guards live there) and supports path-prefix scopes, so ops fixes
  reach production with the normal verified-source API deploy instead of
  needing a full frontend rebuild deploy.

## Validation

- Patched scripts run read-only against production (7-day window):
  - `audit_failed_music_refunds.py` → **0** unrefunded (was 39 = 390 credits)
  - `refund_failed_music_charges.py` dry-run → **0**
  - `audit_orphan_music_charges.py` / `refund_orphan_music_charges.py` → **0**
  - `audit_unkeyed_music_charges.py` / `refund_unkeyed_music_charges.py` → **0**
- `pytest platform_api/tests/test_ops_refund_audit_sql.py platform_api/tests/test_refund_audit_service.py`
  → **10 passed**.

## Files touched

- `scripts/ops/audit_failed_music_refunds.py`
- `scripts/ops/refund_failed_music_charges.py`
- `scripts/ops/audit_orphan_music_charges.py`
- `scripts/ops/refund_orphan_music_charges.py`
- `scripts/ops/audit_unkeyed_music_charges.py`
- `platform_api/services/refund_audit_service.py`
- `platform_api/tests/test_ops_refund_audit_sql.py`
- `scripts/deploy/sync_platform_api_production.py`
- `scripts/deploy/verify_release_manifest.py`
- `platform_api/tests/test_release_source.py`
- `docs/changelog/2026-12-16-refund-audit-debit-key.md`

## Follow-up

- No credits need refunding for the 39-song alert; the refunds are already in
  `credit_transactions`.
- The upstream `camxora_music_api` "Insufficient credits" window remains an
  operational capacity concern; generation resumed without intervention.
