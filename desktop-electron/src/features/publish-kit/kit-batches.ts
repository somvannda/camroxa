import type { PublishKit } from "../../../electron/shared/types";

export interface KitBatch {
  runId: string;
  kits: PublishKit[];
}

/** One entry per generation batch, newest first, primary channel (`OK`) leading. */
export function groupByBatch(kits: PublishKit[]): KitBatch[] {
  const batches = new Map<string, PublishKit[]>();
  for (const kit of kits) batches.set(kit.runId, [...(batches.get(kit.runId) ?? []), kit]);
  return [...batches].map(([runId, items]) => ({
    runId,
    kits: items.sort(
      (left, right) => Number(right.role.toUpperCase() === "OK") - Number(left.role.toUpperCase() === "OK"),
    ),
  }));
}

/** `3:05`, or `1:02:09` past an hour. */
export function clock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const rest = `${String(Math.floor((total % 3600) / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  return total >= 3600 ? `${Math.floor(total / 3600)}:${rest}` : rest.replace(/^0/, "");
}
