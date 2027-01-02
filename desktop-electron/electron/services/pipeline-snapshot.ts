/**
 * Pure builders for the shell-facing pipeline snapshot (`pipeline:list`).
 *
 * The snapshot is rebuilt on every render-progress event and on the page's
 * poll, so it must never do per-job file I/O. The previous version resolved a
 * template name per job by re-reading (and re-parsing) the template's
 * multi-megabyte `template.json`; with a few hundred finished jobs that blocked
 * Electron's main process for seconds and froze the whole window while a video
 * rendered. Template names now come from one lookup map and the finished-row
 * history is capped here instead of being shipped in full.
 */
import type { PipelineBatchRecord } from "./database";
import type { PipelineQueueItem } from "./pipeline-queue";
import type {
  PipelineAutoStatus,
  PipelineBatchInfo,
  PipelineJobInfo,
  PipelineSnapshot,
} from "../shared/types";

/**
 * Finished renders kept in the UI snapshot. The durable queue keeps every row;
 * this only stops years of `done` history from being serialised on every poll.
 * Active, failed and cancelled rows are always included.
 */
export const SNAPSHOT_DONE_LIMIT = 200;

/**
 * Keep every non-done row plus the newest `doneLimit` finished renders.
 *
 * A batch is kept whole or dropped whole. Half a batch on screen looked
 * complete and made actions such as "Merge" and "Force regenerate" work on
 * only the visible tracks.
 */
export function capFinishedJobs(
  jobs: PipelineQueueItem[],
  doneLimit = SNAPSHOT_DONE_LIMIT,
): PipelineQueueItem[] {
  const limit = Math.max(0, Math.trunc(doneLimit));
  let done = 0;
  const batches = new Set<string>();
  for (const job of jobs) {
    if (job.status !== "done") {
      batches.add(job.batchId);
    } else if (done < limit) {
      done += 1;
      batches.add(job.batchId);
    }
  }
  return jobs.filter((job) => batches.has(job.batchId));
}

export interface BatchCounts {
  total: number;
  done: number;
  failed: number;
  cancelled: number;
  running: boolean;
}

const EMPTY_COUNTS: BatchCounts = {
  total: 0,
  done: 0,
  failed: 0,
  cancelled: 0,
  running: false,
};

function isRunningStatus(status: string): boolean {
  return (
    status === "queued" ||
    status === "rendering" ||
    status === "encoding" ||
    status === "merging"
  );
}

/** One pass over the queue; replaces one full `listQueue` per batch. */
export function batchCounts(jobs: PipelineQueueItem[]): Map<string, BatchCounts> {
  const counts = new Map<string, BatchCounts>();
  for (const job of jobs) {
    const current = counts.get(job.batchId) ?? { ...EMPTY_COUNTS };
    current.total += 1;
    if (job.status === "done") current.done += 1;
    if (job.status === "failed") current.failed += 1;
    if (job.status === "cancelled") current.cancelled += 1;
    if (isRunningStatus(job.status)) current.running = true;
    counts.set(job.batchId, current);
  }
  return counts;
}

export function batchInfoFrom(
  record: PipelineBatchRecord,
  counts: BatchCounts | undefined,
): PipelineBatchInfo {
  const value = counts ?? EMPTY_COUNTS;
  return {
    batchId: record.batchId,
    outputDir: record.outputDir,
    merge: record.merge,
    mergedOutput: record.mergedOutput,
    status: record.status as PipelineBatchInfo["status"],
    error: record.error,
    total: value.total,
    done: value.done,
    failed: value.failed,
    cancelled: value.cancelled,
    running: value.running,
    createdAt: record.createdAt,
    updatedAt: record.updatedAt,
  };
}

/**
 * Build the shell snapshot from inputs the IPC layer already read.
 *
 * Kept pure (and file-free) so the hot path can be unit-tested: a regression
 * that starts reading a template per job again must fail a test, not freeze the
 * app during a render.
 */
export function buildSnapshot(input: {
  queue: PipelineQueueItem[];
  batches: PipelineBatchRecord[];
  /** id → display name, resolved once by the caller. */
  templateNames: ReadonlyMap<string, string>;
  running: boolean;
  error: string | null;
  auto?: PipelineAutoStatus;
}): PipelineSnapshot {
  const counts = batchCounts(input.queue);
  return {
    running: input.running,
    jobs: capFinishedJobs(input.queue).map((job) =>
      jobInfoFrom(job, input.templateNames.get(job.templateId) ?? job.templateId),
    ),
    batches: input.batches.map((record) => batchInfoFrom(record, counts.get(record.batchId))),
    error: input.error,
    auto: input.auto,
  };
}

/** Map one queue row to the shell shape; the caller supplies the cached name. */
export function jobInfoFrom(job: PipelineQueueItem, templateName: string): PipelineJobInfo {
  return {
    id: job.id,
    batchId: job.batchId,
    branch: job.branch,
    templateId: job.templateId,
    templateName,
    audioPath: job.audioPath,
    audioName: job.audioPath.split(/[\\/]/).pop() ?? job.audioPath,
    title: job.title,
    artist: job.artist,
    album: job.album,
    outputDir: job.outputDir,
    backgroundPath: job.backgroundPath,
    status: job.status,
    stage: job.stage,
    progress: job.progress,
    error: job.error,
    output: job.output,
    startedAt: job.startedAt,
    elapsedMs: job.elapsedMs,
    durationSec: job.durationSec,
    frames: job.frames,
    reelDurationSec: job.reelDurationSec ?? 0,
    merge: job.merge,
    createdAt: job.createdAt,
    updatedAt: job.updatedAt,
  };
}
