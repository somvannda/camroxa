/**
 * Album mix step: strongest opening first, matched loudness, clean joins.
 *
 * Picture is always stream-copied, so this costs seconds instead of a full
 * re-encode. That is also why joins are short fades and not overlapping
 * crossfades: an overlap would shorten the audio against the copied picture.
 *
 * Every measurement is best effort. When a file cannot be measured the caller
 * falls back to the plain merge, so a mix problem never costs an album.
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { ffmpegExecutable, probe } from "./ffmpeg";
import type { MergePlan } from "./pipeline-merge";

const OPENING_SEC = 15;
const MAX_GAIN_DB = 6;
const PEAK_CEILING = 0.891; // -1 dBFS
const JOIN_FADE_IN_SEC = 0.03;
const JOIN_FADE_OUT_SEC = 0.35;

export interface TrackMeasurement {
  durationSec: number;
  /** Integrated loudness, LUFS. */
  loudness: number;
  /** Mean level below 120 Hz in the first seconds, dB. */
  openingBass: number;
}

export interface MixTrack {
  title: string;
  startSec: number;
  durationSec: number;
}

/** Bass in the opening relative to the song's own loudness, so a merely loud file cannot win. */
export function openingScore(track: TrackMeasurement): number {
  return track.openingBass - track.loudness;
}

/** Moves the strongest opening to the front; everything else keeps album order. */
export function strongestFirst(tracks: TrackMeasurement[]): number[] {
  const order = tracks.map((_, index) => index);
  if (tracks.length < 2) return order;
  let best = 0;
  for (let index = 1; index < tracks.length; index += 1) {
    // Half a dB is not an audible difference; keep the album order on a near tie.
    if (openingScore(tracks[index]) > openingScore(tracks[best]) + 0.5) best = index;
  }
  return [best, ...order.filter((index) => index !== best)];
}

/** Gain towards the album median, so the album keeps its own overall level. */
export function matchingGains(tracks: TrackMeasurement[]): number[] {
  if (!tracks.length) return [];
  const sorted = tracks.map((track) => track.loudness).sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  const median =
    sorted.length % 2 === 1 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  return tracks.map((track) => {
    const gain = Math.max(-MAX_GAIN_DB, Math.min(MAX_GAIN_DB, median - track.loudness));
    return Math.round(gain * 100) / 100;
  });
}

export function parseIntegratedLoudness(stderr: string): number | null {
  const matches = [...stderr.matchAll(/\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS/g)];
  const value = Number(matches.at(-1)?.[1]);
  // -70 LUFS is the meter's floor: the file is silent.
  return Number.isFinite(value) && value > -69 ? value : null;
}

export function parseMeanVolume(stderr: string): number | null {
  const value = Number(/mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB/.exec(stderr)?.[1]);
  return Number.isFinite(value) ? value : null;
}

function measureWithFfmpeg(args: string[]): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(ffmpegExecutable(), ["-hide_banner", "-nostats", ...args], {
      windowsHide: true,
    });
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error("The audio measurement timed out."));
    }, 180_000);
    child.stderr.on("data", (chunk: Buffer) => {
      stderr += chunk.toString("utf8");
      if (stderr.length > 64_000) stderr = stderr.slice(-64_000);
    });
    child.on("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      if (code === 0) resolve(stderr);
      else reject(new Error(stderr.trim().slice(-400) || `FFmpeg exited with ${code}`));
    });
  });
}

export async function measureTrack(filePath: string): Promise<TrackMeasurement> {
  const media = await probe(filePath);
  if (!media.durationSec || !media.audioCodec) {
    throw new Error(`No measurable audio in ${path.basename(filePath)}`);
  }
  const whole = await measureWithFfmpeg([
    "-i", filePath, "-map", "0:a:0", "-af", "ebur128=framelog=verbose", "-f", "null", "-",
  ]);
  const opening = await measureWithFfmpeg([
    "-t", String(OPENING_SEC), "-i", filePath, "-map", "0:a:0",
    "-af", "lowpass=f=120,volumedetect", "-f", "null", "-",
  ]);
  const loudness = parseIntegratedLoudness(whole);
  const openingBass = parseMeanVolume(opening);
  if (loudness === null || openingBass === null) {
    throw new Error(`Could not measure ${path.basename(filePath)}`);
  }
  return { durationSec: media.durationSec, loudness, openingBass };
}

