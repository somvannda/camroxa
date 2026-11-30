# Merge videos returns to the Progress row menu

**Date:** 2026-11-30
**Surface:** `desktop-electron` (Progress row context menu, pipeline IPC)
**Branch:** `fix/manual-merge`

## Summary

A batch that finished all of its tracks under an older build (or had auto-merge
off) could sit at **Merge: Ready to merge** with no way to produce the album.
The right-click menu gained **Merge videos** (or **Merge videos again** when a
merged file already exists).

## Behaviour

- Enabled only when every track of the row's local queue is `done`, none are
  failed/cancelled, the runner is idle, and the row is not currently rendering.
- Disabled with a tooltip explaining what is missing otherwise.
- Explicit merge does **not** depend on the batch's auto-merge flag — it is the
  user asking for the album.
- Merges every completed track of the batch in track-number order (the same
  complete-batch rule as the automatic path), writes the batch's merged name in
  its run folder, and refreshes the Progress row.
- Runs through `pipeline:merge`; a running render must finish first.
- Success/failure is reported through the notification corner.

## Tests

```bash
cd desktop-electron
npm run typecheck
npx eslint <changed files>
npx vitest run                    # 59 files, 472 tests
node tests/e2e/progress.mjs       # menu includes "Merge videos"
node tests/e2e/pipeline-batch.mjs # real render → merge → explicit re-merge
```
