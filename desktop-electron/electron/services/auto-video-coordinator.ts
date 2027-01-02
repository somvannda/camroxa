/**
 * Background auto-video coordinator.
 *
 * Polls the platform while the app is signed in and starts local Vizzy renders
 * when a Progress row becomes ready:
 *   audio downloads complete + branch background exists + profile template.
 *
 * Rendering itself stays in the offscreen host; this only decides *what* to
 * enqueue. It is independent of the page the user is on, so a batch finishes
 * even when the Music/Progress view is closed.
 *
 * Long and reel use separate pipeline batch ids, so a merge can never combine a
 * 16:9 and a 9:16 render.
 */
import fs from "node:fs";
import path from "node:path";
import { logger } from "./logger";
import { apiRequest, apiRequestBytes } from "./api-client";
import { cachedImageMatches, writeCachedImage } from "./image-cache";
import { isPathInside } from "./media-utils";
import { getDevicePreferences } from "./device-settings";
import { getRunFolders, isInMovedRunFolder } from "./run-folders";
import { resolveRunPath, runKeyOf } from "../shared/run-folders";
import { sessionStore } from "./session";
import { forgetClearedBatches, listQueue, readClearedBatches } from "./pipeline-queue";
import { enqueuePipelineRequest } from "./pipeline-enqueue";
import { listVideoTemplates } from "./video-templates";
import {
  selectAutoVideoCandidate,
  type AutoVideoBranch,
  type AutoVideoCandidate,
  type AutoVideoHistoryBatch,
  type AutoVideoProfile,
  type AutoVideoProgressRow,
  type AutoVideoSwitches,
} from "./auto-video";
import type { Store } from "./database";
import type {
  PipelineAutoStatus,
  PipelineBranch,
} from "../shared/types";

const DEFAULT_INTERVAL_MS = 12_000;
const DEFAULT_CACHE_MS = 15_000;
/**
 * Runs this close to the newest one still render by themselves. Saved sessions
 * are often started hours apart, and one hour dropped the earlier session while
 * its videos were still waiting. Yesterday's runs stay out.
 */
const ACTIVE_WINDOW_MS = 12 * 60 * 60 * 1000;

export interface AutoVideoCoordinatorDeps {
  store: Store;
  templatesRoot: string;
  isRunnerRunning: () => boolean;
  startRunner: () => void;
  onChanged?: () => void;
  /** Test hook; defaults to the real authenticated API client. */
  request?: typeof apiRequest;
  /** Test hook; the real coordinator only polls while signed in. */
  hasSession?: () => boolean;
  /** Test hook; defaults to the device's configured Suno output folder. */
  getSunoOutputDir?: () => string;
  intervalMs?: number;
  cacheMs?: number;
  log?: (level: "info" | "warn" | "error", message: string, detail?: unknown) => void;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function asArray<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[];
  const record = asRecord(value);
  for (const key of ["profiles", "rows", "batches", "items", "results"]) {
    if (Array.isArray(record[key])) return record[key] as T[];
  }
  return [];
}

function readBoolean(value: unknown): boolean {
  if (value === true) return true;
  if (value === false || value === null || value === undefined) return false;
  if (typeof value === "number") return value !== 0;
  const text = String(value).trim().toLowerCase();
  return text === "true" || text === "1" || text === "on" || text === "yes";
}