const seconds = (value: number): string => value.toFixed(3);

/** One FFmpeg command: copied picture from the concat list, rebuilt audio. */
export function planMix(
  inputs: string[],
  tracks: TrackMeasurement[],
  output: string,
): MergePlan {
  if (inputs.length !== tracks.length || inputs.length < 2) {
    throw new Error("A mix needs at least two measured tracks.");
  }
  const resolvedOutput = path.resolve(output);
  const listFile = `${resolvedOutput}.concat.txt`;
  const gains = matchingGains(tracks);
  const chains = tracks.map((track, index) => {
    const filters = [
      "aresample=48000",
      "aformat=sample_fmts=fltp:channel_layouts=stereo",
      `volume=${gains[index]}dB`,
    ];
    if (index > 0) filters.push(`afade=t=in:st=0:d=${JOIN_FADE_IN_SEC}`);
    if (index < tracks.length - 1) {
      const start = Math.max(0, track.durationSec - JOIN_FADE_OUT_SEC);
      filters.push(`afade=t=out:st=${seconds(start)}:d=${JOIN_FADE_OUT_SEC}`);
    }
    // Pad then cut to the container length: the picture of the next song starts
    // there, so any other length would drift a little more with every song.
    filters.push("apad", `atrim=end=${seconds(track.durationSec)}`, "asetpts=PTS-STARTPTS");
    // Input 0 is the concat list.
    return `[${index + 1}:a:0]${filters.join(",")}[a${index}]`;
  });
  const joined =
    tracks.map((_, index) => `[a${index}]`).join("") +
    `concat=n=${tracks.length}:v=0:a=1,alimiter=limit=${PEAK_CEILING}:level=false[mix]`;
  return {
    inputs: inputs.map((input) => path.resolve(input)),
    output: resolvedOutput,
    listFile,
    mode: "copy",
    args: [
      "-y",
      "-f", "concat", "-safe", "0", "-i", listFile,
      ...inputs.flatMap((input) => ["-i", path.resolve(input)]),
      "-filter_complex", [...chains, joined].join(";"),
      "-map", "0:v:0", "-map", "[mix]",
      "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
      "-movflags", "+faststart",
      resolvedOutput,
    ],
  };
}

export function mixTracks(titles: string[], durations: number[]): MixTrack[] {
  let startSec = 0;
  return durations.map((durationSec, index) => {
    const track = { title: titles[index] ?? "", startSec, durationSec };
    startSec += durationSec;
    return track;
  });
}

// ---------------------------------------------------------------------------
// Track list beside the merged file (chapters and {length} for the upload)
// ---------------------------------------------------------------------------

export function trackListPath(mergedFile: string): string {
  return `${mergedFile}.tracks.json`;
}

export function writeTrackList(mergedFile: string, tracks: MixTrack[]): void {
  fs.writeFileSync(trackListPath(mergedFile), JSON.stringify({ version: 1, tracks }, null, 2), "utf8");
}

export function readTrackList(mergedFile: string): MixTrack[] {
  try {
    const parsed = JSON.parse(fs.readFileSync(trackListPath(mergedFile), "utf8")) as {
      tracks?: unknown;
    };
    if (!Array.isArray(parsed.tracks)) return [];
    const tracks = parsed.tracks.map((item) => {
      const record = (item ?? {}) as Record<string, unknown>;
      return {
        title: String(record.title ?? "").trim(),
        startSec: Number(record.startSec),
        durationSec: Number(record.durationSec),
      };
    });
    const valid = tracks.every(
      (track) => track.title && Number.isFinite(track.startSec) && track.durationSec > 0,
    );
    return valid ? tracks : [];
  } catch {
    // No list: an older merge, or a file made outside Camxora.
    return [];
  }
}

export function removeTrackList(mergedFile: string): void {
  try {
    fs.rmSync(trackListPath(mergedFile), { force: true });
  } catch {
    // Best effort, like the merged file itself.
  }
}
