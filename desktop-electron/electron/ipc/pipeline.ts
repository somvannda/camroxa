/**
 * IPC surface for the video pipeline (P7 batch orchestration).
 *
 * The shell renders the durable queue, so every handler here is thin: read the
 * queue, enqueue work, start/cancel/retry, reveal an output. Rendering itself
 * happens in the offscreen Vizzy host; merging uses the existing FFmpeg concat
 * plan. Nothing here uploads.
 */
import fs from "node:fs";
import path from "node:path";
import { app, BrowserWindow, ipcMain, Notification, shell } from "electron";
import { z } from "zod";
import { checkFfmpeg, probe } from "../services/ffmpeg";
import { FFMPEG_MISSING_MESSAGE } from "../services/ffmpeg-tools";
import { logger } from "../services/logger";
import { allowPickedFile, createMediaUrl } from "../services/media";
import { getAppPaths } from "../services/paths";
import { AutoVideoCoordinator } from "../services/auto-video-coordinator";
import {
  PipelineCancelledError,
} from "../services/pipeline-batch";
import { assertMergeSpace, mergeVideos, planConcat } from "../services/pipeline-merge";
import {
  measureTrack,
  mixTracks,
  planMix,
  removeTrackList,
  bestOpeningFirst,
  writeTrackList,
  type TrackMeasurement,
} from "../services/pipeline-mix";
import { getDevicePreferences } from "../services/device-settings";
import {
  PipelineRunner,
  queueProgressFor,
  queueStageFor,
} from "../services/pipeline-orchestrator";
import {
  clearFinishedJobs,
  enqueuePipelineJobs,
  forgetClearedBatches,
  jobsForBatch,
  listQueue,
  updateQueueJob,
  reconcileInterruptedJobs,
  reconcileInterruptedMerges,
  requeueInterruptedFailures,
  retryableJobs,
  rewriteQueueJob,
} from "../services/pipeline-queue";
import { uniqueOutputPath } from "../services/pipeline-sources";
import { prepareReelClip } from "../services/reel-highlight";
import { enqueuePipelineRequest } from "../services/pipeline-enqueue";
import { buildSnapshot } from "../services/pipeline-snapshot";
import type { Store } from "../services/database";
import { getStore } from "../services/store";
import { listVideoTemplates, readVideoTemplate } from "../services/video-templates";
import {
  fail,
  ok,
  type PipelineAutoStatus,
  type PipelineEnqueueResult,
  type PipelineSnapshot,
} from "../shared/types";
import { largeMergeMessage } from "../shared/merge-size";
import { toError } from "./errors";
import type { VizzyHost } from "../vizzy-host/host";

const branchSchema = z.enum(["long", "reel"]);

const enqueueSchema = z
  .object({
    batchId: z.string().min(1).max(120).optional(),
    outputDir: z.string().min(1).max(4096),
    merge: z.boolean().optional(),
    mergeName: z.string().max(200).optional(),
    autostart: z.boolean().optional(),
    jobs: z
      .array(
        z
          .object({
            branch: branchSchema,
            templateId: z.string().min(1).max(200),
            audioPath: z.string().max(4096).optional(),
            audioDir: z.string().max(4096).optional(),
            audioBranch: z.enum(["ok", "alt"]).optional(),
            title: z.string().max(300).optional(),
            artist: z.string().max(300).optional(),
            album: z.string().max(300).optional(),
            backgroundPath: z.string().max(4096).optional(),
            logoPath: z.string().max(4096).optional(),
            reelDurationSec: z.number().int().min(0).max(600).optional(),
          })
          .strict(),
      )
      .min(1)
      .max(200),
  })
  .strict();

const retrySchema = z.object({ batchId: z.string().min(1).max(120).optional() }).strict();
const cancelSchema = z
  .object({ jobIds: z.array(z.string().min(1).max(100)).max(2_000).optional() })
  .strict();
const forceSchema = z
  .object({
    mode: z.enum(["force", "repair", "single"]),
    batchId: z.string().min(1).max(120).optional(),
    jobIds: z.array(z.string().min(1).max(100)).max(2_000).optional(),
    /** The Progress row, used when the local queue no longer has its renders. */
    row: z
      .object({
        batchId: z.string().min(1).max(120),
        profileId: z.string().min(1).max(120),
        role: z.string().min(1).max(20),
      })
      .strict()
      .optional(),
  })
  .strict();
