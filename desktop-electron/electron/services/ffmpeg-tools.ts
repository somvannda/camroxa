import type { ChildProcess } from "node:child_process";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

export type FfmpegTool = "ffmpeg" | "ffprobe";

export const FFMPEG_MISSING_MESSAGE =
  "FFmpeg, the program that reads songs and joins videos, does not start on this computer. " +
  "In Settings → Preferences, clear the FFmpeg path so Camxora uses its own copy. " +
  "If that does not help, install Camxora again and allow it in your antivirus.";

function exeName(name: FfmpegTool): string {
  return process.platform === "win32" ? `${name}.exe` : name;
}

function isFile(filePath: string): boolean {
  try {
    return fs.statSync(filePath).isFile();
  } catch {
    return false;
  }
}

/**
 * The tool behind the "FFmpeg path" setting. People pick the folder, its `bin`
 * folder or another program, so anything that is not really this tool is
 * ignored and the bundled copy is used instead.
 */
export function customTool(configured: string, name: FfmpegTool): string | null {
  const value = configured.trim();
  if (!value || !path.isAbsolute(value)) return null;
  const file = exeName(name);
  const candidates = isFile(value)
    ? [
        ...(name === "ffmpeg" && /^ffmpeg/i.test(path.basename(value)) ? [value] : []),
        path.join(path.dirname(value), file),
      ]
    : [path.join(value, file), path.join(value, "bin", file)];
  return candidates.find(isFile) ?? null;
}

/** A missing program reads as "spawn ffprobe ENOENT"; tell the user what to do. */
export function readableToolError(error: unknown): Error {
  const code = (error as NodeJS.ErrnoException | null)?.code ?? "";
  if (["ENOENT", "EACCES", "EPERM", "UNKNOWN"].includes(code)) {
    return new Error(FFMPEG_MISSING_MESSAGE, { cause: error });
  }
  return error instanceof Error ? error : new Error(String(error));
}

/** Whether a tool starts. A slow first start (antivirus scan) is not a failure. */
export function toolStarts(tool: string, timeoutMs = 15_000): Promise<boolean> {
  return new Promise((resolve) => {
    let child: ChildProcess;
    try {
      child = trackTool(spawn(tool, ["-version"], { windowsHide: true, stdio: "ignore" }));
    } catch {
      resolve(false);
      return;
    }
    const timer = setTimeout(() => {
      child.kill();
      resolve(true);
    }, timeoutMs);
    child.on("error", () => {
      clearTimeout(timer);
      resolve(false);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve(code === 0);
    });
  });
}

const running = new Set<ChildProcess>();

/** Remember a tool process so that it cannot outlive the app. */
export function trackTool<T extends ChildProcess>(child: T): T {
  running.add(child);
  const forget = () => running.delete(child);
  child.once("close", forget);
  child.once("error", forget);
  return child;
}

/** A tool that still runs would lock its .exe and block the next update. */
export function stopTools(): void {
  for (const child of running) child.kill();
  running.clear();
}
