import crypto from "node:crypto";
import type { Store } from "./database";

/**
 * Durable pipeline queue.
 *
 * The queue is intentionally small: it serialises run items into the existing
 * `pipeline_jobs` table, deduplicates identical work, and exposes the next
 * queued item. Orchestration (render/merge/reel) lives above it.
 */

export type PipelineBranch = "long" | "reel";

export type PipelineJobStatus =
  | "queued"
  | "rendering"
  | "encoding"
  | "merging"
  | "done"
  | "failed"
  | "cancelled";

export interface PipelineQueueItem {
  id: string;
  batchId: string;
  branch: PipelineBranch;
  templateId: string;
  audioPath: string;
  backgroundPath: string;
  logoPath: string;
  outputDir: string;
  title: string;
  artist: string;
  album: string;
  /** The batch merges its branch outputs (16:9 long or 9:16 reel) when true. */
  merge: boolean;
  status: PipelineJobStatus;
  stage: string;
  progress: number;
  error: string | null;
  /** Absolute path of the validated render, written when the row is done. */
  output: string | null;
  /** When the render started (not the queue time). */
  startedAt: number | null;
  /** Wall time the render took, written on done/failed. */
  elapsedMs: number | null;
  /** Probed length of the rendered video. */
  durationSec: number | null;
  /** Frames the exporter produced. */
  frames: number | null;
  /** Reel highlight length in seconds; 0 means the full song. */
  reelDurationSec?: number;
  createdAt: number;
  updatedAt: number;
}

export interface PipelineQueueInput {
  batchId: string;
  branch: PipelineBranch;
  templateId: string;
  audioPath: string;
  backgroundPath?: string;
  logoPath?: string;
  outputDir: string;
  title?: string;
  artist?: string;
  album?: string;
  merge?: boolean;
  /** Reel branch: requested highlight duration; 0/omitted = full song. */
  reelDurationSec?: number;
}

function normalizeReelDuration(value: unknown): number {
  const numeric = Math.round(Number(value));
  if (!Number.isFinite(numeric) || numeric <= 0) return 0;
  return Math.min(600, numeric);
}

function keyOf(item: Pick<PipelineQueueInput, "batchId" | "branch" | "templateId" | "audioPath">) {
  return [item.batchId, item.branch, item.templateId, item.audioPath].join("\u0000");
}

function parsePayload(payload: string): PipelineQueueInput | null {
  try {
    const value = JSON.parse(payload) as Partial<PipelineQueueInput>;
    if (
      typeof value.batchId !== "string" ||
      (value.branch !== "long" && value.branch !== "reel") ||
      typeof value.templateId !== "string" ||
      typeof value.audioPath !== "string" ||
      typeof value.outputDir !== "string"
    ) {
      return null;
    }
    return {
      batchId: value.batchId,
      branch: value.branch,
      templateId: value.templateId,
      audioPath: value.audioPath,
      backgroundPath: typeof value.backgroundPath === "string" ? value.backgroundPath : "",
      logoPath: typeof value.logoPath === "string" ? value.logoPath : "",
      outputDir: value.outputDir,
      title: typeof value.title === "string" ? value.title : "",
      artist: typeof value.artist === "string" ? value.artist : "",
      album: typeof value.album === "string" ? value.album : "",
      merge: value.merge === true,
      reelDurationSec: normalizeReelDuration(value.reelDurationSec),
    };
  } catch {
    return null;
  }
}

export function listQueue(store: Store): PipelineQueueItem[] {
  const items: PipelineQueueItem[] = [];
  for (const job of store.listJobs()) {
    const input = parsePayload(job.payload);
    if (!input) continue;
    items.push({
      id: job.id,
      ...input,
      backgroundPath: input.backgroundPath ?? "",
      logoPath: input.logoPath ?? "",
      title: input.title ?? "",
      artist: input.artist ?? "",
      album: input.album ?? "",
      merge: input.merge === true,
      status: job.status as PipelineJobStatus,
      stage: job.stage,
      progress: job.progress,
      error: job.error,
      output: job.outputPath ?? null,
      startedAt: job.startedAt ?? null,
      elapsedMs: job.elapsedMs ?? null,
      durationSec: job.durationSec ?? null,
      frames: job.frames ?? null,
      reelDurationSec: input.reelDurationSec ?? 0,
      createdAt: job.createdAt,
      updatedAt: job.updatedAt,
    });
  }
  return items;
}

/**
 * enqueue adds the items that are not already queued, running or done for the
 * same `(batch, branch, template, audio)` key.
 *
 * A failed/cancelled row is **re-queued in place** instead of inserting a second
 * row for the same work. Duplicates made the batch look permanently failed
 * (the old row stayed `failed` after a successful retry) and blocked the merge.
 */
