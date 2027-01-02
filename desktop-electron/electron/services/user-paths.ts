/**
 * Electron-aware run path resolver: a run the user moved first, then the
 * configured Suno output folder, then the managed downloads folder.
 */
import { getDevicePreferences } from "./device-settings";
import { getAppPaths } from "./paths";
import { getRunFolders } from "./run-folders";
import { resolveRunPath } from "../shared/run-folders";

export function userDataRoot(): string {
  const configured = getDevicePreferences().sunoOutputDir.trim();
  return configured || getAppPaths().downloads;
}

export function resolveUserPath(value: string): string {
  return resolveRunPath(value, userDataRoot(), getRunFolders());
}
