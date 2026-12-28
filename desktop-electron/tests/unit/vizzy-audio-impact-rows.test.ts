import { describe, expect, it } from "vitest";
import {
  impactRowsFollowingAnalyzer,
  shouldFitSnapshotToTrack,
} from "../../vizzy/src/domain/audio-impact-rows";
import { collectBindingOptions } from "../../electron/services/pipeline-templates";
import type { Automation } from "../../vizzy/src/domain/types";

const row = (id: string, nodeId: string, audioAnalyzer: string, type = "audioImpact") =>
  ({ id, nodeId, audioAnalyzer, type, connections: {}, keyframes: [] }) as unknown as Automation;

describe("changing an item's analyzer", () => {
  const rows = [
    row("zoom", "logo", "drums"),
    row("light", "logo", "bass"),
    row("other", "background", "drums"),
    row("drift", "logo", "drums", "formula"),
  ];

  it("moves the rows that were on the previous analyzer", () => {
    expect(impactRowsFollowingAnalyzer(rows, "logo", "drums").map((r) => r.id)).toEqual(["zoom"]);
  });

  it("moves every row of the item when none is on its previous analyzer", () => {
    expect(impactRowsFollowingAnalyzer(rows, "logo", null).map((r) => r.id)).toEqual([
      "zoom",
      "light",
    ]);
  });
});

describe("opening a snapshot while a song is loaded", () => {
  const full = [{ start: 0, duration: 12 }];

  it("fits a template and a project that never met a song", () => {
    expect(
      shouldFitSnapshotToTrack({
        project: { fitToTrack: true, audioImpactMax: 1200, duration: 12 },
        nodes: full,
      }),
    ).toBe(true);
    expect(
      shouldFitSnapshotToTrack({ project: { audioImpactMax: 0, duration: 12 }, nodes: full }),
    ).toBe(true);
  });

  it("keeps the timing of a saved project", () => {
    expect(
      shouldFitSnapshotToTrack({ project: { audioImpactMax: 900, duration: 12 }, nodes: full }),
    ).toBe(false);
    expect(
      shouldFitSnapshotToTrack({
        project: { audioImpactMax: 0, duration: 12 },
        nodes: [...full, { start: 3, duration: 2 }],
      }),
    ).toBe(false);
  });
});

describe("template logo choices", () => {
  it("offers a circular spectrum named Logo, not other spectrums", () => {
    const snapshot = {
      nodes: [
        { id: "a", kind: "effects", name: "Logo", props: {} },
        { id: "b", kind: "effects", name: "Main ring", props: {} },
        { id: "c", kind: "logo", name: "Mark", props: {} },
      ],
    } as unknown as Parameters<typeof collectBindingOptions>[0];
    expect(collectBindingOptions(snapshot).logo.map((option) => option.nodeId)).toEqual(["a", "c"]);
  });
});
