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
- `electron/ipc/pipeline.ts`: `snapshotOf()` reads the queue once, resolves
  template names once via `listVideoTemplates()` (reads only `pipeline.json`),
  and counts batches in one pass. `notify()` uses the new cheap
  `Store.latestJobBatchId()` instead of `listQueue()`.
- `electron/services/database.ts`: added `latestJobBatchId()`.
- Progress table header re-exposes **Clear finished** (`pipeline.clear`) when the
  runner is idle and finished rows exist, so done history can be reclaimed.

## Tests

```bash
cd desktop-electron
npm run typecheck        # clean
npx eslint <changed files>  # clean
npx vitest run           # 57 files, 453 tests passed
```

`tests/unit/pipeline-snapshot.test.ts` covers the finished-row cap, batch
count aggregation, batch/job mapping and the default cap.

## Follow-ups

- Coalesce `pipeline:changed` refreshes in `useVideoPipeline` (the snapshot is
  cheap now, but events can still stack behind a slow read).
- Memoise the per-row local summary (`localVideoForRow` filters the whole queue
  per row, ~3× per render pass) and reuse a module-level `Intl.DateTimeFormat`.
- Throttle the WebCodecs exporter's per-frame `onProgress` to ~5–10 Hz instead of
  one IPC message per frame.
- Consider pausing the remote `/progress` poll while the local pipeline is
  running; backend rows cannot change from a local render.
