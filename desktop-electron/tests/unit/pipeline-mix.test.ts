import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { ffmpegExecutable, probe } from "../../electron/services/ffmpeg";
import { mergeVideos } from "../../electron/services/pipeline-merge";
import {
  matchingGains,
  measureTrack,
  mixTracks,
  parseIntegratedLoudness,
  planMix,
  readTrackList,
  strongestFirst,
  trackListPath,
  writeTrackList,
  type TrackMeasurement,
} from "../../electron/services/pipeline-mix";

const track = (loudness: number, openingBass: number, durationSec = 60) => ({
  durationSec,
  loudness,
  openingBass,
});

describe("mix planning", () => {
  it("moves only the strongest opening and keeps the rest in album order", () => {
    expect(strongestFirst([track(-10, -30), track(-10, -28), track(-10, -14)])).toEqual([2, 0, 1]);
  });

  it("does not let a merely louder file win, and keeps the order on a near tie", () => {
    // Same balance, 6 dB louder.
    expect(strongestFirst([track(-14, -20), track(-8, -14)])).toEqual([0, 1]);
    expect(strongestFirst([track(-10, -20), track(-10, -19.7)])).toEqual([0, 1]);
  });

  it("matches to the album median with a bounded gain", () => {
    expect(matchingGains([track(-10, 0), track(-12, 0), track(-30, 0)])).toEqual([-2, 0, 6]);
  });

  it("reads the summary loudness and rejects silence", () => {
    expect(parseIntegratedLoudness("I: -20.0 LUFS\n Summary:\n  I:  -9.4 LUFS")).toBe(-9.4);
    expect(parseIntegratedLoudness("I: -70.0 LUFS")).toBeNull();
    expect(parseIntegratedLoudness("nothing")).toBeNull();
  });

  it("refuses a damaged or missing track list", () => {
    const file = path.join(os.tmpdir(), `camxora-list-${process.pid}.mp4`);
    expect(readTrackList(file)).toEqual([]);
    fs.writeFileSync(trackListPath(file), '{"tracks":[{"title":"","startSec":0,"durationSec":5}]}');
    expect(readTrackList(file)).toEqual([]);
    writeTrackList(file, mixTracks(["A", "B"], [10, 20]));
    expect(readTrackList(file)).toEqual([
      { title: "A", startSec: 0, durationSec: 10 },
      { title: "B", startSec: 10, durationSec: 20 },
    ]);
    fs.rmSync(trackListPath(file), { force: true });
  });
});

const hasFfmpeg = spawnSync(ffmpegExecutable(), ["-version"], { windowsHide: true }).status === 0;
const root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-mix-"));
afterAll(() => fs.rmSync(root, { recursive: true, force: true }));

function clip(name: string, tone: number, volume: string, seconds: number): string {
  const file = path.join(root, name);
  const made = spawnSync(
    ffmpegExecutable(),
    [
      "-y", "-v", "error",
      "-f", "lavfi", "-i", `color=c=red:s=160x90:d=${seconds}:r=30`,
      "-f", "lavfi", "-i", `sine=frequency=${tone}:duration=${seconds}`,
      "-af", `volume=${volume}`,
      "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", file,
    ],
    { windowsHide: true, encoding: "utf8" },
  );
  if (made.status !== 0) throw new Error(made.stderr);
  return file;
}

describe.skipIf(!hasFfmpeg)("real ffmpeg mix", () => {
  it("starts on the bass, evens the level and stays in sync", async () => {
    const files = [
      clip("quiet's lead.mp4", 1500, "-6dB", 4),
      clip("mid.mp4", 1500, "0dB", 5),
      clip("bass.mp4", 60, "6dB", 6),
    ];
    const measured: TrackMeasurement[] = [];
    for (const file of files) measured.push(await measureTrack(file));
    const order = strongestFirst(measured);
    expect(order[0]).toBe(2);

    const output = path.join(root, "album.mp4");
    const ordered = order.map((index) => files[index]);
    const tracks = order.map((index) => measured[index]);
    await mergeVideos(planMix(ordered, tracks, output));

    const total = tracks.reduce((sum, item) => sum + item.durationSec, 0);
    const merged = await probe(output);
    expect(merged.videoCodec).toBe("h264");
    expect(merged.audioCodec).toBe("aac");
    expect(Math.abs(merged.durationSec - total)).toBeLessThan(0.15);

    // The two 1500 Hz clips were 6 dB apart; compare them inside the album.
    const level = (start: number) => {
      const run = spawnSync(
        ffmpegExecutable(),
        ["-hide_banner", "-ss", String(start), "-t", "2", "-i", output, "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
        { windowsHide: true, encoding: "utf8" },
      );
      return Number(/mean_volume:\s*(-?[\d.]+)/.exec(run.stderr)?.[1]);
    };
    const first = tracks[0].durationSec;
    expect(Math.abs(level(first + 1) - level(first + tracks[1].durationSec + 1))).toBeLessThan(1);
  }, 60_000);

  it("fails on a file without audio so the caller can use the plain merge", async () => {
    const silent = path.join(root, "noaudio.mp4");
    spawnSync(ffmpegExecutable(), ["-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:d=1", "-pix_fmt", "yuv420p", silent]);
    await expect(measureTrack(silent)).rejects.toThrow(/No measurable audio/);
  }, 30_000);
});
