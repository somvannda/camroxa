/**
 * "Change run folder": move one run to another folder on this computer.
 *
 * Small files (MP3s and artwork) are copied first and missing songs are
 * downloaded. Only when the new folder is usable and the platform accepted it
 * does the run switch over; the large MP4s follow after that. A failure before
 * the switch leaves the run exactly where it was.
 */
import fs from "node:fs";
import path from "node:path";
import { runKeyOf } from "../shared/run-folders";
import type { Store } from "./database";
import { listQueue, rewriteQueueJob } from "./pipeline-queue";

export interface RedownloadItem {
  task_id: string;
  title?: string | null;
  download_url: string;
  fallback_download_url?: string | null;
  target_path: string;
}

export interface PreparedRunFolder {
  copied: number;
  downloaded: number;
  skipped: number;
  failed: number;
  /** First reason a song could not be fetched. */
  reason: string | null;
  /** Songs that are in the new folder, by platform task id. */
  readyTaskIds: string[];
}

function samePath(left: string, right: string): boolean {
  return path.relative(path.resolve(left), path.resolve(right)) === "";
}

function fileSize(filePath: string): number {
  try {
    const stat = fs.statSync(filePath);
    return stat.isFile() ? stat.size : 0;
  } catch {
    return 0;
  }
}

function depthOf(directory: string): number {
  const resolved = path.resolve(directory);
  return resolved
    .slice(path.parse(resolved).root.length)
    .split(/[\\/]+/)
    .filter(Boolean).length;
}

/**
 * The folder this run will really use.
 *
 * A run owns its folder: regenerating deletes the MP4s in it. So a drive, the
 * Suno folder itself, or a folder that already holds other things gets a
 * subfolder with the run's name instead of being used directly.
 */
export function chooseRunFolder(input: {
  picked: string;
  currentDir: string;
  root: string;
}): string {
  const picked = path.resolve(input.picked);
  const name = path.basename(input.currentDir);
  const key = runKeyOf(input.currentDir).split("\\");
  if (!name || path.basename(picked).toLowerCase() === name.toLowerCase()) return picked;
  if (samePath(picked, input.root) || depthOf(picked) === 0) return path.join(picked, ...key);
  if (depthOf(picked) < 2) return path.join(picked, name);
  let entries: string[] = [];
  try {
    entries = fs.readdirSync(picked);
  } catch {
    return picked;
  }
  return entries.length === 0 ? picked : path.join(picked, name);
}

/** Throws a readable error when the folder cannot be created or written. */
export function assertWritable(directory: string): void {
  const probe = path.join(directory, `.camxora-${process.pid}.tmp`);
  try {
    fs.mkdirSync(directory, { recursive: true });
    fs.writeFileSync(probe, "ok");
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(`Camxora cannot write to ${directory}. ${reason}`);
  } finally {
    fs.rmSync(probe, { force: true });
  }
}

/** Copy what is already on disk, then fetch only the songs that are missing. */
export async function prepareRunFolder(input: {
  currentDir: string;
  newDir: string;
  items: RedownloadItem[];
  download: (url: string, target: string) => Promise<void>;
}): Promise<PreparedRunFolder> {
  const { currentDir, newDir } = input;
  const result: PreparedRunFolder = {
    copied: 0,
    downloaded: 0,
    skipped: 0,
    failed: 0,
    reason: null,
    readyTaskIds: [],
  };

  let entries: fs.Dirent[] = [];
  try {
    entries = currentDir ? fs.readdirSync(currentDir, { withFileTypes: true }) : [];
  } catch {
    // The old drive may be gone; every song is downloaded below.
  }
  for (const entry of entries) {
    if (!entry.isFile() || /\.(mp4|tmp|part.*)$/i.test(entry.name)) continue;
    const source = path.join(currentDir, entry.name);
    const target = path.join(newDir, entry.name);
    const size = fileSize(source);
    if (size === 0 || fileSize(target) === size) continue;
    try {
      await fs.promises.copyFile(source, target);
      if (/\.mp3$/i.test(entry.name)) result.copied += 1;
    } catch {
      // A song that cannot be read is downloaded below.
      fs.rmSync(target, { force: true });
    }
  }

  for (const item of input.items) {
    const target = path.join(newDir, path.win32.basename(item.target_path));
    if (fileSize(target) > 0) {
      result.skipped += 1;
      result.readyTaskIds.push(item.task_id);
      continue;
    }
    let saved = false;
    for (const url of [item.download_url, item.fallback_download_url]) {
      if (!url || saved) continue;
      try {
        await input.download(url, target);
        saved = true;
      } catch (error) {
        result.reason ??= error instanceof Error ? error.message : String(error);
      }
    }
    if (saved) {
      result.downloaded += 1;
      result.readyTaskIds.push(item.task_id);
    } else {
      result.failed += 1;
    }
  }
  return result;
}

/** Move finished videos. One that cannot be moved stays usable where it is. */
export async function moveRunVideos(
  currentDir: string,
  newDir: string,
): Promise<Map<string, string>> {
  const moved = new Map<string, string>();
  let names: string[] = [];
  try {
    names = fs.readdirSync(currentDir).filter((name) => /\.mp4$/i.test(name));
  } catch {
    return moved;
  }
  for (const name of names) {
    const source = path.join(currentDir, name);
    const target = path.join(newDir, name);
    if (fs.existsSync(target)) continue;
    try {
      await fs.promises.rename(source, target);
      moved.set(path.resolve(source), target);
      continue;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EXDEV") continue;
    }
    const partial = `${target}.part`;
    try {
      // Another drive: copy, check the size, and only then remove the original.
      await fs.promises.copyFile(source, partial);
      if (fileSize(partial) !== fileSize(source)) throw new Error("incomplete copy");
      await fs.promises.rename(partial, target);
      moved.set(path.resolve(source), target);
      await fs.promises.rm(source, { force: true });
    } catch {
      fs.rmSync(partial, { force: true });
    }
  }
  return moved;
}

/** Point the local render queue at the new folder. Returns the changed rows. */
export function retargetRunJobs(
  store: Store,
  input: {
    externalBatchId: string;
    currentDir: string;
    newDir: string;
    moved: Map<string, string>;
  },
): string[] {
  const prefix = `${input.externalBatchId}:`;
  const shift = (filePath: string): string => {
    if (!filePath || !samePath(path.dirname(filePath), input.currentDir)) return filePath;
    const next = path.join(input.newDir, path.basename(filePath));
    return fileSize(next) > 0 ? next : filePath;
  };
  const output = (filePath: string | null): string | null =>
    filePath ? (input.moved.get(path.resolve(filePath)) ?? filePath) : filePath;
  const changed: string[] = [];
  for (const job of listQueue(store)) {
    if (!job.batchId.startsWith(prefix) || !samePath(job.outputDir, input.currentDir)) continue;
    rewriteQueueJob(store, job.id, {
      audioPath: shift(job.audioPath),
      backgroundPath: shift(job.backgroundPath),
      logoPath: shift(job.logoPath),
      outputDir: input.newDir,
      output: output(job.output),
    });
    changed.push(job.id);
  }
  for (const batch of store.listBatches()) {
    if (!batch.batchId.startsWith(prefix) || !samePath(batch.outputDir, input.currentDir)) continue;
    store.upsertBatch({
      ...batch,
      outputDir: input.newDir,
      mergedOutput: output(batch.mergedOutput),
      updatedAt: Date.now(),
    });
  }
  return changed;
}
