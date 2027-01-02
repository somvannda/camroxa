/**
 * IPC surface for the P4 music download coordinator.
 *
 * The coordinator owns the network, the disk and the retry policy, so every
 * handler here is thin. Only the shell window may call these channels; the
 * download URL never reaches the renderer.
 */
import fs from "node:fs";
import path from "node:path";
import { BrowserWindow, ipcMain, shell } from "electron";
import { z } from "zod";
import { apiRequest } from "../services/api-client";
import {
  DownloadCoordinator,
  type DownloadFetchResult,
} from "../services/download-coordinator";
import { createNodeDownloadIo } from "../services/download-io";
import { getDevicePreferences } from "../services/device-settings";
import { getAppPaths } from "../services/paths";
import { isPathInside } from "../services/media-utils";
import { getRunFolders, saveRunFolders } from "../services/run-folders";
import {
  assertWritable,
  chooseRunFolder,
  moveRunVideos,
  prepareRunFolder,
  retargetRunJobs,
  type RedownloadItem,
} from "../services/run-folder-change";
import { getStore } from "../services/store";
import { resolveUserPath } from "../services/user-paths";
import { runKeyOf, withMovedRun } from "../shared/run-folders";
import { getPipelineControls } from "./pipeline";
import { logger } from "../services/logger";
import { fail, ok } from "../shared/types";
import { toError } from "./errors";

const DOWNLOAD_TIMEOUT_MS = 5 * 60_000;
const keySchema = z.object({ key: z.string().min(1).max(200) }).strict();

const recoverSchema = z
  .object({
    batchId: z.string().min(1).max(120),
    profileId: z.string().min(1).max(120),
    role: z.string().min(1).max(20),
    mode: z.enum(["missing", "change"]),
    runDir: z.string().max(4096).optional(),
    currentRunDir: z.string().max(4096).optional(),
    expected: z.number().int().min(0).max(500).optional(),
  })
  .strict();

