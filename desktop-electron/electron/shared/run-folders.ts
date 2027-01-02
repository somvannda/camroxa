/**
 * Where a run's files live on this computer.
 *
 * The platform stores only a portable `channel\run` key, never a drive path.
 * That key normally resolves under the Suno output folder. When the user moves
 * a run somewhere else ("Change run folder"), the real folder is remembered
 * here, on this computer, and every lookup of that key goes through this map.
 */
import path from "node:path";
import { resolveUnderBase } from "./user-paths";

/** Lower-cased `channel\run` key → absolute folder. */
export type RunFolderMap = Record<string, string>;

function segmentsOf(value: string): string[] {
  return value
    .replace(/^[a-zA-Z]:/, "")
    .split(/[\\/]+/)
    .filter((part) => part && part !== ".");
}

function sameDir(left: string, right: string): boolean {
  return path.relative(path.resolve(left), path.resolve(right)) === "";
}

/** The key the platform keeps for a folder: its last two names. */
export function runKeyOf(directory: string): string {
  return segmentsOf(String(directory ?? "")).slice(-2).join("\\");
}

function mapKey(key: string): string {
  return segmentsOf(key).slice(0, 2).join("\\").toLowerCase();
}

/**
 * Resolve a run path. Works for a portable key, for a file below it, and for an
 * absolute path below the Suno folder that belongs to a moved run.
 */
export function resolveRunPath(value: string, base: string, folders: RunFolderMap): string {
  const raw = String(value ?? "").trim();
  if (!raw) return raw;
  const root = String(base ?? "").trim();
  let relative = raw;
  if (path.isAbsolute(raw)) {
    if (!root) return path.normalize(raw);
    relative = path.relative(path.resolve(root), path.resolve(raw));
    if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) {
      return path.normalize(raw);
    }
  }
  const parts = segmentsOf(relative);
  const moved =
    parts.length >= 2 && !parts.includes("..") ? folders[mapKey(relative)] : undefined;
  if (moved) return path.join(moved, ...parts.slice(2));
  return resolveUnderBase(raw, root);
}

/** Remember that the run in `currentDir` now lives in `newDir`. */
export function withMovedRun(
  folders: RunFolderMap,
  input: { root: string; currentDir: string; currentKey?: string; newDir: string },
): RunFolderMap {
  const newDir = path.resolve(input.newDir);
  const next: RunFolderMap = {};
  for (const [key, directory] of Object.entries(folders)) {
    // A run that moves twice keeps its older keys pointing at the newest folder.
    next[key] =
      input.currentDir && sameDir(directory, input.currentDir) ? newDir : directory;
  }
  const keys = [runKeyOf(newDir)];
  if (input.currentKey) keys.push(input.currentKey);
  if (input.currentDir) keys.push(runKeyOf(input.currentDir));
  for (const key of keys) {
    if (segmentsOf(key).length >= 2) next[mapKey(key)] = newDir;
  }
  for (const [key, directory] of Object.entries(next)) {
    // No entry is needed for a folder the key already resolves to.
    if (input.root && sameDir(path.resolve(input.root, ...key.split("\\")), directory)) {
      delete next[key];
      continue;
    }
    // Windows paths are case-insensitive; the key is stored lower-cased.
    const natural = path.resolve(input.root || ".", ...key.split("\\")).toLowerCase();
    if (input.root && natural === path.resolve(directory).toLowerCase()) delete next[key];
  }
  return next;
}
