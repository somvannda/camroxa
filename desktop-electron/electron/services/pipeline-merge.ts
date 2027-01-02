import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { formatGigabytes } from "../shared/merge-size";
import { ffmpegExecutable } from "./ffmpeg";
import { readableToolError, trackTool } from "./ffmpeg-tools";

export type MergeMode = "copy" | "reencode";

export interface MergePlan {
  inputs: string[];
  output: string;
  listFile: string;
  mode: MergeMode;
  args: string[];
}

export interface MergeResult {
  output: string;
  bytes: number;
  elapsedMs: number;
}

/** Escape a path for ffmpeg's concat demuxer list. */
export function concatListLine(filePath: string): string {
  return `file '${filePath.replace(/'/g, "'\\''")}'`;
}

export function planConcat(inputs: string[], output: string, mode: MergeMode = "copy"): MergePlan {
  if (!inputs.length) throw new Error("Nothing to merge.");
  for (const input of inputs) {
    if (!path.isAbsolute(input)) throw new Error(`Merge input must be absolute: ${input}`);
    if (!fs.existsSync(input)) throw new Error(`Merge input is missing: ${input}`);
  }
  const resolvedOutput = path.resolve(output);
  if (!/\.(mp4|webm)$/i.test(resolvedOutput)) {
    throw new Error("The merged output must be an MP4 or WebM file.");
  }
  if (inputs.some((input) => path.resolve(input) === resolvedOutput)) {
    throw new Error("The merged output cannot overwrite an input.");
  }
  const listFile = `${resolvedOutput}.concat.txt`;
  const encode =
    mode === "copy"
      ? ["-c", "copy"]
      : [
          "-c:v",
          "libx264",
          "-preset",
          "medium",
          "-crf",
          "18",
          "-pix_fmt",
          "yuv420p",
          "-c:a",
          "aac",
          "-b:a",
          "192k",
        ];
  return {
    inputs: inputs.map((input) => path.resolve(input)),
    output: resolvedOutput,
    listFile,
    mode,
    args: [
      "-y",
      "-f",
      "concat",
      "-safe",
      "0",
      "-i",
      listFile,
      ...encode,
      "-movflags",
      "+faststart",
      resolvedOutput,
    ],
  };
}

export function writeConcatList(plan: MergePlan): void {
  fs.mkdirSync(path.dirname(plan.listFile), { recursive: true });
  fs.writeFileSync(plan.listFile, plan.inputs.map(concatListLine).join("\n") + "\n", "utf8");
}

const HOUR_MS = 60 * 60 * 1000;

/** Fail early, with the numbers, instead of after writing until the disk is full. */
export function assertMergeSpace(
  inputs: string[],
  output: string,
  freeBytes: (directory: string) => number = (directory) => {
    const stats = fs.statfsSync(directory);
    return stats.bavail * stats.bsize;
  },
): void {
  let needed = 0;
  let free = Number.POSITIVE_INFINITY;
  try {
    for (const input of inputs) needed += fs.statSync(input).size;
    free = freeBytes(path.dirname(path.resolve(output)));
  } catch {
    return;
  }
  if (free >= needed * 1.02) return;
  throw new Error(
    `Not enough free space on ${path.parse(path.resolve(output)).root} to merge: ${formatGigabytes(needed)} needed, ${formatGigabytes(free)} free.`,
  );
}

/**
 * The file appears under its real name only when it is complete. A merge that
 * fails, times out or is killed can therefore never be mistaken for an album.
 */
export function mergeVideos(
  plan: MergePlan,
  timeoutMs = plan.mode === "reencode" ? 12 * HOUR_MS : 2 * HOUR_MS,
): Promise<MergeResult> {
  writeConcatList(plan);
  const partial = `${plan.output}.merging`;
  const args = [...plan.args.slice(0, -1), "-f", /\.webm$/i.test(plan.output) ? "webm" : "mp4", partial];
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const child = trackTool(spawn(ffmpegExecutable(), args, { windowsHide: true }));
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      cleanup();
      reject(new Error("The merge timed out."));
    }, timeoutMs);
    function cleanup() {
      clearTimeout(timer);
      try {
        fs.rmSync(plan.listFile, { force: true });
      } catch {
        /* best effort */
      }
      try {
        fs.rmSync(partial, { force: true });
      } catch {
        /* best effort */
      }
    }
    child.stderr.on("data", (chunk: Buffer) => {
      stderr += chunk.toString("utf8");
      if (stderr.length > 16_000) stderr = stderr.slice(-16_000);
    });
    child.on("error", (error) => {
      cleanup();
      reject(readableToolError(error));
    });
    child.on("close", (code) => {
      if (code !== 0) {
        cleanup();
        reject(new Error(stderr.trim() || `FFmpeg merge exited with ${code}`));
        return;
      }
      let bytes = 0;
      try {
        bytes = fs.statSync(partial).size;
      } catch {
        cleanup();
        reject(new Error("The merged file was not written."));
        return;
      }
      if (bytes === 0) {
        cleanup();
        reject(new Error("The merged file is empty."));
        return;
      }
      try {
        fs.renameSync(partial, plan.output);
      } catch (error) {
        cleanup();
        reject(new Error(`The merged file could not be saved: ${String(error)}`));
        return;
      }
      cleanup();
      resolve({ output: plan.output, bytes, elapsedMs: Date.now() - started });
    });
  });
}

/** Long-form and reel names follow the pipeline contract. */
export function outputName(stem: string, branch: "long" | "reel"): string {
  const base = stem.replace(/[\\/:*?"<>|]+/g, "-").replace(/\.(mp3|wav|flac|m4a|ogg)$/i, "");
  return branch === "reel" ? `${base}_REEL.mp4` : `${base}.mp4`;
}