export function enqueuePipelineJobs(store: Store, inputs: PipelineQueueInput[]): PipelineQueueItem[] {
  const existing = listQueue(store);
  const blocked = new Set(
    existing
      .filter((item) => item.status === "queued" || item.status === "rendering" || item.status === "encoding" || item.status === "merging" || item.status === "done")
      .map((item) => keyOf(item)),
  );
  const retryable = new Map<string, PipelineQueueItem>();
  for (const item of existing) {
    if (item.status !== "failed" && item.status !== "cancelled") continue;
    const key = keyOf(item);
    if (!retryable.has(key)) retryable.set(key, item);
  }
  const created: PipelineQueueItem[] = [];
  const now = Date.now();
  for (const input of inputs) {
    const key = keyOf(input);
    if (blocked.has(key)) continue;
    blocked.add(key);
    const normalized: PipelineQueueInput = {
      ...input,
      backgroundPath: input.backgroundPath ?? "",
      logoPath: input.logoPath ?? "",
      title: input.title ?? "",
      artist: input.artist ?? "",
      album: input.album ?? "",
      merge: input.merge === true,
      reelDurationSec: normalizeReelDuration(input.reelDurationSec),
    };
    const previous = retryable.get(key) ?? null;
    if (previous) retryable.delete(key);
    const id = previous?.id ?? crypto.randomUUID();
    const createdAt = previous?.createdAt ?? now;
    if (previous) store.deleteJob(previous.id);
    store.createJob({
      id,
      batchId: input.batchId,
      status: "queued",
      stage: "queued",
      progress: 0,
      payload: JSON.stringify(normalized),
      error: null,
      outputPath: null,
      startedAt: null,
      elapsedMs: null,
      durationSec: null,
      frames: null,
      createdAt,
      updatedAt: now,
    });
    created.push({
      id,
      ...normalized,
      backgroundPath: normalized.backgroundPath ?? "",
      logoPath: normalized.logoPath ?? "",
      title: normalized.title ?? "",
      artist: normalized.artist ?? "",
      album: normalized.album ?? "",
      merge: normalized.merge === true,
      status: "queued",
      stage: "queued",
      progress: 0,
      error: null,
      output: null,
      startedAt: null,
      elapsedMs: null,
      durationSec: null,
      frames: null,
      reelDurationSec: normalized.reelDurationSec ?? 0,
      createdAt,
      updatedAt: now,
    });
  }
  return created;
}

export function nextQueuedJob(store: Store): PipelineQueueItem | null {
  return listQueue(store).find((item) => item.status === "queued") ?? null;
}

export function updateQueueJob(
  store: Store,
  id: string,
  patch: {
    status?: PipelineJobStatus;
    stage?: string;
    progress?: number;
    error?: string | null;
    output?: string | null;
    startedAt?: number | null;
    elapsedMs?: number | null;
    durationSec?: number | null;
    frames?: number | null;
  },
): void {
  store.updateJob(id, {
    ...(patch.status ? { status: patch.status } : {}),
    ...(patch.stage ? { stage: patch.stage } : {}),
    ...(typeof patch.progress === "number" ? { progress: patch.progress } : {}),
    ...(patch.error !== undefined ? { error: patch.error } : {}),
    ...(patch.output !== undefined ? { outputPath: patch.output } : {}),
    ...(patch.startedAt !== undefined ? { startedAt: patch.startedAt } : {}),
    ...(patch.elapsedMs !== undefined ? { elapsedMs: patch.elapsedMs } : {}),
    ...(patch.durationSec !== undefined ? { durationSec: patch.durationSec } : {}),
    ...(patch.frames !== undefined ? { frames: patch.frames } : {}),
  });
}

/** Change what a row renders (folder, files, template) and keep its id. */
export function rewriteQueueJob(
  store: Store,
  id: string,
  patch: Partial<
    Pick<PipelineQueueInput, "audioPath" | "backgroundPath" | "logoPath" | "outputDir" | "templateId">
  > & { output?: string | null },
): void {
  const record = store.listJobs().find((job) => job.id === id);
  const payload = record ? parsePayload(record.payload) : null;
  if (!record || !payload) return;
  const { output, ...fields } = patch;
  store.deleteJob(id);
  store.createJob({
    ...record,
    payload: JSON.stringify({ ...payload, ...fields }),
    outputPath: output === undefined ? record.outputPath : output,
    updatedAt: Date.now(),
  });
}

const CLEARED_KEY = "pipeline.clearedBatches";
const CLEARED_LIMIT = 500;

