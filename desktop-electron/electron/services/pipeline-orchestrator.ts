/**
 * Video pipeline orchestration: template → render plan → audio → editor export
 * → ffprobe → optional merge.
 *
 * Everything Electron-specific is injected, so the whole flow runs in vitest
 * with a fake renderer. The render port is the offscreen Vizzy host in the app;
 * here it is only "render this plan and hand back a validated file".
 *
 * See `docs/electron-desktop/vizzy/BATCH-ORCHESTRATION.md`.
 */
import path from "node:path";
import fs from "node:fs";
import type { Store } from "./database";
import {
  runPipelineQueue,
  PipelineCancelledError,
  PipelineRestartError,
  type PipelineRunSummary,
} from "./pipeline-batch";
import {
  cancelQueuedJobs,
  listQueue,
  updateQueueJob,
  type PipelineJobStatus,
  type PipelineQueueItem,
} from "./pipeline-queue";
import { buildPipelineRenderPlan, type PipelineRenderPlan } from "./pipeline-run";
import type { PipelineTemplate } from "./pipeline-templates";
import { uniqueOutputPath } from "./pipeline-sources";
import { LARGE_MERGE_BYTES, estimateVideoBytes, type LargeMergeAlert } from "../shared/merge-size";

export interface PipelineTemplateSource {
  id: string;
  name: string;
  projectJson: string;
  pipeline: PipelineTemplate;
}

export interface PipelineRenderInput {
  job: PipelineQueueItem;
  plan: PipelineRenderPlan;
  templateName: string;
  /** Audio file to load; defaults to `job.audioPath` (reels use a temp excerpt). */
  audioPath?: string;
  /** File stem; the render host turns it into `<slug>-<timestamp>.mp4`. */
  outputName: string;
  /** Export progress mapped to the queue stages. */
  onProgress?: (progress: { percent: number; stage: "rendering" | "encoding" }) => void;
  /** The port calls this with its cancel function while the render runs. */
  registerCancel?: (cancel: (() => void) | null) => void;
  /** Checked before the exporter starts; a cancelled job must not write a file. */
  isCancelled?: () => boolean;
}

export interface PipelineRenderResult {
  output: string;
  bytes?: number;
  /** Frames the exporter produced, when the port knows them. */
  frames?: number;
}

export interface PipelineMediaInfo {
  durationSec: number;
  width: number | null;
  height: number | null;
  videoCodec: string | null;
  audioCodec?: string | null;
}

export interface PreparedReelClip {
  audioPath: string;
  clipStartSec?: number;
  clipDurationSec: number;
  cleanup?: () => void;
}

export interface PipelineOrchestratorDeps {
  store: Store;
  readTemplate: (id: string) => PipelineTemplateSource;
  /** FFprobe duration of the run audio. */
  probeDuration: (filePath: string) => Promise<number>;
  /** FFprobe the rendered file; used to accept or reject the output. */
  probeMedia: (filePath: string) => Promise<PipelineMediaInfo>;
  render: (input: PipelineRenderInput) => Promise<PipelineRenderResult>;
  /** Reel branch: choose the highlight and return a clipped audio file. */
  prepareReelAudio?: (
    job: PipelineQueueItem,
    audioPath: string,
    requestedDurationSec: number,
    sourceDurationSec: number,
  ) => Promise<PreparedReelClip | null>;
  /** FFmpeg concat; `output` is the absolute merged path. */
  merge?: (inputs: string[], output: string, titles: string[]) => Promise<{ output: string }>;
  /** `camxora-media://` URL for a run background/logo. */
  toMediaUrl?: (filePath: string) => string | null;
  onEvent?: (event: PipelineRunEvent) => void;
  /** The album of a batch will be, or is, larger than 10 GB. */
  onLargeMerge?: (alert: LargeMergeAlert) => void;
  now?: () => number;
  /** Queue progress is throttled to at most one write per interval. */
  progressIntervalMs?: number;
}

export interface PipelineRunEvent {
  batchId: string;
  reason: "started" | "progress" | "done" | "failed" | "cancelled" | "merging";
}

