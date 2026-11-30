/**
 * Optional render probe for AI performance budgets.
 *
 * Measures the live editor's frame pacing over a short window. It never touches
 * renderer internals or the project, so it is safe to run before a build.
 */
export interface RenderProbeResult {
  frames: number;
  averageMs: number;
  p95Ms: number;
  fps: number;
  slow: boolean;
  thresholdMs: number;
}

export const DEFAULT_PROBE_FRAMES = 24;
export const DEFAULT_SLOW_FRAME_MS = 33;

export async function probeRender(
  frames: number = DEFAULT_PROBE_FRAMES,
  thresholdMs: number = DEFAULT_SLOW_FRAME_MS,
): Promise<RenderProbeResult | null> {
  if (
    typeof requestAnimationFrame !== "function" ||
    typeof performance === "undefined"
  ) {
    return null;
  }
  const count = Math.max(4, Math.min(120, Math.round(frames)));
  const deltas: number[] = [];
  await new Promise<void>((resolve) => {
    let last = performance.now();
    const tick = (now: number): void => {
      const delta = now - last;
      last = now;
      if (Number.isFinite(delta) && delta > 0) {
        deltas.push(Math.min(delta, 1000));
      }
      if (deltas.length >= count) {
        resolve();
        return;
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  if (deltas.length === 0) return null;
  const total = deltas.reduce((sum, value) => sum + value, 0);
  const averageMs = total / deltas.length;
  const sorted = [...deltas].sort((a, b) => a - b);
  const p95 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))];
  return {
    frames: deltas.length,
    averageMs: Math.round(averageMs * 100) / 100,
    p95Ms: Math.round(p95 * 100) / 100,
    fps: averageMs > 0 ? Math.round((1000 / averageMs) * 10) / 10 : 0,
    slow: averageMs > thresholdMs,
    thresholdMs,
  };
}
