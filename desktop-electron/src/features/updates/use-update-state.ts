import { useEffect, useState } from "react";
import type { UpdateState } from "../../../electron/shared/types";

/**
 * Live installer state from the main process. The bridge is optional so the
 * window still renders in a plain browser (and in older shells).
 */
export function useUpdateState(): UpdateState | null {
  const [state, setState] = useState<UpdateState | null>(null);

  useEffect(() => {
    const bridge = window.camxora?.updates;
    if (!bridge) return;
    let alive = true;
    void bridge.state().then((result) => {
      if (!alive) return;
      if (result.ok) setState(result.data);
    });
    const unsubscribe = bridge.onChange((next) => {
      if (alive) setState(next);
    });
    return () => {
      alive = false;
      unsubscribe();
    };
  }, []);

  return state;
}

export function updateProgressText(state: UpdateState | null): string | null {
  if (!state) return null;
  const total = state.total > 0 ? state.total : 0;
  if (state.phase === "downloading" && total > 0) {
    return `${state.percent}% · ${formatBytes(state.transferred)} of ${formatBytes(total)}`;
  }
  if (state.phase === "downloading") return `${state.percent}%`;
  return null;
}

export function formatBytes(bytes: number): string {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return "0 MB";
  const mb = value / (1024 * 1024);
  return mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb.toFixed(1)} MB`;
}
