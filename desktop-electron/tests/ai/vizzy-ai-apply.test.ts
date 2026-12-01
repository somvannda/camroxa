import { beforeEach, describe, expect, it } from "vitest";
import { NodeKind } from "../../vizzy/src/domain/types";
import {
  AiBuildSession,
  readStageCommands,
} from "../../vizzy/src/ai/apply";
import type { EditorMutationCommand } from "../../vizzy/src/ai/command-types";
import { createFakeHost, type FakeHost } from "./vizzy-ai-fixtures";

let host: FakeHost;

beforeEach(() => {
  host = createFakeHost();
});

describe("streamed stage commands", () => {
  it("accepts command-shaped entries and drops noise", () => {
    const parsed = readStageCommands("project", [
      { op: "project.update", patch: { background: "#101020" } },
      "nope",
      { id: "missing-op" },
      { op: "layer.create", name: "Neon" },
    ]);
    expect(parsed).not.toBeNull();
    expect(parsed?.stageId).toBe("project");
    expect(parsed?.commands).toHaveLength(2);
    expect(parsed?.commands[0].op).toBe("project.update");
  });

  it("rejects a missing stage id or command list", () => {
    expect(readStageCommands(undefined, [])).toBeNull();
    expect(readStageCommands("project", undefined)).toBeNull();
    expect(readStageCommands("", [])).toBeNull();
  });

  it("groups every streamed stage into one undo entry", () => {
    const session = new AiBuildSession({ host, label: "AI build" });
    const project = session.applyStage("project", [
      { op: "project.update", patch: { background: "#101020" } },
    ]);
    expect(project.ok).toBe(true);

    const layers = session.applyStage("layers", [
      { id: "layer", op: "layer.create", ref: "layer", name: "Neon" },
    ]);
    expect(layers.ok).toBe(true);
    expect(host.project.layers).toHaveLength(1);
    expect(host.history.labels()).toHaveLength(0);

    const finished = session.complete();
    expect(finished).toEqual({ canUndo: true, stages: 2 });
    expect(host.history.labels()).toHaveLength(1);

    host.history.undo();
    expect(host.project.background).toBe("#000000");
    expect(host.project.layers).toHaveLength(0);

    host.history.redo();
    expect(host.project.background).toBe("#101020");
    expect(host.project.layers).toHaveLength(1);
  });

  it("rolls back applied stages when a later stage fails", () => {
    const session = new AiBuildSession({ host });
    session.applyStage("layers", [
      { id: "layer", op: "layer.create", ref: "layer", name: "Neon" },
    ]);
    expect(host.project.layers).toHaveLength(1);

    const broken = session.applyStage("nodes", [
      {
        op: "node.create",
        kind: "not-a-native-kind",
        name: "Broken",
      } as unknown as EditorMutationCommand,
    ]);
    expect(broken.ok).toBe(false);
    expect(broken.message).toBeTruthy();
    expect(session.active).toBe(false);
    expect(host.project.layers).toHaveLength(0);
    expect(host.history.labels()).toHaveLength(0);

    const late = session.applyStage("late", [
      { op: "project.update", patch: { background: "#ffffff" } },
    ]);
    expect(late.ok).toBe(false);
    expect(host.project.background).toBe("#000000");
  });

  it("resolves refs created by an earlier stage", () => {
    const session = new AiBuildSession({ host });
    const first = session.applyStage("layers", [
      { id: "layer-1", op: "layer.create", ref: "layer-a", name: "Stage A" },
    ]);
    expect(first.ok).toBe(true);

    const second = session.applyStage("nodes", [
      {
        id: "node-1",
        op: "node.create",
        ref: "node-a",
        kind: NodeKind.Effects,
        name: "Spectrum",
        layerId: "layer-a",
      },
    ]);
    expect(second.ok).toBe(true);
    expect(host.project.layers[0].nodeIds).toHaveLength(1);
    expect(session.resolvedRefs["layer-a"]).toBe(host.project.layers[0].id);
    expect(session.resolvedRefs["node-a"]).toBe(host.project.nodes[0].id);
  });

  it("reports no undo entry for an empty build", () => {
    const session = new AiBuildSession({ host });
    const finished = session.complete();
    expect(finished.canUndo).toBe(false);
    expect(finished.stages).toBe(0);
    expect(host.history.labels()).toHaveLength(0);
  });
});