const deleteExternalSchema = z
  .object({ externalBatchId: z.string().min(1).max(120) })
  .strict();
const revealSchema = z.object({ path: z.string().min(1).max(4096) }).strict();
const mergeSchema = z.object({ batchId: z.string().min(1).max(500) }).strict();

/** Say no to the user and leave a trace for support. */
function refuse(code: string, message: string) {
  logger.info("pipeline refused", { code, message });
  return fail(code, message);
}

function isActive(status: string): boolean {
  return ["queued", "rendering", "encoding", "merging"].includes(status);
}

/** What other main-process features may do with the render queue. */
export interface PipelineControls {
  /** A run that renders or merges now must not move. */
  isRowBusy(externalBatchId: string, directory: string): boolean;
  /** Continue failed, cancelled and waiting renders of these rows. */
  resume(jobIds: string[]): number;
}

let controls: PipelineControls | null = null;

export function getPipelineControls(): PipelineControls | null {
  return controls;
}

function removeQuietly(filePath: string): void {
  try {
    fs.rmSync(filePath, { force: true });
  } catch {
    // A locked file is left for the next retry; the render writes a unique name.
  }
}

function removeSiblings(filePath: string): void {
  const directory = path.dirname(filePath);
  const base = path.basename(filePath, path.extname(filePath)).replace(/ \(\d+\)$/, "");
  let entries: string[] = [];
  try {
    entries = fs.readdirSync(directory);
  } catch {
    return;
  }
  for (const name of entries) {
    if (!/\.mp4$/i.test(name)) continue;
    const stem = path.basename(name, path.extname(name)).replace(/ \(\d+\)$/, "");
    if (stem === base) removeQuietly(path.join(directory, name));
  }
}

function removeTrackVariants(job: { outputDir: string; title: string; output: string | null }): void {
  const title = String(job.title || "").trim().replace(/^\d+\.\s*/, "").toLowerCase();
  const targets = new Set<string>();
  if (job.output) targets.add(path.basename(job.output, path.extname(job.output)).replace(/ \(\d+\)$/, ""));
  let entries: string[] = [];
  try {
    entries = fs.readdirSync(job.outputDir);
  } catch {
    return;
  }
  for (const name of entries) {
    if (!/\.mp4$/i.test(name)) continue;
    const stem = path.basename(name, path.extname(name));
    const normalized = stem
      .replace(/^\d+\.\s*/, "")
      .replace(/ - reel$/i, "")
      .replace(/ \(\d+\)$/, "")
      .trim()
      .toLowerCase();
    const base = stem.replace(/ \(\d+\)$/, "");
    if ((title && normalized === title) || targets.has(base)) {
      removeQuietly(path.join(job.outputDir, name));
    }
  }
}

function removeAllMp4(directory: string, keep: ReadonlySet<string> = new Set()): void {
  let entries: string[] = [];
  try {
    entries = fs.readdirSync(directory);
  } catch {
    return;
  }
  for (const name of entries) {
    const filePath = path.join(directory, name);
    if (/\.mp4$/i.test(name) && !keep.has(path.resolve(filePath))) removeQuietly(filePath);
  }
}

function snapshotOf(
  store: Store,
  root: string,
  running: boolean,
  error: string | null,
  auto?: PipelineAutoStatus,
): PipelineSnapshot {
  // One queue read and one cheap template-name lookup; `buildSnapshot` then
  // stays O(jobs) and never reads a template's multi-megabyte `template.json`
  // per row. This runs on every progress event and poll.
  return buildSnapshot({
    queue: listQueue(store),
    batches: store.listBatches(),
    templateNames: new Map(
      listVideoTemplates(root).map((template) => [template.id, template.name]),
    ),
    running,
    error,
    auto,
  });
}

export interface PipelineIpcOptions {
  host: VizzyHost;
  getWindow: () => BrowserWindow | null;
}

