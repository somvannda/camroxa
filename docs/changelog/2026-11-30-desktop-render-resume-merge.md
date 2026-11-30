# Interrupted renders resume; albums merge only when complete

**Date:** 2026-11-30
**Surface:** `desktop-electron` (pipeline queue, orchestrator, render host)
**Branch:** `feat/desktop-auto-update`

## What the logs showed

The reporter's 2.0.5 install (`2.0.5+3fbd5ca`) was rendering the Beattok batch.
The local queue had:

- 1 done, 1 encoding, 3 failed, 5 queued (10 tracks per channel);
- failures were **not** encoder errors:
  - `The app closed before this render finished. Retry it.`
  - `The batch renderer was closed.`
  - `The batch renderer did not confirm the editor command.`
- the app restarted several times while a 6–20 minute render was in flight.

2.0.5 still has the Progress snapshot freeze (fixed in 2.0.6), so the window
became unresponsive during a render and was closed/restarted. Every close lost
the in-flight track and left the batch incomplete. Retrying created a second row
for the same work while the old failed row stayed, so the batch could never look
complete; the merge also only received **this run's** outputs, producing a
partial album (or no merge at all when only one track was retried).

The 30 s editor ACK timeout was too tight for loading the multi-MB project while
the main process was busy.

## Changes

- `pipeline-queue.ts`
  - `reconcileInterruptedJobs()` now **re-queues** the in-flight row instead of
    failing it, and resets its batch to `idle`. A restart resumes the track.
  - new `requeueInterruptedFailures()` auto-retries rows that failed only because
    the app/renderer was closed (once, marked `Auto-retry:`). A failed row that
    already has a newer queued/done row for the same work is dropped instead of
    rendered twice.
  - `enqueuePipelineJobs()` re-queues a failed/cancelled row **in place** instead
    of inserting a duplicate row.
- `pipeline-batch.ts`
  - every batch touched by a pass asks the merge implementation to finish; the
    decision is no longer made from the current pass's output count.
- `pipeline-orchestrator.ts`
  - `mergeBatch()` reads the durable batch, collapses retries to the newest row
    per `(batch, branch, template, audio)`, and merges **all** done tracks in
    track-number order.
  - if any render is still failed/pending/cancelled, it does not merge and writes
    `Merge skipped: N of M renders failed. Retry them, then merge again.`
- `render-window.ts`
  - editor command ACK timeout 30 s → 90 s.

## Verification

```bash
cd desktop-electron
npm run typecheck
npx eslint <changed files>
npx vitest run                 # 59 files, 470 tests
node tests/e2e/pipeline-batch.mjs
# renders two fixture tracks, merges them, cancels, retries in place,
# force-regenerates and repairs: all passed
```

On a **copy** of the reporter's database, startup recovery changed the target
batch from `{done: 1, failed: 3, encoding: 1, queued: 5}` to
`{done: 1, queued: 9}`, with the batch `idle` so the queue resumes; 4 interrupted
failures (including one from the sibling batch) were re-queued.

## Not changed

- Render throughput is template-bound, not an encoder failure. The Beattok
  template carries 46 audio-impact automations (the fast templates carry 3), so
  its `beforeFrame` costs ~50 ms and a 4-minute track takes 6–20 minutes at
  1080p30. 2.0.6 prevents the repeated retries that multiplied that time; a
  dedicated automation-profiling pass is a separate optimisation.
- 2.0.5 installations still freeze until 2.0.6 is installed.
