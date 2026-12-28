import type { Automation } from "./types";

/**
 * Audio-impact rows of one item that must follow it to a new analyzer.
 *
 * Rows on the item's previous analyzer follow it. When none is on it (a
 * template whose rows name an analyzer the item itself was never bound to),
 * every row of the item follows, otherwise the choice would have no effect.
 */
export function impactRowsFollowingAnalyzer(
  automations: readonly Automation[],
  nodeId: string,
  previousAnalyzerId: string | null,
): Automation[] {
  const rows = automations.filter(
    (automation) => automation.type === "audioImpact" && automation.nodeId === nodeId,
  );
  const following = rows.filter(
    (automation) => (automation.audioAnalyzer ?? null) === previousAnalyzerId,
  );
  return following.length > 0 ? following : rows;
}

/**
 * True when an opened snapshot should take the length of the loaded song.
 *
 * A marketplace template asks for it with `project.fitToTrack`. Otherwise only
 * a snapshot that never met a song (no audio-impact maximum) and whose items
 * all span the whole composition qualifies: a project with trimmed clips keeps
 * its own timing.
 */
export function shouldFitSnapshotToTrack(snapshot: {
  project: object;
  nodes: readonly object[];
}): boolean {
  const header = snapshot.project as {
    fitToTrack?: unknown;
    audioImpactMax?: unknown;
    duration?: unknown;
  };
  if (header.fitToTrack === true) return true;
  if (Number(header.audioImpactMax) > 0) return false;
  const length = Number(header.duration);
  if (!(length > 0)) return false;
  return snapshot.nodes.every((entry) => {
    const node = entry as { start?: unknown; duration?: unknown };
    return Number(node.start ?? 0) === 0 && Number(node.duration) >= length - 0.05;
  });
}