function clean(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function normalizeReelDuration(value: unknown): number {
  const numeric = Math.round(Number(value));
  return [10, 15, 30, 60, 90, 0].includes(numeric) ? numeric : 30;
}

interface Cache<T> {
  at: number;
  value: T;
}

export class AutoVideoCoordinator {
  private timer: NodeJS.Timeout | null = null;
  private running = false;
  private polling = false;
  private profilesCache: Cache<AutoVideoProfile[]> | null = null;
  private templatesCache:
    | Cache<Array<{ id: string; kind: AutoVideoBranch }>>
    | null = null;
  private lastError = "";
  private lastSkip = "";
  private current: PipelineAutoStatus = {
    running: false,
    state: "stopped",
    message: "stopped.",
    lastPollAt: null,
  };

  constructor(private readonly deps: AutoVideoCoordinatorDeps) {}

  status(): PipelineAutoStatus {
    return { ...this.current };
  }

  start(options: { immediate?: boolean } = {}): void {
    if (this.running) return;
    this.running = true;
    this.setStatus("idle", "Watching for a run with MP3s, a background and a saved template.");
    const interval = this.deps.intervalMs ?? DEFAULT_INTERVAL_MS;
    this.timer = setInterval(() => void this.tick(), interval);
    this.timer.unref?.();
    if (options.immediate !== false) void this.tick();
    this.log("info", "auto-video coordinator started", { interval });
  }

  stop(): void {
    if (!this.running) return;
    this.running = false;
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.setStatus("stopped", "stopped.");
    this.log("info", "auto-video coordinator stopped");
  }

  isRunning(): boolean {
    return this.running;
  }

  /** One poll. Public so a future manual kick/retry can reuse the same rules. */
  async tick(): Promise<void> {
    if (!this.running || this.polling) return;
    this.touchPoll();
    if (!this.hasSession()) {
      this.setStatus("idle", "Sign in to auto-render videos.");
      return;
    }
    if (this.deps.isRunnerRunning()) {
      this.setStatus("rendering", "Rendering queued videos.");
      return;
    }

    const queued = listQueue(this.deps.store).some(
      (job) =>
        job.status === "queued" ||
        job.status === "rendering" ||
        job.status === "encoding" ||
        job.status === "merging",
    );
    if (queued) {
      // Resume a durable queue left behind by a restart.
      this.setStatus("rendering", "Resuming queued videos.");
      this.deps.startRunner();
      return;
    }

    this.polling = true;
    try {
      const settings = await this.settings();
      if (!settings.long && !settings.reel) {
        this.setStatus("idle", "Video (16:9) and Video (9:16) are both off.");
        return;
      }

      const [progress, history, profiles, templates] = await Promise.all([
        this.request({ method: "GET", path: "/progress", query: { limit: 100 } }),
        this.request({ method: "GET", path: "/music/history", query: { limit: 100 } }),
        this.profiles(),
        this.templates(),
      ]);

      const rawRows = asArray<AutoVideoProgressRow>(progress.data).filter(
        (row) => row && typeof row === "object" && row.meta && typeof row.meta === "object",
      );
      // A relative run key is relative to the device's Suno output folder, not
      // the app's working directory; resolve it before the render queue sees it.
      const sunoRoot = this.sunoOutputDir();
      const rows =
        sunoRoot === ""
          ? rawRows
          : rawRows.map((row) => {
              const runDir = clean(row.meta.run_dir);
              if (!runDir) return row;
              return { ...row, meta: { ...row.meta, run_dir: this.resolveRun(runDir) } };
            });
      const batches = asArray<AutoVideoHistoryBatch>(history.data);
      if (rows.length === 0 || batches.length === 0) {
        this.setStatus("waiting", "Waiting for a batch with finished downloads.");
        return;
      }
      // Keep the newest generation, but include every date created in the same
      // plan window (a multi-day batch creates all run dates together). Filtering
      // by the single latest run date skipped earlier days of the same plan.
      const startedAt = (row: AutoVideoProgressRow): number => {
        const parsed = Date.parse(clean(row.meta.music_started_at));
        return Number.isFinite(parsed) ? parsed : 0;
      };
      const latestGenerationAt = rows.reduce(
        (latest, row) => Math.max(latest, startedAt(row)),
        0,
      );
      const activeRows =
        latestGenerationAt > 0
          ? rows.filter((row) => {
              const at = startedAt(row);
              return at > 0 && latestGenerationAt - at <= ACTIVE_WINDOW_MS;
            })
          : rows;

      // A missing run background blocks the plan; cache the generated images
      // here instead of waiting for the Image page to be opened.
      await this.syncRunImages(activeRows, settings).catch(() => 0);
      await this.syncLocalAssets(activeRows).catch(() => 0);

      const candidate = selectAutoVideoCandidate({
        settings,
        rows: activeRows,
        batches,
        profiles,
        templates,
        localJobs: listQueue(this.deps.store),
        clearedBatchIds: new Set(readClearedBatches(this.deps.store)),
        resolveBackground: (row, branch) => this.resolveBackground(row, branch),
      });
      if (!candidate) {
        this.lastSkip = "";
        this.setStatus(
          "waiting",
          "Waiting for finished MP3s, a 16:9/9:16 background and the saved template.",
        );
        return;
      }

      const result = this.enqueueCandidate(candidate);

      if (result.created > 0) {
        this.lastSkip = "";
        this.log("info", "auto-video enqueued", {
          batchId: candidate.pipelineBatchId,
          branch: candidate.branch,
          renders: result.created,
          templateId: candidate.templateId,
        });
        this.setStatus(
          "queued",
          `Queued ${result.created} ${candidate.branch === "reel" ? "reel" : "16:9"} render${
            result.created === 1 ? "" : "s"
          }.`,
          { batchId: candidate.pipelineBatchId, branch: candidate.branch },
        );
        this.deps.onChanged?.();
        this.deps.startRunner();
        return;
      }

      const reason = result.message ?? "Nothing was queued.";
      this.setStatus("waiting", reason);
      if (reason !== this.lastSkip) {
        this.lastSkip = reason;
        this.log("warn", "auto-video skipped a ready row", {
          batchId: candidate.pipelineBatchId,
          branch: candidate.branch,
          reason,
        });
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.setStatus("error", message);
      if (message !== this.lastError) {
        this.lastError = message;
        this.log("warn", "auto-video poll failed", { error: message });
      }
    } finally {
      this.polling = false;
    }
  }

  /* ------------------------------------------------------------------ */

  private enqueueCandidate(candidate: AutoVideoCandidate) {
    const outputDir = this.resolveRun(candidate.outputDir);
    return enqueuePipelineRequest({
      store: this.deps.store,
      templatesRoot: this.deps.templatesRoot,
      request: {
        batchId: candidate.pipelineBatchId,
        outputDir,
        merge: candidate.merge,
        mergeName: candidate.mergeName,
        jobs: candidate.jobs.map((job) => ({
          ...job,
          audioDir: this.sunoOutputDir()
            ? this.resolveRun(job.audioDir)
            : path.resolve(outputDir, job.audioDir),
        })),
      },
    });
  }

  /** The template the channel uses now, or null when it is not installed. */
  async currentTemplate(pipelineBatchId: string, branch: AutoVideoBranch): Promise<string | null> {
    const profileId = pipelineBatchId.split(":")[2] ?? "";
    if (!profileId) return null;
    this.profilesCache = null;
    this.templatesCache = null;
    const profile = (await this.profiles()).find((item) => clean(item.id) === profileId);
    const templateId = clean(
      branch === "long" ? profile?.video_template_id : profile?.reel_template_id,
    );
    if (!templateId) return null;
    const installed = await this.templates();
    return installed.some((item) => item.id === templateId && item.kind === branch)
      ? templateId
      : null;
  }

  /**
   * Queue one Progress row again from the platform data.
   *
   * Used by "Force regenerate MP4s" when the local queue no longer has the row,
   * for example after "Clear finished". It follows the same readiness rules.
   */
  async enqueueRow(target: {
    batchId: string;
    profileId: string;
    role: string;
  }): Promise<{ created: number; branches: AutoVideoBranch[]; outputDir: string }> {
    this.profilesCache = null;
    this.templatesCache = null;
    const [settings, progress, history, profiles, templates] = await Promise.all([
      this.settings(),
      this.request({ method: "GET", path: "/progress", query: { limit: 100 } }),
      this.request({ method: "GET", path: "/music/history", query: { limit: 100 } }),
      this.profiles(),
      this.templates(),
    ]);
    const row = asArray<AutoVideoProgressRow>(progress.data).find(
      (item) =>
        (clean(item?.meta?.batch_id) || clean(item?.batch)) === target.batchId &&
        clean(item.meta.profile_id) === target.profileId &&
        (clean(item.meta.role) || "OK").toUpperCase() === target.role.toUpperCase(),
    );
    const branches: AutoVideoBranch[] = [];
    let created = 0;
    let outputDir = "";
    if (!row) return { created, branches, outputDir };
    const ready: AutoVideoProgressRow = {
      ...row,
      meta: {
        ...row.meta,
        pipeline_complete: false,
        run_dir: this.resolveRun(clean(row.meta.run_dir)),
      },
    };
    for (const branch of ["long", "reel"] as const) {
      if (!settings[branch]) continue;
      const candidate = selectAutoVideoCandidate({
        settings: { ...settings, long: branch === "long", reel: branch === "reel" },
        rows: [ready],
        batches: asArray<AutoVideoHistoryBatch>(history.data),
        profiles,
        templates,
        localJobs: listQueue(this.deps.store),
        resolveBackground: (item, side) => this.resolveBackground(item, side),
      });
      if (!candidate) continue;
      const result = this.enqueueCandidate(candidate);
      if (result.created === 0) continue;
      forgetClearedBatches(this.deps.store, [candidate.pipelineBatchId]);
      created += result.created;
      branches.push(branch);
      outputDir = this.resolveRun(candidate.outputDir);
    }
    return { created, branches, outputDir };
  }

  private resolveRun(value: string): string {
    return resolveRunPath(value, this.sunoOutputDir(), getRunFolders(this.deps.store));
  }

  private isManaged(root: string, target: string): boolean {
    return isPathInside(root, target) || isInMovedRunFolder(target, this.deps.store);
  }

  private sunoOutputDir(): string {
    try {
      const configured = this.deps.getSunoOutputDir?.() ?? getDevicePreferences(this.deps.store).sunoOutputDir;
      return clean(configured);
    } catch {
      return "";
    }
  }

  private async settings(): Promise<AutoVideoSwitches> {
    // Read every tick: the user can check/uncheck Video at any moment.
    const response = await this.request({ method: "GET", path: "/settings" });
    const data = asRecord(response.data);
    const longMergeSetting = data.autoMergeAfterVideo;
    const hasLongMergeSetting =
      longMergeSetting !== undefined && longMergeSetting !== null;
    return {
      long: readBoolean(data.autoVideoAfterSuno),
      reel: readBoolean(data.autoReelAfterVideo),
      // Merge Video (16:9) is on by default; an explicit saved false turns it off.
      merge: hasLongMergeSetting ? readBoolean(longMergeSetting) : true,
      mergeReel: readBoolean(data.autoMergeReelAfterVideo),
      reelDurationSec: normalizeReelDuration(data.reelDurationSec),
    };
  }

  private async profiles(): Promise<AutoVideoProfile[]> {
    if (this.fresh(this.profilesCache)) return this.profilesCache.value;
    const response = await this.request({ method: "GET", path: "/profiles" });
    const value = asArray<AutoVideoProfile>(response.data).filter(
      (profile) => profile && clean(profile.id),
    );
    this.profilesCache = { at: Date.now(), value };
    return value;
  }

  private async templates(): Promise<Array<{ id: string; kind: AutoVideoBranch }>> {
    if (this.fresh(this.templatesCache)) return this.templatesCache.value;
    const value = listVideoTemplates(this.deps.templatesRoot).map((template) => ({
      id: template.id,
      kind: template.kind,
    }));
    this.templatesCache = { at: Date.now(), value };
    return value;
  }

  private fresh<T>(cache: Cache<T> | null): cache is Cache<T> {
    if (!cache) return false;
    const ttl = this.deps.cacheMs ?? DEFAULT_CACHE_MS;
    return Date.now() - cache.at < ttl;
  }

  private get request(): typeof apiRequest {
    return this.deps.request ?? apiRequest;
  }

  private setStatus(
    state: PipelineAutoStatus["state"],
    message: string,
    extra: { batchId?: string; branch?: PipelineBranch } = {},
  ): void {
    this.current = {
      running: this.running,
      state,
      message,
      lastPollAt: this.current.lastPollAt,
      ...extra,
    };
  }

  private touchPoll(): void {
    this.current = { ...this.current, running: this.running, lastPollAt: Date.now() };
  }

  private hasSession(): boolean {
    if (this.deps.hasSession) return this.deps.hasSession();
    return Boolean(sessionStore.load()?.accessToken);
  }

  /** Prefer the API/run-folder path, then the known local filenames. */
  private resolveBackground(
    row: AutoVideoProgressRow,
    branch: AutoVideoBranch,
  ): string | null {
    const meta = row.meta;
    const runDir = clean(meta.run_dir);
    const stored = clean(
      branch === "long" ? meta.background_16x9_path : meta.background_9x16_path,
    );
    const absolute = (value: string): string | null => {
      if (!value) return null;
      const resolved = path.isAbsolute(value)
        ? value
        : path.resolve(runDir || ".", value);
      try {
        return fs.statSync(resolved).isFile() ? resolved : null;
      } catch {
        return null;
      }
    };

    const fromMeta = absolute(stored);
    if (fromMeta) return fromMeta;
    if (!runDir) return null;

    const stem = branch === "long" ? "background-16x9" : "background-9x16";
    const altStem = branch === "long" ? "background_16x9" : "background_9x16";
    for (const name of [
      `${stem}.png`,
      `${stem}.jpg`,
      `${stem}.jpeg`,
      `${stem}.webp`,
      `${altStem}.png`,
      `${altStem}.jpg`,
      `${altStem}.jpeg`,
      `${altStem}.webp`,
    ]) {
      const found = absolute(path.join(runDir, name));
      if (found) return found;
    }
    return null;
  }

  private lastImageSyncAt = 0;
  private lastAssetSyncAt = 0;
  private lastAssetSyncSignature = "";

  /**
   * Report locally verified image assets to the platform Progress row.
   *
   * The backend cannot inspect the desktop disk; without this sync its rows stay
   * at "Waiting for image assets" even after the coordinator downloaded the
   * generated images into the run folder.
   */
  private async syncLocalAssets(rows: AutoVideoProgressRow[]): Promise<number> {
    const now = Date.now();
    if (now - this.lastAssetSyncAt < 30_000) return 0;
    this.lastAssetSyncAt = now;

    const root = this.sunoOutputDir();
    if (!root) return 0;

    const assetStems: Array<[string, string[]]> = [
      ["background_16x9_path", ["background-16x9", "background_16x9"]],
      ["background_9x16_path", ["background-9x16", "background_9x16"]],
      ["thumbnail_16x9_path", ["thumbnail-16x9", "thumbnail_16x9"]],
      ["thumbnail_9x16_path", ["thumbnail-9x16", "thumbnail_9x16"]],
    ];
    const extensions = ["png", "jpg", "jpeg", "webp"];

    const items: Array<Record<string, unknown>> = [];
    for (const row of rows) {
      const meta = row.meta;
      const batchId = clean(meta.batch_id) || clean(row.batch);
      const profileId = clean(meta.profile_id);
      const role = clean(meta.role) || "OK";
      const runDir = clean(meta.run_dir);
      if (!batchId || !profileId || !runDir) continue;
      const absoluteRunDir = path.resolve(this.resolveRun(runDir));
      if (!this.isManaged(root, absoluteRunDir)) continue;

      const found: Record<string, string> = {};
      for (const [key, stems] of assetStems) {
        let match = "";
        for (const stem of stems) {
          for (const extension of extensions) {
            const name = `${stem}.${extension}`;
            try {
              if (fs.statSync(path.join(absoluteRunDir, name)).isFile()) {
                match = name;
                break;
              }
            } catch {
              // Missing candidate; try the next extension/name.
            }
          }
          if (match) break;
        }
        if (match) found[key] = match;
      }
      if (Object.keys(found).length === 0) continue;

      const relativeRunDir = isPathInside(root, absoluteRunDir)
        ? path.relative(path.resolve(root), absoluteRunDir).replace(/\//g, "\\")
        : runKeyOf(absoluteRunDir);
      items.push({
        batch_id: batchId,
        profile_id: profileId,
        role,
        run_dir: relativeRunDir || runDir,
        ...found,
      });
    }

    if (items.length === 0) return 0;
    const signature = JSON.stringify(items);
    if (signature === this.lastAssetSyncSignature) return 0;
    try {
      await this.request({
        method: "POST",
        path: "/progress/sync-local",
        body: { items },
      });
      this.lastAssetSyncSignature = signature;
      this.log("info", "local image assets synced", { rows: items.length });
      return items.length;
    } catch (error) {
      this.log("warn", "local image asset sync failed", {
        error: error instanceof Error ? error.message : String(error),
      });
      return 0;
    }
  }

  /**
   * Download the run's generated images into the run folder.
   *
   * Image outputs live on the server until something reads them; the Image page
   * caches them only while its previews are mounted, so a batch could sit for
   * hours until the user happened to open that page. The coordinator needs the
   * 16:9/9:16 background to plan a render, so it caches the missing images
   * itself (backgrounds and thumbnails) before selecting a candidate.
   */
  private async syncRunImages(
    rows: AutoVideoProgressRow[],
    settings: AutoVideoSwitches,
  ): Promise<number> {
    const now = Date.now();
    if (now - this.lastImageSyncAt < 60_000) return 0;
    this.lastImageSyncAt = now;

    const root = this.sunoOutputDir();
    if (!root) return 0;

    const wanted = new Map<string, string>();
    const remember = (value: string, runDir: string): void => {
      const text = clean(value);
      if (!text) return;
      const absolute = path.isAbsolute(text) ? text : path.resolve(runDir, text);
      if (!this.isManaged(root, absolute)) return;
      wanted.set(absolute.toLowerCase(), absolute);
    };
    const branches: AutoVideoBranch[] = [];
    if (settings.long) branches.push("long");
    if (settings.reel) branches.push("reel");

    for (const row of rows) {
      const runDir = clean(row.meta.run_dir);
      if (!runDir) continue;
      for (const branch of branches) {
        remember(
          (branch === "long" ? row.meta.background_16x9_path : row.meta.background_9x16_path) ??
            "",
          runDir,
        );
        const stems =
          branch === "long"
            ? ["background-16x9", "background_16x9", "thumbnail-16x9", "thumbnail_16x9"]
            : ["background-9x16", "background_9x16", "thumbnail-9x16", "thumbnail_9x16"];
        for (const stem of stems) {
          for (const extension of ["png", "jpg", "jpeg", "webp"]) {
            remember(path.join(runDir, `${stem}.${extension}`), runDir);
          }
        }
      }
    }

    if (wanted.size === 0) return 0;

    let items: Array<Record<string, unknown>>;
    try {
      const response = await this.request({
        method: "GET",
        path: "/image-jobs",
        query: { limit: 200 },
      });
      items = asArray<Record<string, unknown>>(asRecord(response.data).items);
    } catch {
      return 0;
    }

    let written = 0;
    for (const job of items) {
      const status = String(job.status ?? "").toLowerCase();
      if (status !== "success" && status !== "completed") continue;
      const target = clean(
        typeof job.output_image_path === "string" ? job.output_image_path : "",
      );
      if (!target) continue;
      const absolute = this.resolveRun(target);
      const desired = wanted.get(absolute.toLowerCase());
      if (!desired) continue;
      const jobId = clean(typeof job.id === "string" ? job.id : "");
      const updatedAt = clean(job.updated_at);
      if (!jobId || !updatedAt) continue;
      // Refresh regenerated images too: a force-regenerated job keeps the same
      // run-folder filename, so existence alone would preserve stale bytes.
      if (cachedImageMatches(desired, jobId, updatedAt)) continue;
      try {
        const bytes = await apiRequestBytes({
          method: "GET",
          path: `/image-jobs/${encodeURIComponent(jobId)}/output`,
        });
        if (!bytes.bytes.byteLength) continue;
        writeCachedImage(desired, Buffer.from(bytes.bytes), { jobId, updatedAt });
        written += 1;
      } catch {
        // A failed fetch is retried on a later tick.
      }
    }
    if (written > 0) this.log("info", "image assets cached", { written });
    return written;
  }

  private log(
    level: "info" | "warn" | "error",
    message: string,
    detail?: unknown,
  ): void {
    if (this.deps.log) {
      this.deps.log(level, message, detail);
      return;
    }
    logger[level](message, detail);
  }
}
