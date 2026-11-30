# Progress page no longer freezes the app while a video renders

**Date:** 2026-11-30
**Surface:** `desktop-electron` (main process snapshot + Progress page)
**Branch:** `perf/progress-snapshot`

## Summary

Opening Progress and starting a local render made the whole desktop app crawl:
rows could barely be selected, the page would not scroll, and the Progress
error banner sometimes said to "check your connection".

The page was not waiting on the backend. Every `pipeline:list` rebuilt the whole
render queue on Electron's main thread and resolved each job's template name by
re-reading the template's **multi-megabyte** `template.json`. With the reporter's
database (512 queue rows, 54 batches, 12 templates at ~1.2 MB each) one snapshot
took **~4–7 seconds**, and it ran on every render-progress event plus the 1.5 s
running poll, so the main process never became responsive.

## Root cause

- `snapshotOf()` (`electron/ipc/pipeline.ts`) called `templateNameOf()` per job,
  which called `readVideoTemplate()` and parsed both `pipeline.json` and
  `template.json`.
- `batchInfo()` called `jobsForBatch()` per batch, and `jobsForBatch()` calls
  `listQueue()` — a full table read plus `JSON.parse` of every payload — once per
  batch.
- `notify()` also called `listQueue()` just to read one batch id.
- Neither the queue nor the snapshot had any retention: 503 of the reporter's 512
  jobs were finished renders, and the only "Clear finished" control lived in an
  orphaned table no page rendered.

Measured on the reporter's data (bundled real modules, read-only copy of the DB):

| Snapshot builder | Median |
|---|---|
| Before | **6.9 s** |
| After | **7.8 ms** |

## Changes

- New `electron/services/pipeline-snapshot.ts` (pure, unit-tested):
  - `batchCounts()` aggregates every batch in one pass over the queue.
  - `batchInfoFrom()` builds `PipelineBatchInfo` from precomputed counts.
  - `jobInfoFrom()` maps a queue row without any file I/O.
  - `capFinishedJobs()` keeps every active/failed/cancelled row plus the newest
    `SNAPSHOT_DONE_LIMIT` (200) finished renders, so years of done history are
    not serialised on every poll. The durable queue keeps every row.
  - `buildSnapshot()` takes the queue, batches and one name map, so the hot path
    is pure and a regression that reintroduces per-job file reads fails a test.
- `electron/ipc/pipeline.ts`: `snapshotOf()` reads the queue once, resolves
  template names once via `listVideoTemplates()` (reads only `pipeline.json`),
  and counts batches in one pass. `notify()` uses the new cheap
  `Store.latestJobBatchId()` instead of `listQueue()`.
- `electron/services/database.ts`: added `latestJobBatchId()`.
- Progress table header re-exposes **Clear finished** (`pipeline.clear`) when the
  runner is idle and finished rows exist, so done history can be reclaimed.
- `src/features/progress/use-video-pipeline.ts`: reads are single-flight and
  coalesced (a burst of `pipeline:changed` events causes at most one follow-up
  read), and a content fingerprint skips `setSnapshot` when the rows did not
  actually change.
- `src/features/progress/progress-local-video.ts`: per-row local summaries are
  cached for the lifetime of a snapshot (the table, filters, stats and detail
  card ask for the same row several times per render).
- `src/features/progress/progress-format.ts`: the Updated column reuses one
  module-level `Intl.DateTimeFormat` instead of constructing one per row.
- `electron/vizzy-host/export-session.ts`: exporter progress reaches the shell at
  most every 100 ms (plus stage changes and the final frame) instead of one IPC
  message per encoded frame.
- `src/features/progress/use-progress-feed.ts`: while a local render is running
  the remote `/progress` poll uses the 12 s idle cadence even with Active only
  selected; backend rows cannot change from a local render.
- `src/features/progress/progress-table.tsx`: rows are now `ProgressRowView`,
  memoised on the resolved cell values plus the raw row (the context menu reads
  fields the table does not show). Selection and external-open callbacks are
  stable, so a tick that only moves one batch leaves the other rows' DOM alone.

## Tests

```bash
cd desktop-electron
npm run typecheck        # clean
npx eslint <changed files>  # clean
npx vitest run           # 58 files, 459 tests passed

node tests/e2e/progress.mjs        # progressPage: ok
node tests/e2e/progress-retry.mjs  # progressRetry: ok
```

`tests/unit/pipeline-snapshot.test.ts` covers the finished-row cap, batch
count aggregation, batch/job mapping, the pure `buildSnapshot` path (including
a template that is no longer installed) and the default cap.
`tests/unit/pipeline-fingerprint.test.ts` covers the snapshot content key used
to skip no-op renders.

## Follow-ups

- The hidden render window still competes for the shared GPU process. CPU
  priority is already lowered; GPU priority is not exposed by Electron.
- Virtualise the table body only if a future row limit well above 200 is
  exposed; at the API cap of 100 rows the memoised rows are cheap enough.
