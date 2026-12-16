/**
 * Reel highlight clip preparation.
 *
 * Decodes the run audio, chooses the best window for the configured reel
 * duration and extracts a short PCM WAV excerpt that the Vizzy render host
 * loads as the reel's audio track. The temporary WAV is removed after render.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { decodeAudioMonoPcm, extractAudioClip } from "./ffmpeg";
import {
  HIGHLIGHT_SAMPLE_RATE,
  selectHighlightWindow,
} from "./audio-highlight";
import { logger } from "./logger";

export interface ReelClip {
  audioPath: string;
  clipStartSec: number;
  clipDurationSec: number;
  score: number;
  confidence: number;
  reason: string;
  cleanup: () => void;
}

export interface PrepareReelClipInput {
  audioPath: string;
  audioDurationSec: number;
  /** 0 means full song. */
  requestedDurationSec: number;
}

/**
 * Returns null when the whole song should be rendered (full-song setting,
 * requested length >= song length, or unusable duration).
 */
interface CachedHighlight {
  signature: string;
  startSec: number;
  score: number;
  confidence: number;
  reason: string;
}

const highlightCache = new Map<string, CachedHighlight>();
const HIGHLIGHT_CACHE_LIMIT = 64;

function fileSignature(filePath: string): string | null {
  try {
    const stat = fs.statSync(filePath);
    return `${Math.round(stat.size)}:${Math.round(stat.mtimeMs)}`;
  } catch {
    return null;
  }
}

function cacheHighlight(filePath: string, request: number, entry: CachedHighlight): void {
  if (highlightCache.size >= HIGHLIGHT_CACHE_LIMIT) {
    const oldest = highlightCache.keys().next().value;
    if (oldest) highlightCache.delete(oldest);
  }
  highlightCache.set(`${path.resolve(filePath)}|${request}`, entry);
}

export async function prepareReelClip(input: PrepareReelClipInput): Promise<ReelClip | null> {
  const requested = Math.round(Number(input.requestedDurationSec) || 0);
  const total = Number(input.audioDurationSec) || 0;
  if (requested <= 0 || total <= 0 || requested >= total - 0.05) return null;

  const clipDurationSec = Math.min(requested, total);
  let startSec = 0;
  let score = 0;
  let confidence = 0;
  let reason = "fallback";
  const cacheKey = `${path.resolve(input.audioPath)}|${clipDurationSec}`;
  const signature = fileSignature(input.audioPath);
  const cached = signature ? highlightCache.get(cacheKey) : undefined;
  if (cached && cached.signature === signature) {
    startSec = cached.startSec;
    score = cached.score;
    confidence = cached.confidence;
    reason = cached.reason;
  } else {
    try {
      const samples = await decodeAudioMonoPcm(input.audioPath, HIGHLIGHT_SAMPLE_RATE);
      const highlight = selectHighlightWindow(samples, HIGHLIGHT_SAMPLE_RATE, {
        durationSec: clipDurationSec,
      });
      startSec = highlight.startSec;
      score = highlight.score;
      confidence = highlight.confidence;
      reason = highlight.reason;
      if (signature) {
        cacheHighlight(input.audioPath, clipDurationSec, {
          signature,
          startSec,
          score,
          confidence,
          reason,
        });
      }
    } catch (error) {
      logger.warn("reel highlight analysis failed; using the start of the song", {
        file: path.basename(input.audioPath),
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  const maxStart = Math.max(0, total - clipDurationSec);
  startSec = Math.max(0, Math.min(maxStart, Number.isFinite(startSec) ? startSec : 0));

  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-reel-"));
  const clipPath = path.join(tempDir, "reel-clip.wav");
  const cleanup = (): void => {
    try {
      fs.rmSync(tempDir, { recursive: true, force: true });
    } catch {
      // A locked temp file is harmless; Windows cleans it up later.
    }
  };

  try {
    try {
      await extractAudioClip(input.audioPath, clipPath, startSec, clipDurationSec);
    } catch (error) {
      if (startSec <= 0) throw error;
      logger.warn("reel clip extraction failed at highlight; retrying from 0", {
        file: path.basename(input.audioPath),
        startSec,
        error: error instanceof Error ? error.message : String(error),
      });
      startSec = 0;
      reason = "fallback";
      await extractAudioClip(input.audioPath, clipPath, 0, clipDurationSec);
    }
  } catch (error) {
    cleanup();
    logger.warn("reel clip extraction failed; rendering the original audio from the start", {
      file: path.basename(input.audioPath),
      error: error instanceof Error ? error.message : String(error),
    });
    return null;
  }

  return {
    audioPath: clipPath,
    clipStartSec: startSec,
    clipDurationSec,
    score,
    confidence,
    reason,
    cleanup,
  };
}