/** Which queue stage a raw exporter stage belongs to. */
export function queueStageFor(exportStage: string): "rendering" | "encoding" {
  const stage = exportStage.toLowerCase();
  if (/(encod|mux|join|writ)/.test(stage)) return "encoding";
  return "rendering";
}

/**
 * Render progress as a queue percentage. Rendering owns 0–85, encoding 85–99;
 * 100 is only written once the file is validated.
 */
export function queueProgressFor(done: number, total: number, exportStage: string): number {
  const safeTotal = Math.max(1, Math.round(total));
  const ratio = Math.max(0, Math.min(1, Math.round(done) / safeTotal));
  const stage = queueStageFor(exportStage);
  const percent = stage === "encoding" ? 85 + ratio * 14 : ratio * 85;
  return Math.max(0, Math.min(99, Math.round(percent)));
}

export interface ProgressThrottle {
  /** Returns the percent to write, or null when the write is too soon. */
  shouldWrite(percent: number, force?: boolean): boolean;
  lastPercent(): number;
}

export function createProgressThrottle(
  intervalMs: number,
  now: () => number = Date.now,
): ProgressThrottle {
  let lastAt = Number.NEGATIVE_INFINITY;
  let last = -1;
  return {
    shouldWrite(percent: number, force = false): boolean {
      const value = Math.max(0, Math.min(99, Math.round(percent)));
      const stamp = now();
      if (!force && stamp - lastAt < intervalMs) return false;
      if (value === last && !force) return false;
      lastAt = stamp;
      last = value;
      return true;
    },
    lastPercent() {
      return last;
    },
  };
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Best-effort delete for a render that must not survive a cancel. */
function removeQuietly(filePath: string | undefined): void {
  if (!filePath) return;
  try {
    if (fs.existsSync(filePath)) fs.rmSync(filePath, { force: true });
  } catch {
    // The file may be locked for a moment; the row is still cancelled.
  }
}

/** Track number from `1. Song.mp3`; falls back to enqueue order. */
function trackOrder(job: PipelineQueueItem): number {
  const match = /^(\d+)\.\s*/.exec(path.basename(job.audioPath));
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER;
}

/**
 * One row per unit of work. Older failed retries stay in the table as history;
 * they must not make a successfully retried track look failed or block a merge.
 */
function latestPerWork(jobs: PipelineQueueItem[]): PipelineQueueItem[] {
  const latest = new Map<string, PipelineQueueItem>();
  for (const job of jobs) {
    const key = [job.batchId, job.branch, job.templateId, job.audioPath].join("\u0000");
    const current = latest.get(key);
    if (
      !current ||
      job.createdAt > current.createdAt ||
      (job.createdAt === current.createdAt && job.updatedAt > current.updatedAt)
    ) {
      latest.set(key, job);
    }
  }
  return [...latest.values()];
}

/** Batch status derived from its rows, so a reload never shows a stale state. */
export function deriveBatchStatus(
  jobs: Array<Pick<PipelineQueueItem, "status">>,
  merging: boolean,
): "idle" | "running" | "merging" | "done" | "failed" | "cancelled" {
  if (merging) return "merging";
  if (jobs.length === 0) return "idle";
  if (jobs.some((job) => job.status === "queued" || job.status === "rendering" || job.status === "encoding" || job.status === "merging")) {
    return "running";
  }
  if (jobs.some((job) => job.status === "failed")) return "failed";
  if (jobs.every((job) => job.status === "cancelled")) return "cancelled";
  return "done";
}

export class PipelineRunner {
  private running = false;
  private cancelled = false;
  private cancelRender: (() => void) | null = null;
  private currentJobId: string | null = null;
  private readonly restarts = new Map<string, "queued" | "cancelled">();
  /** Batches rendered in this pass, including ones queued while it runs. */
  private readonly passBatches = new Set<string>();
  private readonly sizedBatches = new Set<string>();
  private readonly now: () => number;

  constructor(private readonly deps: PipelineOrchestratorDeps) {
    this.now = deps.now ?? Date.now;
  }

  isRunning(): boolean {
    return this.running;
  }

  /** Abort only the item that renders now: start it over, or cancel just it. */
  restartCurrent(
    jobIds: Iterable<string>,
    next: "queued" | "cancelled" = "queued",
  ): string | null {
    const current = this.currentJobId;
    if (!current || ![...jobIds].includes(current)) return null;
    this.restarts.set(current, next);
    try {
      this.cancelRender?.();
    } catch {
      // The exporter may have settled already; the result is dropped below.
    }
    return current;
  }

  /**
   * Stop the current render and cancel queued rows. Safe to call when idle.
   * Returns the batch ids that were in flight.
   */
  cancel(): { cancelled: boolean; batchIds: string[] } {
    if (!this.running) {
      const queued = cancelQueuedJobs(this.deps.store);
      return { cancelled: queued > 0, batchIds: [] };
    }
    this.cancelled = true;
    const batchIds = [
      ...new Set(
        listQueue(this.deps.store)
          .filter((job) => job.status === "queued")
          .map((job) => job.batchId),
      ),
    ];
    cancelQueuedJobs(this.deps.store);
    try {
      this.cancelRender?.();
    } catch {
      // Cancelling an already-settled job is not an error.
    }
    for (const batchId of batchIds) this.deps.onEvent?.({ batchId, reason: "cancelled" });
    return { cancelled: true, batchIds };
  }

  /** Retry is deliberately explicit: failed/cancelled rows are re-enqueued by the caller. */
  async run(): Promise<PipelineRunSummary> {
    if (this.running) throw new Error("The video pipeline is already running.");
    this.running = true;
    this.cancelled = false;
    const store = this.deps.store;
    const startedBatches = [
      ...new Set(
        listQueue(store)
          .filter((job) => job.status === "queued")
          .map((job) => job.batchId),
      ),
    ];
    for (const batchId of startedBatches) {
      const batch = store.getBatch(batchId);
      if (!batch) continue;
      store.upsertBatch({ ...batch, status: "running", error: null, updatedAt: this.now() });
      this.deps.onEvent?.({ batchId, reason: "started" });
    }

    try {
      return await runPipelineQueue({
        store,
        shouldStop: () => this.cancelled,
        shouldMerge: (batchId) => {
          const batch = store.getBatch(batchId);
          if (batch?.merge !== true) return false;
          const jobs = listQueue(store).filter((job) => job.batchId === batchId);
          return jobs.length > 0 && new Set(jobs.map((job) => job.branch)).size === 1;
        },
        onUpdate: (job) => this.deps.onEvent?.({ batchId: job.batchId, reason: "progress" }),
        render: async (job) => {
          this.currentJobId = job.id;
          this.passBatches.add(job.batchId);
          try {
            return await this.renderOne(job);
          } catch (error) {
            const next = this.restarts.get(job.id);
            if (next && !this.cancelled) throw new PipelineRestartError(next);
            throw error;
          } finally {
            this.restarts.delete(job.id);
            this.currentJobId = null;
            this.cancelRender = null;
          }
        },
        merge: this.deps.merge
          ? (outputs, batchId) => this.mergeBatch(outputs, batchId)
          : undefined,
      });
    } finally {
      this.running = false;
      this.cancelRender = null;
      this.currentJobId = null;
      this.restarts.clear();
      this.finaliseBatches([...new Set([...startedBatches, ...this.passBatches])]);
      this.passBatches.clear();
      this.sizedBatches.clear();
    }
  }

  private finaliseBatches(batchIds: string[]): void {
    const store = this.deps.store;
    for (const batchId of batchIds) {
      const batch = store.getBatch(batchId);
      if (!batch) continue;
      const jobs = listQueue(store).filter((job) => job.batchId === batchId);
      const status = batch.error && jobs.every((job) => job.status !== "queued")
        ? "failed"
        : deriveBatchStatus(jobs, false);
      store.upsertBatch({ ...batch, status, updatedAt: this.now() });
      this.deps.onEvent?.({
        batchId,
        reason: status === "failed" ? "failed" : status === "cancelled" ? "cancelled" : "done",
      });
    }
  }

  private async renderOne(job: PipelineQueueItem): Promise<{ output: string }> {
    if (this.cancelled) throw new PipelineCancelledError();
    const store = this.deps.store;
    const renderStartedAt = this.now();
    updateQueueJob(store, job.id, {
      status: "rendering",
      stage: "rendering",
      progress: 0,
      startedAt: renderStartedAt,
    });
    this.deps.onEvent?.({ batchId: job.batchId, reason: "progress" });
    const template = this.deps.readTemplate(job.templateId);
    const sourceDurationSec = await this.deps.probeDuration(job.audioPath);
    if (this.cancelled) throw new PipelineCancelledError();
    if (!Number.isFinite(sourceDurationSec) || sourceDurationSec <= 0) {
      throw new Error("The run audio has no usable duration.");
    }

    let renderAudioPath = job.audioPath;
    let audioDurationSec = sourceDurationSec;
    let durationOverrideSec: number | undefined;
    let reelClip: PreparedReelClip | null = null;
    const requestedReelDuration = Math.round(Number(job.reelDurationSec) || 0);
    if (job.branch === "reel") {
      // Every reel follows the configured length: a positive value cuts a
      // highlight excerpt, 0 means the full song. Both override a template's
      // saved fixed duration so Preferences always wins.
      if (requestedReelDuration <= 0 || requestedReelDuration >= sourceDurationSec - 0.05) {
        durationOverrideSec = sourceDurationSec;
      } else {
        durationOverrideSec = Math.min(requestedReelDuration, sourceDurationSec);
        if (this.deps.prepareReelAudio) {
          reelClip = await this.deps.prepareReelAudio(
            job,
            job.audioPath,
            requestedReelDuration,
            sourceDurationSec,
          );
          if (reelClip?.audioPath) {
            renderAudioPath = reelClip.audioPath;
            audioDurationSec = reelClip.clipDurationSec;
            durationOverrideSec = reelClip.clipDurationSec;
          }
        }
      }
    }

    try {
      const inputs: Parameters<typeof buildPipelineRenderPlan>[1]["inputs"] = {
        title: job.title || undefined,
        artist: job.artist || undefined,
        album: job.album || undefined,
      };
      if (job.backgroundPath && this.deps.toMediaUrl) {
        const url = this.deps.toMediaUrl(job.backgroundPath);
        if (url) inputs.backgroundUrl = url;
      }
      if (job.logoPath && this.deps.toMediaUrl) {
        const url = this.deps.toMediaUrl(job.logoPath);
        if (url) inputs.logoUrl = url;
      }

      const plan = buildPipelineRenderPlan(
        { id: template.id, projectJson: template.projectJson, pipeline: template.pipeline },
        { audioDurationSec, durationOverrideSec, inputs, expectedKind: job.branch },
      );

      await this.warnLargeMerge(job, plan, durationOverrideSec);

      const throttle = createProgressThrottle(this.deps.progressIntervalMs ?? 500, this.now);
      const writeProgress = (percent: number, stage: PipelineJobStatus, force = false) => {
        if (!throttle.shouldWrite(percent, force)) return;
        updateQueueJob(store, job.id, { status: stage, stage, progress: percent });
        this.deps.onEvent?.({ batchId: job.batchId, reason: "progress" });
      };

      const result = await this.deps.render({
        job,
        plan,
        templateName: template.name,
        audioPath: renderAudioPath,
        outputName: job.title || path.basename(job.audioPath, path.extname(job.audioPath)),
        onProgress: (progress) => {
          writeProgress(progress.percent, progress.stage);
        },
        registerCancel: (cancel) => {
          this.cancelRender = cancel;
          if (this.cancelled || this.restarts.has(job.id)) cancel?.();
        },
        isCancelled: () => this.cancelled || this.restarts.has(job.id),
      });

      if (this.cancelled || this.restarts.has(job.id)) {
        // A cancel that lands after the exporter settled still leaves no file.
        removeQuietly(result.output);
        throw new PipelineCancelledError();
      }

      const media = await this.deps.probeMedia(result.output);
      if (!media.width || !media.height || !media.durationSec) {
        throw new Error(
          `The render is not a valid video (${media.videoCodec ?? "no video stream"}).`,
        );
      }
      if (job.branch === "reel") {
        const expectedDuration = durationOverrideSec ?? plan.durationSec;
        const lengthTolerance = Math.max(1.25, expectedDuration * 0.05);
        if (Math.abs(media.durationSec - expectedDuration) > lengthTolerance) {
          throw new Error(
            `The reel render is ${media.durationSec.toFixed(1)}s long; expected ${expectedDuration.toFixed(1)}s.`,
          );
        }
        if (media.width !== plan.output.width || media.height !== plan.output.height) {
          throw new Error(
            `The reel render is ${media.width}x${media.height}; expected ${plan.output.width}x${plan.output.height}.`,
          );
        }
      }
      this.cancelRender = null;
      updateQueueJob(store, job.id, {
        status: "done",
        stage: "done",
        progress: 100,
        error: null,
        output: result.output,
        elapsedMs: Math.max(0, this.now() - renderStartedAt),
        durationSec: media.durationSec,
        frames: result.frames ?? null,
      });
      this.deps.onEvent?.({ batchId: job.batchId, reason: "progress" });
      return { output: result.output };
    } finally {
      try {
        reelClip?.cleanup?.();
      } catch {
        // Temporary clip cleanup is best-effort.
      }
    }
  }

  /** Before the first render of an album, tell the user when it will be huge. */
  private async warnLargeMerge(
    job: PipelineQueueItem,
    plan: PipelineRenderPlan,
    clipSec: number | undefined,
  ): Promise<void> {
    if (!this.deps.onLargeMerge || this.sizedBatches.has(job.batchId)) return;
    this.sizedBatches.add(job.batchId);
    if (this.deps.store.getBatch(job.batchId)?.merge !== true) return;
    const jobs = latestPerWork(
      listQueue(this.deps.store).filter((item) => item.batchId === job.batchId),
    );
    if (jobs.length < 2) return;
    let seconds = 0;
    for (const item of jobs) {
      if (job.branch === "reel" && clipSec) {
        seconds += clipSec;
        continue;
      }
      try {
        const length = await this.deps.probeDuration(item.audioPath);
        seconds += Number.isFinite(length) && length > 0 ? length : plan.durationSec;
      } catch {
        // The missing file fails its own render; use this track's length here.
        seconds += plan.durationSec;
      }
    }
    const bytes = estimateVideoBytes(plan.settings.bitrate, plan.settings.audioBitrate, seconds);
    if (bytes > LARGE_MERGE_BYTES) {
      this.deps.onLargeMerge({
        batchId: job.batchId,
        album: job.album,
        branch: job.branch,
        bytes,
        final: false,
      });
    }
  }

  /**
   * Merge on demand from the Progress context menu.
   *
   * The automatic path only merges batches enqueued with `merge: true`. The
   * explicit action is the user asking for the album, so it does not depend on
   * that flag (a batch completed under an older build may never have merged).
   * A single batch merges one branch (long 16:9 or reel 9:16), never a mix.
   */
  async mergeCompleted(batchId: string): Promise<{ output: string; message: string | null }> {
    const store = this.deps.store;
    const batch = store.getBatch(batchId);
    if (!batch) return { output: "", message: "This run has no local render queue." };
    if (!this.deps.merge) return { output: "", message: "Merging is unavailable in this build." };
    if (this.running) {
      return { output: "", message: "Wait for the running render to finish before merging." };
    }
    const result = await this.mergeBatch([], batchId, { explicit: true });
    if (result.output) return { output: result.output, message: null };
    return {
      output: "",
      message: store.getBatch(batchId)?.error ?? "Nothing is ready to merge yet.",
    };
  }

  private async mergeBatch(
    _outputs: string[],
    batchId: string,
    options: { explicit?: boolean } = {},
  ): Promise<{ output: string }> {
    const store = this.deps.store;
    const batch = store.getBatch(batchId);
    if (!batch || (!batch.merge && options.explicit !== true) || !this.deps.merge) {
      return { output: "" };
    }

    // Merge the durable batch, not just this pass's outputs. A retry run used
    // to hand the merge only the retried tracks, producing a partial album.
    const jobs = latestPerWork(
      listQueue(store).filter((job) => job.batchId === batchId),
    );
    if (new Set(jobs.map((job) => job.branch)).size > 1) {
      if (options.explicit === true) {
        store.upsertBatch({
          ...batch,
          status: "failed",
          error: "Cannot merge 16:9 and 9:16 videos together.",
          updatedAt: this.now(),
        });
        this.deps.onEvent?.({ batchId, reason: "failed" });
      }
      return { output: "" };
    }
    const done = jobs.filter((job) => job.status === "done" && job.output);
    const failed = jobs.filter((job) => job.status === "failed");
    const cancelled = jobs.filter((job) => job.status === "cancelled");
    const pending = jobs.filter(
      (job) =>
        job.status === "queued" ||
        job.status === "rendering" ||
        job.status === "encoding" ||
        job.status === "merging",
    );

    if (pending.length > 0 || cancelled.length > 0) return { output: "" };

    if (failed.length > 0) {
      store.upsertBatch({
        ...batch,
        status: "failed",
        error: [
          `Merge skipped: ${failed.length} of ${jobs.length} renders failed. Retry them, then merge again.`,
          failed.find((job) => job.error)?.error ?? "",
        ]
          .filter(Boolean)
          .join(" Reason: "),
        updatedAt: this.now(),
      });
      this.deps.onEvent?.({ batchId, reason: "failed" });
      return { output: "" };
    }

    if (jobs.length < 2 || done.length !== jobs.length) {
      if (jobs.length >= 2) {
        store.upsertBatch({
          ...batch,
          status: "failed",
          error: `Merge skipped: only ${done.length} of ${jobs.length} renders are available.`,
          updatedAt: this.now(),
        });
        this.deps.onEvent?.({ batchId, reason: "failed" });
      }
      return { output: "" };
    }

    const ordered = [...done].sort(
      (left, right) =>
        trackOrder(left) - trackOrder(right) ||
        left.createdAt - right.createdAt ||
        left.title.localeCompare(right.title),
    );
    const inputs = [
      ...new Set(
        ordered
          .map((job) => job.output)
          .filter((output): output is string => Boolean(output)),
      ),
    ];

    store.upsertBatch({ ...batch, status: "merging", error: null, updatedAt: this.now() });
    this.deps.onEvent?.({ batchId, reason: "merging" });

    const output =
      batch.mergedOutput ??
      uniqueOutputPath(batch.outputDir, batch.mergeName?.trim() || `${batchId}-merged`);
    try {
      const titles = inputs.map(
        (input) => ordered.find((job) => job.output === input)?.title?.trim() || path.parse(input).name,
      );
      const merged = await this.deps.merge(inputs, output, titles);
      const media = await this.deps.probeMedia(merged.output);
      if (!media.width || !media.height || !media.durationSec) {
        throw new Error("The merged file is not a valid video.");
      }
      store.upsertBatch({
        ...batch,
        status: "done",
        error: null,
        mergedOutput: merged.output,
        updatedAt: this.now(),
      });
      this.deps.onEvent?.({ batchId, reason: "done" });
      let bytes = 0;
      try {
        bytes = fs.statSync(merged.output).size;
      } catch {
        // The size is only needed for the alert.
      }
      if (bytes > LARGE_MERGE_BYTES) {
        this.deps.onLargeMerge?.({
          batchId,
          album: ordered[0]?.album ?? "",
          branch: ordered[0]?.branch ?? "long",
          bytes,
          final: true,
        });
      }
      return { output: merged.output };
    } catch (error) {
      store.upsertBatch({
        ...batch,
        status: "failed",
        error: `Merge failed: ${messageOf(error)}`,
        updatedAt: this.now(),
      });
      this.deps.onEvent?.({ batchId, reason: "failed" });
      return { output: "" };
    }
  }
}
