import { beforeEach, describe, expect, it } from "vitest";
import { NodeKind } from "../../vizzy/src/domain/types";
import { executeCommandBatch } from "../../vizzy/src/ai/commands";
import type {
  CommandBatch,
  EditorMutationCommand,
} from "../../vizzy/src/ai/command-types";
import { createFakeHost, type FakeHost } from "./vizzy-ai-fixtures";

const PNG =
  "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII=";

let host: FakeHost;
let counter = 0;

function batch(
  commands: EditorMutationCommand[],
  extra: Partial<CommandBatch> = {},
): CommandBatch {
  counter += 1;
  return {
    v: 1,
    groupId: `group-${counter}`,
    transactionId: `tx-${counter}`,
    label: "Unit batch",
    registryVersion: "test-registry",
    commands,
    ...extra,
  };
}

beforeEach(() => {
  host = createFakeHost();
  counter = 0;
});

describe("AI command execution", () => {
  it("dry-runs without mutating", () => {
    const result = executeCommandBatch(
      batch(
        [
          { id: "layer", op: "layer.create", ref: "layer", name: "Dry Layer" },
          {
            id: "node",
            op: "node.create",
            ref: "node",
            kind: NodeKind.Effects,
            name: "Dry Spectrum",
            layerId: "layer",
          },
        ],
        { dryRun: true },
      ),
      host,
    );
    expect(result.ok).toBe(true);
    expect(result.applied).toEqual([]);
    expect(result.validation?.ok).toBe(true);
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
  });

  it("commits project updates as one undo group", () => {
    const result = executeCommandBatch(
      batch([{ op: "project.update", patch: { background: "#101020" } }]),
      host,
    );
    expect(result.ok).toBe(true);
    expect(host.project.background).toBe("#101020");
    expect(host.history.labels()).toHaveLength(1);
    host.history.undo();
    expect(host.project.background).toBe("#000000");
    host.history.redo();
    expect(host.project.background).toBe("#101020");
  });

  it("creates and undoes effects", () => {
    const result = executeCommandBatch(
      batch([
        {
          id: "effect",
          op: "effect.create",
          type: "invert",
          targets: ["global"],
          params: { strength: 0.5 },
        },
      ]),
      host,
    );
    expect(result.ok).toBe(true);
    expect(host.project.effects).toHaveLength(1);
    host.history.undo();
    expect(host.project.effects).toHaveLength(0);
    host.history.redo();
    expect(host.project.effects).toHaveLength(1);
  });

  it("rejects stale revisions before mutation", () => {
    const result = executeCommandBatch(
      batch([{ op: "project.update", patch: { background: "#101020" } }], {
        expectedRevision: "old-revision",
      }),
      host,
    );
    expect(result.ok).toBe(false);
    expect(result.error?.code).toBe("VALIDATION_FAILED");
    expect(host.project.background).toBe("#000000");
  });

  it("rejects duplicate refs before mutation", () => {
    const result = executeCommandBatch(
      batch([
        { op: "layer.create", ref: "same", name: "One" },
        { op: "layer.create", ref: "same", name: "Two" },
      ]),
      host,
    );
    expect(result.ok).toBe(false);
    expect(result.validation?.issues.some((entry) => entry.code === "DUPLICATE_REF")).toBe(
      true,
    );
    expect(host.project.layers).toHaveLength(0);
  });

  it("imports an asset and binds it to an Image node", () => {
    const result = executeCommandBatch(
      batch([
        { op: "layer.create", ref: "layer", name: "Asset Layer" },
        {
          op: "asset.import",
          ref: "asset",
          name: "Unit Image",
          kind: "image",
          url: PNG,
          width: 1,
          height: 1,
        },
        {
          op: "node.create",
          ref: "node",
          kind: NodeKind.Media,
          name: "Unit Image Node",
          layerId: "layer",
          assetId: "asset",
        },
      ]),
      host,
    );
    expect(result.ok).toBe(true);
    expect(result.idMap.asset).toBeTruthy();
    expect(result.idMap.node).toBeTruthy();
    const node = host.project.nodes.find((entry) => entry.id === result.idMap.node) as
      | { assetId?: string | null }
      | undefined;
    expect(node?.assetId).toBe(result.idMap.asset);
    expect(host.project.assets).toHaveLength(1);
    host.history.undo();
    expect(host.project.assets).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
    expect(host.project.layers).toHaveLength(0);
  });

  it("rolls back when post-validation finds a new broken target", () => {
    const result = executeCommandBatch(
      batch([
        { op: "layer.create", ref: "layer", name: "Temporary" },
        {
          op: "effect.create",
          ref: "effect",
          type: "invert",
          targets: ["layer"],
        },
        { op: "layer.delete", layerId: "layer", deleteItems: true },
      ]),
      host,
    );
    expect(result.ok).toBe(false);
    expect(result.error?.code).toBe("COMPOSITION_INVALID");
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.effects).toHaveLength(0);
  });

  it("imports a stable /ai-assets URL and refreshes the media panel", () => {
    let refreshes = 0;
    const originalRefresh = host.refreshAssets;
    host.refreshAssets = () => {
      refreshes += 1;
      originalRefresh();
    };
    const result = executeCommandBatch(
      batch([
        {
          op: "asset.import",
          ref: "generated",
          name: "Hero car",
          kind: "image",
          url: "/ai-assets/session/asset-1.png",
          width: 1024,
          height: 576,
          source: "generated",
        },
      ]),
      host,
    );
    expect(result.ok).toBe(true);
    expect(host.project.assets).toHaveLength(1);
    expect(host.project.assets[0].url).toBe("/ai-assets/session/asset-1.png");
    expect(refreshes).toBeGreaterThan(0);

    const delivered = refreshes;
    host.history.undo();
    expect(host.project.assets).toHaveLength(0);
    expect(refreshes).toBeGreaterThan(delivered);
  });

  it("removes an imported asset and restores it on undo", () => {
    const imported = executeCommandBatch(
      batch([
        {
          op: "asset.import",
          ref: "generated",
          name: "Backdrop",
          kind: "image",
          url: "/ai-assets/session/asset-2.png",
        },
      ]),
      host,
    );
    expect(imported.ok).toBe(true);
    const assetId = imported.idMap.generated;
    expect(host.assets.record(assetId)).toBeTruthy();

    const removed = executeCommandBatch(
      batch([{ op: "asset.remove", assetId }]),
      host,
    );
    expect(removed.ok).toBe(true);
    expect(host.project.assets).toHaveLength(0);

    host.history.undo();
    expect(host.project.assets).toHaveLength(1);
    expect(host.project.assets[0].id).toBe(assetId);
  });
});
