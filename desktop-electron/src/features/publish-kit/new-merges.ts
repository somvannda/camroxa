import type { PipelineSnapshot } from "../../../electron/shared/types";

/**
 * Finds 16:9 albums merged since the last look. `seen` maps a batch to the merge
 * it last had; the first look only records what is already there, so opening the
 * app does not announce old albums.
 */
export function newMerges(
  seen: Map<string, string> | null,
  batches: PipelineSnapshot["batches"],
): { seen: Map<string, string>; fresh: string[] } {
  const next = new Map<string, string>();
  const fresh: string[] = [];
  for (const batch of batches) {
    if (!batch.mergedOutput || batch.status !== "done" || batch.batchId.split(":")[1] !== "long") {
      continue;
    }
    // Not the time: a finished run touches its batches once more after the merge.
    // A repeated merge leaves "done" while it works, so it is noticed again.
    next.set(batch.batchId, batch.mergedOutput);
    if (seen && seen.get(batch.batchId) !== batch.mergedOutput) fresh.push(batch.batchId);
  }
  return { seen: next, fresh };
}
