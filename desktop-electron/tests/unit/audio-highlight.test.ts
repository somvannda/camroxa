import { describe, expect, it } from "vitest";
import {
  selectHighlightWindow,
  HIGHLIGHT_SAMPLE_RATE,
} from "../../electron/services/audio-highlight";

const SAMPLE_RATE = 8000;

function addTone(
  buffer: Float32Array,
  startSec: number,
  endSec: number,
  amplitude: number,
  frequency: number,
  pulsed = false,
): void {
  const from = Math.max(0, Math.floor(startSec * SAMPLE_RATE));
  const to = Math.min(buffer.length, Math.floor(endSec * SAMPLE_RATE));
  for (let i = from; i < to; i += 1) {
    const t = i / SAMPLE_RATE;
    const beat = pulsed ? 0.55 + 0.45 * Math.sin(2 * Math.PI * 2 * t) ** 2 : 1;
    buffer[i] += amplitude * beat * Math.sin(2 * Math.PI * frequency * t);
  }
}

function makeSong(durationSec = 50): Float32Array {
  const buffer = new Float32Array(Math.floor(durationSec * SAMPLE_RATE));
  // Quiet intro/outro.
  addTone(buffer, 0, 8, 0.03, 220);
  addTone(buffer, 48, 50, 0.03, 220);
  // Verse 1.
  addTone(buffer, 8, 18, 0.22, 330);
  // Chorus 1 (loud, pulsed).
  addTone(buffer, 18, 28, 0.9, 660, true);
  addTone(buffer, 18, 28, 0.25, 132, true);
  // Verse 2.
  addTone(buffer, 28, 38, 0.22, 330);
  // Chorus 2 (same loud repeated section).
  addTone(buffer, 38, 48, 0.9, 660, true);
  addTone(buffer, 38, 48, 0.25, 132, true);
  return buffer;
}

describe("reel highlight selection", () => {
  it("picks a loud repeated chorus window for a 10s reel", () => {
    const song = makeSong();
    const result = selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 10 });
    expect(result.durationSec).toBe(10);
    expect(result.startSec).toBeGreaterThanOrEqual(12);
    expect(result.startSec).toBeLessThanOrEqual(39);
    // The selected window must overlap a loud chorus region substantially.
    const firstChorusOverlap = Math.max(
      0,
      Math.min(result.startSec + 10, 28) - Math.max(result.startSec, 18),
    );
    const secondChorusOverlap = Math.max(
      0,
      Math.min(result.startSec + 10, 48) - Math.max(result.startSec, 38),
    );
    expect(Math.max(firstChorusOverlap, secondChorusOverlap)).toBeGreaterThanOrEqual(7);
    expect(result.reason).toMatch(/chorus|high-energy/);
    expect(result.confidence).toBeGreaterThan(0);
  });

  it("uses full song when duration is 0 or covers the whole track", () => {
    const song = makeSong(12);
    expect(selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 0 })).toMatchObject({
      startSec: 0,
      durationSec: 12,
      reason: "full song",
    });
    expect(selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 30 })).toMatchObject({
      startSec: 0,
      durationSec: 12,
      reason: "full song",
    });
  });

  it("shortens to the song length when the request is longer", () => {
    const song = makeSong(15);
    const result = selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 30 });
    expect(result.startSec).toBe(0);
    expect(result.durationSec).toBe(15);
  });

  it("is deterministic for the same audio", () => {
    const song = makeSong();
    const first = selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 30 });
    const second = selectHighlightWindow(song, SAMPLE_RATE, { durationSec: 30 });
    expect(second).toEqual(first);
    expect(first.startSec).toBeGreaterThanOrEqual(0);
    expect(first.startSec + first.durationSec).toBeLessThanOrEqual(50.01);
  });

  it("returns a fallback for empty audio", () => {
    const result = selectHighlightWindow(new Float32Array(0), SAMPLE_RATE, {
      durationSec: 30,
    });
    expect(result).toMatchObject({ startSec: 0, durationSec: 0, reason: "empty audio" });
  });

  it("exports the analysis sample rate used by the decoder", () => {
    expect(HIGHLIGHT_SAMPLE_RATE).toBe(16000);
  });
});
