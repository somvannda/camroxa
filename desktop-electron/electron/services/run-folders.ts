/** Device storage for moved run folders (see `shared/run-folders.ts`). */
import { isPathInside } from "./media-utils";
import { getStore } from "./store";
import type { Store } from "./database";
import type { RunFolderMap } from "../shared/run-folders";

const RUN_FOLDERS_KEY = "device.runFolders";

export function getRunFolders(store?: Store): RunFolderMap {
  try {
    const value: unknown = JSON.parse((store ?? getStore()).getMeta(RUN_FOLDERS_KEY) ?? "{}");
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    return Object.fromEntries(
      Object.entries(value).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string" && entry[1] !== "",
      ),
    );
  } catch {
    return {};
  }
}

export function saveRunFolders(folders: RunFolderMap, store?: Store): void {
  (store ?? getStore()).setMeta(RUN_FOLDERS_KEY, JSON.stringify(folders));
}

/** True for a file inside a run folder the user moved out of the Suno folder. */
export function isInMovedRunFolder(target: string, store?: Store): boolean {
  return Object.values(getRunFolders(store)).some((root) => isPathInside(root, target));
}
