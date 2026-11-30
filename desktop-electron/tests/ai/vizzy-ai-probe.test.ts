import { afterEach, describe, expect, it } from "vitest";
import { probeRender } from "../../vizzy/src/ai/probe";

type RafGlobal = {
  requestAnimationFrame?: (callback: (time: number) => void) => number;
  cancelAnimationFrame?: (id: number) => void;
};

afterEach(() => {
  delete (globalThis as RafGlobal).requestAnimationFrame;
});

describe("AI render probe", () => {
  it("measures frame pacing without touching the project", async () => {
    let now = performance.now();
    (globalThis as RafGlobal).requestAnimationFrame = (callback) => {
      now += 16.5;
      queueMicrotask(() => callback(now));
      return 1;
    };

    const result = await probeRender(8, 33);
    expect(result).not.toBeNull();
    expect(result?.frames).toBe(8);
    expect(result?.averageMs).toBeGreaterThan(10);
    expect(result?.fps).toBeGreaterThan(30);
    expect(result?.slow).toBe(false);
  });

  it("flags a slow preview against the threshold", async () => {
    let now = performance.now();
    (globalThis as RafGlobal).requestAnimationFrame = (callback) => {
      now += 50;
      queueMicrotask(() => callback(now));
      return 1;
    };

    const result = await probeRender(6, 33);
    expect(result?.slow).toBe(true);
    expect(result?.p95Ms).toBeGreaterThan(33);
    expect(result?.thresholdMs).toBe(33);
  });

  it("returns null when requestAnimationFrame is unavailable", async () => {
    delete (globalThis as RafGlobal).requestAnimationFrame;
    expect(await probeRender()).toBeNull();
  });
});