export function registerPipelineIpc(options: PipelineIpcOptions): void {
  const store = getStore();
  const paths = getAppPaths();
  const getShellWindow = options.getWindow;
  const shellOnly = (senderId: number): boolean => {
    const window = getShellWindow();
    const contents = window?.webContents;
    return Boolean(contents && !contents.isDestroyed() && contents.id === senderId);
  };

  let lastError: string | null = null;
  let notifyTimer: NodeJS.Timeout | null = null;

  // A restart cannot still be rendering: requeue the in-flight rows and any
  // render that previously failed only because the app/renderer was closed.
  const interruptedMerges = reconcileInterruptedMerges(store);
  if (interruptedMerges.length > 0) {
    logger.warn("pipeline found interrupted merges", { batches: interruptedMerges.length });
  }
  const reconciled = reconcileInterruptedJobs(store);
  if (reconciled > 0) logger.warn("pipeline resumed interrupted renders", { rows: reconciled });
  const autoRetried = requeueInterruptedFailures(store);
  if (autoRetried > 0) logger.warn("pipeline auto-retried interrupted renders", { rows: autoRetried });

  const notify = (): void => {
    if (notifyTimer) return;
    notifyTimer = setTimeout(() => {
      notifyTimer = null;
      const window = getShellWindow();
      if (!window || window.webContents.isDestroyed()) return;
      const batchId = store.latestJobBatchId() ?? "";
      window.webContents.send("pipeline:changed", { batchId, reason: "progress" });
    }, 150);
  };

  const runner = new PipelineRunner({
    store,
    readTemplate: (id) => {
      const detail = readVideoTemplate(paths.templates, id);
      return {
        id: detail.id,
        name: detail.name,
        projectJson: detail.projectJson,
        pipeline: detail.pipeline,
      };
    },
    probeDuration: async (filePath) => {
      const result = await probe(filePath);
      return result.durationSec;
    },
    probeMedia: async (filePath) => {
      const result = await probe(filePath);
      return {
        durationSec: result.durationSec,
        width: result.width,
        height: result.height,
        videoCodec: result.videoCodec,
        audioCodec: result.audioCodec,
      };
    },
    prepareReelAudio: async (job, audioPath, requestedDurationSec, sourceDurationSec) => {
      const clip = await prepareReelClip({
        audioPath,
        audioDurationSec: sourceDurationSec,
        requestedDurationSec,
      });
      if (clip) {
        logger.info("reel highlight selected", {
          title: job.title,
          branch: job.branch,
          startSec: clip.clipStartSec,
          durationSec: clip.clipDurationSec,
          reason: clip.reason,
          score: Number(clip.score.toFixed(3)),
        });
      }
      return clip
        ? {
            audioPath: clip.audioPath,
            clipStartSec: clip.clipStartSec,
            clipDurationSec: clip.clipDurationSec,
            cleanup: clip.cleanup,
          }
        : null;
    },
    render: async (input) => {
      const trackMatch = path.basename(input.job.audioPath).match(/^(\d+)\.\s*/);
      const trackPrefix = trackMatch ? `${trackMatch[1]}. ` : "";
      const title = input.outputName.replace(/^\d+\.\s*/, "");
      const fileStem = `${trackPrefix}${title}${input.job.branch === "reel" ? " - Reel" : ""}`;
      const renderStartedAt = Date.now();
      const outcome = await options.host.renderTemplateOffscreen({
        projectJson: input.plan.projectJson,
        name: input.templateName,
        audioPath: input.audioPath ?? input.job.audioPath,
        outputName: input.outputName,
        outputDir: input.job.outputDir,
        fileStem,
        settings: {
          width: input.plan.settings.width,
          height: input.plan.settings.height,
          fps: input.plan.settings.fps,
          format: input.plan.settings.format,
          codec: input.plan.settings.codec,
          engine: input.plan.settings.engine,
          bitrate: input.plan.settings.bitrate,
          crf: input.plan.settings.crf,
          preset: input.plan.settings.preset,
          profile: input.plan.settings.profile,
          audioBitrate: input.plan.settings.audioBitrate,
          start: input.plan.settings.start,
          end: input.plan.settings.end,
        },
        onProgress: (progress) => {
          input.onProgress?.({
            percent: queueProgressFor(progress.done, progress.total, progress.stage),
            stage: queueStageFor(progress.stage),
          });
        },
        onStarted: (jobId) => {
          input.registerCancel?.(() => {
            options.host.cancelExport(jobId);
          });
        },
        shouldAbort: input.isCancelled,
      });
      input.registerCancel?.(null);
      if (outcome.status === "cancelled") throw new PipelineCancelledError();
      if (outcome.status === "failed") throw new Error(outcome.message);
      logger.info("pipeline render profile", {
        title: input.outputName,
        branch: input.job.branch,
        engine: input.plan.settings.engine,
        codec: input.plan.settings.codec,
        format: input.plan.settings.format,
        width: input.plan.settings.width,
        height: input.plan.settings.height,
        fps: input.plan.settings.fps,
        durationSec: input.plan.durationSec,
        ms: Date.now() - renderStartedAt,
        bytes: outcome.result.bytes,
      });
      return { output: outcome.result.path, bytes: outcome.result.bytes, frames: outcome.result.frames };
    },
    merge: async (outputs, output, titles) => ({
      output: await mergeAlbum(outputs, output, titles),
    }),
    toMediaUrl: (filePath) => {
      try {
        allowPickedFile(filePath);
        return createMediaUrl(filePath);
      } catch (error) {
        logger.warn("pipeline media url failed", { error: String(error) });
        return null;
      }
    },
    onLargeMerge: (alert) => {
      logger.warn("large merged video", alert);
      const window = getShellWindow();
      if (window && !window.webContents.isDestroyed()) {
        window.webContents.send("pipeline:large-merge", alert);
      }
      if (!window?.isFocused() && Notification.isSupported()) {
        new Notification({ title: "Large merged video", body: largeMergeMessage(alert) }).show();
      }
    },
    onEvent: (event) => {
      logger.info("pipeline event", { batchId: event.batchId, reason: event.reason });
      notify();
    },
  });

  const startInBackground = (): void => {
    if (runner.isRunning()) return;
    let completed = false;
    void runner
      .run()
      .then((summary) => {
        completed = !summary.stopped;
      })
      .catch((error: unknown) => {
        lastError = error instanceof Error ? error.message : String(error);
        logger.error("pipeline run failed", { error: lastError });
        notify();
      })
      .finally(() => {
        notify();
        // Release the hidden window when nothing is left to render.
        const pending = listQueue(store).some((job) => job.status === "queued");
        if (!pending) options.host.disposeRenderer();
        // Work queued while the last merge ran would otherwise wait forever.
        else if (completed) startInBackground();
      });
  };

  // Auto-video: watch Progress rows and enqueue the next ready branch. It is
  // independent of the visible page, so a batch can finish while the user is
  // elsewhere. Settings/Profiles/templates are cached for a minute.
  const autoVideo = new AutoVideoCoordinator({
    store,
    templatesRoot: paths.templates,
    isRunnerRunning: () => runner.isRunning(),
    startRunner: startInBackground,
    onChanged: notify,
    log: (level, message, detail) => logger[level](message, detail),
  });
  // Finish merges that the last shutdown cut off, once the app has settled.
  if (interruptedMerges.length > 0) {
    setTimeout(() => {
      void (async () => {
        for (const batchId of interruptedMerges) {
          // A running render blocks merging; "Merge videos" stays available.
          if (runner.isRunning()) return;
          const result = await runner.mergeCompleted(batchId);
          logger.info("interrupted merge retried", { merged: Boolean(result.output) });
          notify();
        }
      })().catch((error: unknown) => {
        logger.warn("interrupted merge failed", { error: String(error) });
      });
    }, 5_000).unref?.();
  }
  const autoVideoDisabled =
    process.env.CAMXORA_DISABLE_AUTO_VIDEO === "1" ||
    (process.env.CAMXORA_E2E === "1" && process.env.CAMXORA_AUTO_VIDEO !== "1");
  if (!autoVideoDisabled) autoVideo.start();
  app.on("before-quit", () => autoVideo.stop());

  const begin = (enqueued: number, restarted = false) => {
    const waiting = runner.isRunning() && !restarted;
    lastError = null;
    startInBackground();
    notify();
    return { enqueued, started: true, waiting };
  };

  /** Regenerate a row whose local queue was cleared. */
  const forceFromPlatform = async (row: { batchId: string; profileId: string; role: string }) => {
    const created = await autoVideo.enqueueRow(row);
    if (created.created === 0) {
      return refuse(
        "PIPELINE_NOT_READY",
        "This run cannot render yet. It needs all MP3s, a background image, a template for the channel, and Video (16:9) or Video (9:16) switched on. Nothing was deleted.",
      );
    }
    for (const job of listQueue(store)) {
      if (job.batchId.startsWith(`${row.batchId}:`) && job.status === "queued") {
        removeTrackVariants(job);
      }
    }
    logger.info("pipeline regenerate", { mode: "rebuild", renders: created.created });
    return ok(begin(created.created));
  };

  controls = {
    isRowBusy: (externalBatchId, directory) => {
      const jobs = listQueue(store).filter(
        (job) =>
          job.batchId.startsWith(`${externalBatchId}:`) &&
          path.resolve(job.outputDir) === path.resolve(directory),
      );
      return jobs.some(
        (job) =>
          ["rendering", "encoding", "merging"].includes(job.status) ||
          store.getBatch(job.batchId)?.status === "merging",
      );
    },
    resume: (jobIds) => {
      const ids = new Set(jobIds);
      let count = 0;
      for (const job of listQueue(store)) {
        if (!ids.has(job.id) || job.status === "done" || isActive(job.status)) continue;
        updateQueueJob(store, job.id, {
          status: "queued",
          stage: "queued",
          progress: 0,
          error: null,
        });
        const batch = store.getBatch(job.batchId);
        if (batch) store.upsertBatch({ ...batch, status: "idle", error: null, updatedAt: Date.now() });
        count += 1;
      }
      const waiting = listQueue(store).some((job) => ids.has(job.id) && job.status === "queued");
      if (waiting) startInBackground();
      notify();
      return count;
    },
  };

  ipcMain.handle("pipeline:list", (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      return ok(snapshotOf(store, paths.templates, runner.isRunning(), lastError, autoVideo.status()));
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("pipeline:enqueue", async (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let request: z.infer<typeof enqueueSchema>;
    try {
      request = enqueueSchema.parse(payload);
    } catch {
      return fail("INVALID_REQUEST", "The render request is not valid.");
    }

    let result: PipelineEnqueueResult;
    try {
      result = enqueuePipelineRequest({
        store,
        templatesRoot: paths.templates,
        request,
      });
    } catch (error) {
      return fail(
        "OUTPUT_DIR_INVALID",
        error instanceof Error ? error.message : "The output folder is not usable.",
      );
    }

    if (result.created > 0 && request.autostart) {
      result.started = true;
      startInBackground();
    }
    notify();
    return ok(result);
  });

  ipcMain.handle("pipeline:start", async (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    if (runner.isRunning()) return ok({ started: false, running: true });
    const queued = listQueue(store).filter((job) => job.status === "queued");
    if (queued.length === 0) {
      return refuse("PIPELINE_EMPTY", "There is no queued render to start.");
    }
    if (!(await checkFfmpeg())) return refuse("FFMPEG_MISSING", FFMPEG_MISSING_MESSAGE);
    lastError = null;
    startInBackground();
    return ok({ started: true, running: true });
  });

  ipcMain.handle("pipeline:cancel", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let jobIds: string[] | undefined;
    try {
      jobIds = cancelSchema.parse(payload ?? {}).jobIds;
    } catch {
      return fail("INVALID_REQUEST", "The cancel request is not valid.");
    }
    if (!jobIds) {
      const outcome = runner.cancel();
      notify();
      return ok(outcome);
    }
    // One run only: the other runs in the queue keep rendering.
    const ids = new Set(jobIds);
    const current = runner.restartCurrent(ids, "cancelled");
    const batchIds = new Set<string>();
    for (const job of listQueue(store)) {
      if (!ids.has(job.id)) continue;
      if (job.id === current) batchIds.add(job.batchId);
      if (job.status !== "queued") continue;
      updateQueueJob(store, job.id, {
        status: "cancelled",
        stage: "cancelled",
        error: "Cancelled before it started.",
      });
      batchIds.add(job.batchId);
    }
    notify();
    return ok({ cancelled: batchIds.size > 0, batchIds: [...batchIds] });
  });

  ipcMain.handle("pipeline:retry", async (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let batchId: string | undefined;
    try {
      batchId = retrySchema.parse(payload ?? {}).batchId;
    } catch {
      return fail("INVALID_REQUEST", "The retry request is not valid.");
    }
    const canRender = await checkFfmpeg();
    const failed = retryableJobs(store, batchId);
    if (failed.length === 0) {
      return refuse("PIPELINE_NOTHING_TO_RETRY", "There is no failed render to retry.");
    }
    if (!canRender) return refuse("FFMPEG_MISSING", FFMPEG_MISSING_MESSAGE);
    const created = enqueuePipelineJobs(
      store,
      failed.map((job) => ({
        batchId: job.batchId,
        branch: job.branch,
        templateId: job.templateId,
        audioPath: job.audioPath,
        backgroundPath: job.backgroundPath,
        logoPath: job.logoPath,
        outputDir: job.outputDir,
        title: job.title,
        artist: job.artist,
        album: job.album,
        merge: job.merge,
        reelDurationSec: job.reelDurationSec,
      })),
    );
    if (created.length === 0) {
      return refuse("PIPELINE_NOTHING_TO_RETRY", "Those renders could not be re-queued.");
    }
    for (const id of new Set(created.map((job) => job.batchId))) {
      const batch = store.getBatch(id);
      if (batch) store.upsertBatch({ ...batch, status: "idle", error: null, updatedAt: Date.now() });
    }
    logger.info("pipeline retry", { renders: created.length, waiting: runner.isRunning() });
    return ok(begin(created.length));
  });

  ipcMain.handle("pipeline:force", async (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let input: z.infer<typeof forceSchema>;
    try {
      input = forceSchema.parse(payload);
    } catch {
      return fail("INVALID_REQUEST", "The regenerate request is not valid.");
    }
    try {
      const ids = new Set(input.jobIds ?? []);
      const queue = listQueue(store);
      const named = queue.filter(
        (job) =>
          (input.batchId ? job.batchId === input.batchId : ids.size > 0) &&
          (ids.size === 0 || ids.has(job.id)),
      );
      const namedBatches = new Set(named.map((job) => job.batchId));
      const broken = (job: (typeof named)[number]): boolean => {
        if (job.status === "failed" || job.status === "cancelled") return true;
        if (isActive(job.status)) return false;
        if (!job.output) return true;
        try {
          return fs.statSync(job.output).size <= 0;
        } catch {
          return true;
        }
      };
      // Force empties the run folder, so it must always cover whole batches:
      // a partial list would delete tracks that are not rendered again.
      const selected =
        input.mode === "force"
          ? queue.filter((job) => namedBatches.has(job.batchId))
          : input.mode === "repair"
            ? named.filter(broken)
            : named;

      if (selected.length === 0) {
        if (input.mode === "force" && input.row) {
          if (!(await checkFfmpeg())) {
            return refuse("FFMPEG_MISSING", `${FFMPEG_MISSING_MESSAGE} Nothing was deleted.`);
          }
          return await forceFromPlatform(input.row);
        }
        return refuse(
          "PIPELINE_NOTHING_TO_RETRY",
          input.mode === "repair"
            ? "Every video of this run is already on disk."
            : "There is no render to regenerate.",
        );
      }
      const merging = [...new Set(selected.map((job) => job.batchId))].some(
        (batchId) => store.getBatch(batchId)?.status === "merging",
      );
      if (merging) {
        return refuse("PIPELINE_BUSY", "This run is merging now. Try again when the merge is finished.");
      }
      // Checked before anything is deleted: without FFmpeg every render fails at once.
      if (!(await checkFfmpeg())) {
        return refuse("FFMPEG_MISSING", `${FFMPEG_MISSING_MESSAGE} Nothing was deleted.`);
      }
      const missing = selected.filter((job) => !fs.existsSync(job.audioPath));
      if (missing.length > 0) {
        return refuse(
          "PIPELINE_AUDIO_MISSING",
          `${missing.length} of ${selected.length} songs are not on disk. Use "Download missing MP3s" first. Nothing was deleted.`,
        );
      }

      // "Force" follows the channel's current template, so a new choice applies.
      const templates = new Map<string, string>();
      if (input.mode === "force") {
        for (const batchId of new Set(selected.map((job) => job.batchId))) {
          const branch = selected.find((job) => job.batchId === batchId)?.branch ?? "long";
          const current = await autoVideo.currentTemplate(batchId, branch).catch(() => null);
          if (current) templates.set(batchId, current);
        }
      }
      const installed = new Set(listVideoTemplates(paths.templates).map((item) => item.id));
      const gone = selected.find(
        (job) => !installed.has(templates.get(job.batchId) ?? job.templateId),
      );
      if (gone) {
        return refuse(
          "PIPELINE_TEMPLATE_MISSING",
          "The video template of this run is no longer installed. Choose a template for the channel, then try again. Nothing was deleted.",
        );
      }

      // The item that renders now starts over; the runner re-queues it itself.
      const restarted = runner.restartCurrent(selected.map((job) => job.id));
      if (input.mode === "force") {
        // Another run may share the folder; its videos are not ours to delete.
        const others = new Set<string>();
        for (const job of queue) {
          if (job.output && !namedBatches.has(job.batchId)) others.add(path.resolve(job.output));
        }
        for (const batch of store.listBatches()) {
          if (batch.mergedOutput && !namedBatches.has(batch.batchId)) {
            others.add(path.resolve(batch.mergedOutput));
          }
        }
        for (const directory of new Set(selected.map((job) => job.outputDir))) {
          removeAllMp4(directory, others);
        }
      }
      for (const job of selected) {
        const templateId = templates.get(job.batchId);
        if (templateId && templateId !== job.templateId) {
          rewriteQueueJob(store, job.id, { templateId });
        }
        if (job.id === restarted) continue;
        removeTrackVariants(job);
        if (job.output) removeQuietly(job.output);
        updateQueueJob(store, job.id, {
          status: "queued",
          stage: "queued",
          progress: 0,
          error: null,
          output: null,
        });
      }
      for (const batchId of new Set(selected.map((job) => job.batchId))) {
        const batch = store.getBatch(batchId);
        if (!batch) continue;
        if (batch.mergedOutput) {
          removeQuietly(batch.mergedOutput);
          removeTrackList(batch.mergedOutput);
          removeSiblings(batch.mergedOutput);
        }
        const batchJobs = listQueue(store).filter((job) => job.batchId === batchId);
        const singleBranch = new Set(batchJobs.map((job) => job.branch)).size <= 1;
        store.upsertBatch({
          ...batch,
          // Keep auto-merge only for a single-orientation batch.
          merge: singleBranch ? batch.merge : false,
          status: "idle",
          mergedOutput: null,
          error: null,
          updatedAt: Date.now(),
        });
      }
      logger.info("pipeline regenerate", {
        mode: input.mode,
        renders: selected.length,
        restarted: restarted !== null,
        waiting: runner.isRunning(),
      });
      return ok(begin(selected.length, restarted !== null));
    } catch (error) {
      logger.error("pipeline regenerate failed", { error: String(error) });
      return toError(error);
    }
  });

  ipcMain.handle("pipeline:delete-external", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let input: z.infer<typeof deleteExternalSchema>;
    try {
      input = deleteExternalSchema.parse(payload);
    } catch {
      return fail("INVALID_REQUEST", "The delete request is not valid.");
    }
    const prefix = `${input.externalBatchId}:`;
    const merging = store
      .listBatches()
      .some((batch) => batch.batchId.startsWith(prefix) && batch.status === "merging");
    if (merging) {
      return refuse("PIPELINE_BUSY", "This run is merging now. Delete it when the merge is finished.");
    }
    const jobs = listQueue(store).filter((job) => job.batchId.startsWith(prefix));
    // Stop only this batch's render; other runs keep going.
    runner.restartCurrent(
      jobs.map((job) => job.id),
      "cancelled",
    );
    forgetClearedBatches(store, [...new Set(jobs.map((job) => job.batchId))]);
    const others = new Set(
      listQueue(store)
        .filter((job) => job.output && !job.batchId.startsWith(prefix))
        .map((job) => path.resolve(job.output ?? "")),
    );
    const dirs = new Set(jobs.map((job) => job.outputDir));
    for (const directory of dirs) removeAllMp4(directory, others);
    for (const job of jobs) {
      if (job.output) removeQuietly(job.output);
      store.deleteJob(job.id);
    }
    for (const batch of store.listBatches()) {
      if (!batch.batchId.startsWith(prefix)) continue;
      if (batch.mergedOutput) {
        removeQuietly(batch.mergedOutput);
        removeTrackList(batch.mergedOutput);
        removeSiblings(batch.mergedOutput);
      }
      store.deleteBatch(batch.batchId);
    }
    notify();
    return ok({ removed: jobs.length });
  });

  ipcMain.handle("pipeline:clear", (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    const removed = clearFinishedJobs(store);
    if (!runner.isRunning()) {
      for (const batch of store.listBatches()) {
        if (jobsForBatch(store, batch.batchId).length === 0) store.deleteBatch(batch.batchId);
      }
    }
    notify();
    return ok({ removed });
  });

  ipcMain.handle("pipeline:merge", async (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let input: z.infer<typeof mergeSchema>;
    try {
      input = mergeSchema.parse(payload);
    } catch {
      return fail("INVALID_REQUEST", "The merge request is not valid.");
    }
    if (runner.isRunning()) {
      return refuse("PIPELINE_BUSY", "Wait for the running render to finish before merging.");
    }
    try {
      const result = await runner.mergeCompleted(input.batchId);
      notify();
      if (!result.output) {
        return refuse("PIPELINE_MERGE_SKIPPED", result.message ?? "Nothing is ready to merge yet.");
      }
      lastError = null;
      return ok({ output: result.output });
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error);
      logger.error("pipeline merge failed", { batchId: input.batchId, error: lastError });
      notify();
      return toError(error);
    }
  });

  ipcMain.handle("pipeline:reveal", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let target: string;
    try {
      target = revealSchema.parse(payload).path;
    } catch {
      return fail("INVALID_REQUEST", "The reveal request is not valid.");
    }
    const known = new Set<string>();
    for (const job of listQueue(store)) if (job.output) known.add(path.resolve(job.output));
    for (const batch of store.listBatches()) {
      if (batch.mergedOutput) known.add(path.resolve(batch.mergedOutput));
    }
    const resolved = path.resolve(target);
    if (!known.has(resolved) || !fs.existsSync(resolved)) {
      return refuse("PIPELINE_OUTPUT_NOT_FOUND", "That render is no longer available.");
    }
    shell.showItemInFolder(resolved);
    return ok(true);
  });
}

