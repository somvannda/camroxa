import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  customTool,
  FFMPEG_MISSING_MESSAGE,
  readableToolError,
  stopTools,
  toolStarts,
  trackTool,
} from "../../electron/services/ffmpeg-tools";

const exe = (name: string) => (process.platform === "win32" ? `${name}.exe` : name);

describe("ffmpeg tools", () => {
  let root = "";
  const add = (...parts: string[]) => {
    const file = path.join(root, ...parts);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, "x");
    return file;
  };

  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-tools-"));
  });
  afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

  it("accepts the program, its folder or the folder above bin", () => {
    const ffmpeg = add("bin", exe("ffmpeg"));
    const ffprobe = add("bin", exe("ffprobe"));
    for (const chosen of [ffmpeg, path.join(root, "bin"), root, ffprobe]) {
      expect(customTool(chosen, "ffmpeg")).toBe(ffmpeg);
      expect(customTool(chosen, "ffprobe")).toBe(ffprobe);
    }
  });

  it("falls back when the path is empty, gone or another program", () => {
    expect(customTool("", "ffmpeg")).toBeNull();
    expect(customTool("ffmpeg", "ffmpeg")).toBeNull();
    expect(customTool(path.join(root, "gone", exe("ffmpeg")), "ffmpeg")).toBeNull();
    expect(customTool(add("other", exe("player")), "ffmpeg")).toBeNull();
    expect(customTool(add("alone", exe("ffmpeg")), "ffprobe")).toBeNull();
  });

  it("says whether a tool starts", async () => {
    expect(await toolStarts(path.join(root, exe("ffprobe")))).toBe(false);
    expect(await toolStarts(add(exe("ffprobe")))).toBe(false);
  });

  it("explains a missing program and keeps other errors", async () => {
    const error = await new Promise((resolve) => {
      spawn(path.join(root, exe("ffprobe"))).on("error", resolve);
    });
    expect(readableToolError(error).message).toBe(FFMPEG_MISSING_MESSAGE);
    expect(readableToolError(new Error("bad data")).message).toBe("bad data");
  });

  it("stops tools that still run", async () => {
    const child = trackTool(spawn(process.execPath, ["-e", "setTimeout(() => {}, 60000)"]));
    const closed = new Promise((resolve) => child.once("close", resolve));
    stopTools();
    await closed;
    expect(child.exitCode === null ? child.signalCode : child.exitCode).not.toBe(0);
  });
});