/** Runs the user cleared. Auto-video must not mistake them for new work. */
export function readClearedBatches(store: Store): string[] {
  try {
    const value: unknown = JSON.parse(store.getMeta(CLEARED_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((id) => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function forgetClearedBatches(store: Store, batchIds: string[]): void {
  const drop = new Set(batchIds);
  const kept = readClearedBatches(store).filter((id) => !drop.has(id));
  store.setMeta(CLEARED_KEY, JSON.stringify(kept));
}

/**
 * Remove finished runs from the list; files stay on disk.
 *
 * A run is cleared only as a whole. Removing just its finished tracks made a
 * later merge contain only the tracks that were left.
 */
export function clearFinishedJobs(store: Store): number {
  const open = new Set<string>();
  const queue = listQueue(store);
  for (const item of queue) {
    if (item.status !== "done" && item.status !== "cancelled") open.add(item.batchId);
  }
  const cleared = new Set<string>();
  let removed = 0;
  for (const item of queue) {
    if (open.has(item.batchId)) continue;
    store.deleteJob(item.id);
    cleared.add(item.batchId);
    removed += 1;
  }
  if (cleared.size > 0) {
    const ids = [...readClearedBatches(store).filter((id) => !cleared.has(id)), ...cleared];
    store.setMeta(CLEARED_KEY, JSON.stringify(ids.slice(-CLEARED_LIMIT)));
  }
  return removed;
}

/** Rows the user can retry: failed or cancelled work in one batch (or all). */
export function retryableJobs(store: Store, batchId?: string): PipelineQueueItem[] {
  return listQueue(store).filter(
    (item) =>
      (item.status === "failed" || item.status === "cancelled") &&
      (batchId === undefined || item.batchId === batchId),
  );
}

/**
 * Cancel every row that has not started. The caller cancels the in-flight
 * render separately; the runner turns that rejection into `cancelled`.
 */
export function cancelQueuedJobs(store: Store, batchId?: string): number {
  let cancelled = 0;
  for (const item of listQueue(store)) {
    if (item.status !== "queued") continue;
    if (batchId !== undefined && item.batchId !== batchId) continue;
    updateQueueJob(store, item.id, {
      status: "cancelled",
      stage: "cancelled",
      error: "Cancelled before it started.",
    });
    cancelled += 1;
  }
  return cancelled;
}

export function jobsForBatch(store: Store, batchId: string): PipelineQueueItem[] {
  return listQueue(store).filter((item) => item.batchId === batchId);
}

/**
 * A row caught in `rendering`/`encoding`/`merging` when the app starts cannot
 * still be running: the process that owned the export is gone.
 *
 * A track takes 5-20 minutes, so a closed window or a crash used to throw away
 * the work and leave an incomplete album. Requeue the row instead; the auto
 * queue resumes it on this launch (or when the user clicks Continue).
 */
export function reconcileInterruptedJobs(store: Store): number {
  const stale = listQueue(store).filter(
    (item) =>
      item.status === "rendering" || item.status === "encoding" || item.status === "merging",
  );
  for (const job of stale) {
    updateQueueJob(store, job.id, {
      status: "queued",
      stage: "queued",
      progress: 0,
      error: "Resumed after the app closed.",
      startedAt: null,
    });
  }
  resetBatchesForResume(store, stale.map((job) => job.batchId));
  return stale.length;
}

/**
 * A merge cannot survive the app closing either. Without this the batch said
 * "merging" forever, and every retry, regenerate or delete was refused.
 * Returns the runs whose merge has to start again.
 */
export function reconcileInterruptedMerges(store: Store): string[] {
  const interrupted: string[] = [];
  for (const batch of store.listBatches()) {
    if (batch.status !== "merging") continue;
    store.upsertBatch({
      ...batch,
      status: "failed",
      error: "The app closed while this run was merging. Choose Merge videos to try again.",
      updatedAt: Date.now(),
    });
    interrupted.push(batch.batchId);
  }
  return interrupted;
}

/** Failures that mean "the process went away", not "the render is broken". */
const INTERRUPTED_FAILURE_MARKERS = [
  "The app closed before this render finished",
  "The batch renderer was closed",
  "The batch renderer did not confirm the editor command",
];

/**
 * One-time automatic retry for rows that failed only because the app/renderer
 * was closed mid-export. A real render error keeps its message and stays failed.
 * The `Auto-retry:` prefix prevents an endless loop across launches.
 */
export function requeueInterruptedFailures(store: Store): number {
  let count = 0;
  const batches = new Set<string>();
  const queue = listQueue(store);
  // A retry/auto-video pass may already have queued the same work under a new
  // row. Never render it twice; drop the superseded failure instead.
  const activeKeys = new Set(
    queue
      .filter(
        (job) =>
          job.status === "queued" ||
          job.status === "rendering" ||
          job.status === "encoding" ||
          job.status === "merging" ||
          job.status === "done",
      )
      .map((job) => keyOf(job)),
  );
  for (const job of queue) {
    if (job.status !== "failed" || job.output) continue;
    const error = job.error ?? "";
    if (error.startsWith("Auto-retry:")) continue;
    if (!INTERRUPTED_FAILURE_MARKERS.some((marker) => error.includes(marker))) continue;
    const key = keyOf(job);
    if (activeKeys.has(key)) {
      store.deleteJob(job.id);
      continue;
    }
    updateQueueJob(store, job.id, {
      status: "queued",
      stage: "queued",
      progress: 0,
      startedAt: null,
      error: `Auto-retry: ${error}`,
    });
    activeKeys.add(key);
    batches.add(job.batchId);
    count += 1;
  }
  resetBatchesForResume(store, [...batches]);
  return count;
}

function resetBatchesForResume(store: Store, batchIds: string[]): void {
  for (const batchId of new Set(batchIds)) {
    const batch = store.getBatch(batchId);
    if (!batch) continue;
    store.upsertBatch({
      ...batch,
      status: "idle",
      error: null,
      updatedAt: Date.now(),
    });
  }
}