/** `-c copy` when the batch shares encoder settings; re-encode is the fallback. */
/**
 * Build the album: best opening song first and matched loudness when the
 * preference is on, otherwise (or when anything cannot be measured) the plain
 * join in album order. The track list always matches the file that was written.
 */
async function mergeAlbum(inputs: string[], output: string, titles: string[]): Promise<string> {
  let files = inputs;
  let names = titles;
  let measured: TrackMeasurement[] | null = null;
  assertMergeSpace(inputs, output);
  // A stale list must never describe a new file.
  removeTrackList(output);

  if (getDevicePreferences().mixEnhance !== false && inputs.length > 1) {
    try {
      const measurements: TrackMeasurement[] = [];
      for (const input of inputs) measurements.push(await measureTrack(input));
      const order = bestOpeningFirst(measurements);
      files = order.map((index) => inputs[index]);
      names = order.map((index) => titles[index]);
      measured = order.map((index) => measurements[index]);
    } catch (error) {
      logger.warn("mix measurement failed; keeping the album order", { error: String(error) });
    }
  }

  let merged = "";
  if (measured) {
    try {
      // planConcat validates the paths; planMix only changes the audio.
      planConcat(files, output, "copy");
      merged = (await mergeVideos(planMix(files, measured, output))).output;
    } catch (error) {
      logger.warn("mix failed; using the plain merge", { error: String(error) });
    }
  }
  if (!merged) merged = await mergeWithFallback(files, output);

  try {
    const durations = measured
      ? measured.map((track) => track.durationSec)
      : await Promise.all(files.map(async (file) => (await probe(file)).durationSec));
    writeTrackList(
      merged,
      mixTracks(names, durations, measured?.map((track) => track.dropSec)),
    );
  } catch (error) {
    logger.warn("track list was not written", { error: String(error) });
  }
  return merged;
}

async function mergeWithFallback(inputs: string[], output: string): Promise<string> {
  try {
    const result = await mergeVideos(planConcat(inputs, output, "copy"));
    return result.output;
  } catch (error) {
    logger.warn("pipeline merge copy failed; re-encoding", { error: String(error) });
    const fallback = uniqueOutputPath(path.dirname(output), `${path.basename(output, ".mp4")}-rec`);
    const result = await mergeVideos(planConcat(inputs, fallback, "reencode"));
    return result.output;
  }
}