function runKeyFor(absoluteDir: string, root: string): string {
  const resolved = path.resolve(absoluteDir);
  const base = path.resolve(root);
  if (!isPathInside(base, resolved)) return runKeyOf(resolved);
  // The platform keeps two names; a deeper folder is found through the local map.
  const relative = path.relative(base, resolved).replace(/\//g, "\\");
  return relative.split("\\").length === 2 ? relative : runKeyOf(resolved);
}

async function downloadToFile(url: string, target: string): Promise<void> {
  const response = await fetch(url, {
    redirect: "follow",
    signal: AbortSignal.timeout(10 * 60_000),
    headers: { "X-Camxora-Client": "desktop" },
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const bytes = Buffer.from(await response.arrayBuffer());
  if (bytes.byteLength === 0) throw new Error("empty file");
  fs.mkdirSync(path.dirname(target), { recursive: true });
  const temp = `${target}.part-${Date.now()}`;
  fs.writeFileSync(temp, bytes);
  fs.renameSync(temp, target);
}

let coordinator: DownloadCoordinator | null = null;

function resolveDownloadRoot(): { root: string; managed: boolean } {
  const configured = getDevicePreferences().sunoOutputDir.trim();
  if (configured && path.isAbsolute(configured)) {
    return { root: path.resolve(configured), managed: false };
  }
  return { root: getAppPaths().downloads, managed: true };
}

/**
 * Streams the URL the server handed out. The session token is deliberately not
 * attached: a signed download URL must stand on its own, and a malformed server
 * value must never receive the account bearer token.
 */
async function fetchDownload(url: string, signal: AbortSignal): Promise<DownloadFetchResult> {
  const response = await fetch(url, {
    method: "GET",
    redirect: "follow",
    signal: AbortSignal.any([signal, AbortSignal.timeout(DOWNLOAD_TIMEOUT_MS)]),
    headers: {
      Accept: "audio/mpeg,audio/*;q=0.9,*/*;q=0.5",
      "X-Camxora-Client": "desktop",
    },
  });
  const rawLength = response.headers.get("content-length");
  const total = rawLength === null ? Number.NaN : Number(rawLength);
  return {
    status: response.status,
    ok: response.ok,
    totalBytes: Number.isFinite(total) && total > 0 ? total : null,
    body: response.body as unknown as AsyncIterable<Uint8Array> | null,
  };
}

export interface DownloadsIpcOptions {
  getWindow: () => BrowserWindow | null;
}

export function registerDownloadsIpc(options: DownloadsIpcOptions): void {
  if (coordinator) return;
  const getShellWindow = options.getWindow;
  const shellOnly = (senderId: number): boolean => {
    const window = getShellWindow();
    const contents = window?.webContents;
    return Boolean(contents && !contents.isDestroyed() && contents.id === senderId);
  };

  const instance = new DownloadCoordinator({
    fetchPending: async (limit) => {
      const response = await apiRequest({
        method: "GET",
        path: "/music/downloads/pending",
        query: { limit },
      });
      return response.data;
    },
    fetchDownload,
    io: createNodeDownloadIo(),
    resolveRoot: resolveDownloadRoot,
    mapTarget: resolveUserPath,
    reportDownloads: async (items) => {
      const grouped = new Map<
        string,
        {
          task_id: string;
          downloaded_primary?: boolean;
          downloaded_secondary?: boolean;
          output_dir_primary?: string;
          output_dir_secondary?: string;
        }
      >();
      for (const item of items) {
        const entry = grouped.get(item.taskId) ?? { task_id: item.taskId };
        if (item.role === "primary") {
          entry.downloaded_primary = true;
          entry.output_dir_primary = item.outputDir;
        } else {
          entry.downloaded_secondary = true;
          entry.output_dir_secondary = item.outputDir;
        }
        grouped.set(item.taskId, entry);
      }
      await apiRequest({
        method: "POST",
        path: "/music/downloads/sync",
        body: { items: [...grouped.values()] },
      });
    },
    allowLoopbackHttp: () => process.env.CAMXORA_E2E === "1",
    emit: (event) => notify(event),
    logger,
    concurrency: Number(process.env.CAMXORA_DOWNLOAD_CONCURRENCY ?? "") || undefined,
  });
  coordinator = instance;

  let notifyTimer: NodeJS.Timeout | null = null;
  let pendingEvent: { reason: string; key: string | null } | null = null;

  function notify(event: { reason: string; key: string | null }): void {
    pendingEvent = event;
    if (notifyTimer) return;
    notifyTimer = setTimeout(() => {
      notifyTimer = null;
      const payload = pendingEvent;
      pendingEvent = null;
      const window = getShellWindow();
      if (!window || window.webContents.isDestroyed()) return;
      window.webContents.send("downloads:changed", payload);
    }, 150);
  }

  ipcMain.handle("downloads:list", (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      instance.requestPoll();
      return ok(instance.snapshot());
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:start", (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      instance.start();
      return ok(instance.snapshot());
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:stop", (event) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      instance.stop();
      return ok(instance.snapshot());
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:retry", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      const input = keySchema.parse(payload);
      const outcome = instance.retry(input.key);
      if (!outcome.ok) return fail(outcome.error.code, outcome.error.message);
      return ok(instance.snapshot());
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:cancel", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      const input = keySchema.parse(payload);
      const outcome = instance.cancel(input.key);
      if (!outcome.ok) return fail(outcome.error.code, outcome.error.message);
      return ok(instance.snapshot());
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:reveal", (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    try {
      const input = keySchema.parse(payload);
      const item = instance.item(input.key);
      if (!item) return fail("DOWNLOAD_NOT_FOUND", "That download is no longer tracked.");
      if (item.state !== "done" || !item.targetPath) {
        return fail("DOWNLOAD_NOT_READY", "That song has not finished downloading yet.");
      }
      const { root } = resolveDownloadRoot();
      if (!isPathInside(root, item.targetPath)) {
        return fail("DOWNLOAD_TARGET_OUTSIDE", "That file is outside the Suno output folder.");
      }
      if (!fs.existsSync(item.targetPath)) {
        return fail("DOWNLOAD_FILE_MISSING", "The downloaded file is no longer on this computer.");
      }
      shell.showItemInFolder(item.targetPath);
      return ok(true);
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("downloads:recover-row", async (event, payload: unknown) => {
    if (!shellOnly(event.sender.id)) return fail("FORBIDDEN", "Wrong sender for this channel.");
    let input: z.infer<typeof recoverSchema>;
    try {
      input = recoverSchema.parse(payload);
    } catch {
      return fail("INVALID_REQUEST", "The recovery request is not valid.");
    }
    const change = input.mode === "change";
    try {
      const { root } = resolveDownloadRoot();
      const currentRunDir = resolveUserPath(input.currentRunDir || "");
      if (!currentRunDir) return fail("RUN_DIR_MISSING", "This row has no run folder.");
      if (change && !input.runDir) return fail("RUN_DIR_MISSING", "Choose a folder first.");
      const newDir = change
        ? chooseRunFolder({ picked: input.runDir ?? "", currentDir: currentRunDir, root })
        : currentRunDir;
      if (change) {
        if (path.relative(currentRunDir, newDir) === "") {
          return fail("RUN_DIR_SAME", "That is already the folder of this run.");
        }
        if (getPipelineControls()?.isRowBusy(input.batchId, currentRunDir)) {
          return fail(
            "PIPELINE_BUSY",
            "This run is rendering now. Cancel the video render first, then change the folder.",
          );
        }
      }
      assertWritable(newDir);
      const runKey = runKeyFor(newDir, root);

      const plan = await apiRequest({
        method: "POST",
        path: "/music/downloads/batch-redownload-plan",
        body: { batch_id: input.batchId, role: input.role, run_dir: runKey },
      });
      const items = ((plan.data ?? {}) as { items?: RedownloadItem[] }).items ?? [];
      const prepared = await prepareRunFolder({
        currentDir: change ? currentRunDir : "",
        newDir,
        items,
        download: downloadToFile,
      });

      const files = fs.readdirSync(newDir);
      const localMp3Count = files.filter((name) => /\.mp3$/i.test(name)).length;
      if (change && items.length > 0 && localMp3Count === 0) {
        return fail(
          "RUN_DIR_NO_SONGS",
          `The run folder was not changed: no song could be saved in ${newDir}. ${prepared.reason ?? ""}`.trim(),
        );
      }

      if (prepared.readyTaskIds.length > 0) {
        const primary = ["OK", "PRIMARY"].includes(input.role.toUpperCase());
        await apiRequest({
          method: "POST",
          path: "/music/downloads/sync",
          body: {
            items: prepared.readyTaskIds.map((taskId) => ({
              task_id: taskId,
              ...(primary
                ? { downloaded_primary: true, output_dir_primary: runKey }
                : { downloaded_secondary: true, output_dir_secondary: runKey }),
            })),
          },
        });
      }
      const artwork: Record<string, string> = {};
      for (const kind of ["background", "thumbnail"]) {
        for (const ratio of ["16x9", "9x16"]) {
          const found = files.find((name) =>
            new RegExp(`^${kind}[-_]${ratio}\\.(png|jpe?g|webp)$`, "i").test(name),
          );
          if (found) artwork[`${kind}_${ratio}_path`] = found;
        }
      }
      await apiRequest({
        method: "POST",
        path: "/progress/sync-local",
        body: {
          items: [
            {
              batch_id: input.batchId,
              profile_id: input.profileId,
              role: input.role,
              run_dir: runKey,
              persist_batch_run_dir: change,
              local_mp3_count: localMp3Count,
              expected: input.expected ?? localMp3Count,
              ...artwork,
            },
          ],
        },
      });

      let moved = 0;
      let resumed = 0;
      if (change) {
        // From here on every lookup of this run uses the new folder.
        saveRunFolders(
          withMovedRun(getRunFolders(), {
            root,
            currentDir: currentRunDir,
            currentKey: input.currentRunDir,
            newDir,
          }),
        );
        const videos = await moveRunVideos(currentRunDir, newDir);
        moved = videos.size;
        const jobIds = retargetRunJobs(getStore(), {
          externalBatchId: input.batchId,
          currentDir: currentRunDir,
          newDir,
          moved: videos,
        });
        resumed = getPipelineControls()?.resume(jobIds) ?? 0;
      }

      const outcome = {
        copied: prepared.copied,
        downloaded: prepared.downloaded,
        skipped: prepared.skipped,
        failed: prepared.failed,
        moved,
        resumed,
        runDir: newDir,
      };
      logger.info("row recovery finished", {
        batchId: input.batchId,
        mode: input.mode,
        ...outcome,
        ...(prepared.reason ? { reason: prepared.reason } : {}),
      });
      return ok(outcome);
    } catch (error) {
      logger.warn("row recovery failed", {
        batchId: input.batchId,
        mode: input.mode,
        error: error instanceof Error ? error.message : String(error),
      });
      // A folder problem carries a useful message; `toError` would hide it.
      if (error instanceof Error && error.message.startsWith("Camxora cannot write")) {
        return fail("RUN_DIR_NOT_WRITABLE", error.message);
      }
      return toError(error);
    }
  });

  instance.start();
  logger.info("download coordinator started");
}

/** Abort active streams, delete partial files, then stop polling (app quit). */
export function stopDownloadCoordinator(): void {
  coordinator?.dispose();
  coordinator = null;
}

export function getDownloadCoordinator(): DownloadCoordinator | null {
  return coordinator;
}
