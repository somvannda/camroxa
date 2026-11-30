import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { executeCommandBatch } from "../../vizzy/src/ai/commands";
import type { CommandBatch } from "../../vizzy/src/ai/command-types";
import {
  buildSemanticSnapshot,
  readSelection,
} from "../../vizzy/src/ai/semantic";
import { NodeKind } from "../../vizzy/src/domain/types";
import { createFakeHost, type FakeHost } from "./vizzy-ai-fixtures";

const PNG =
  "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII=";

let host: FakeHost;
let counter = 0;

function batch(commands: CommandBatch["commands"]): CommandBatch {
  counter += 1;
  return {
    v: 1,
    groupId: `semantic-${counter}`,
    transactionId: `semantic-tx-${counter}`,
    label: "Semantic seed",
    registryVersion: "test-registry",
    commands,
  };
}

beforeEach(() => {
  host = createFakeHost();
  counter = 0;
});

afterEach(() => {
  delete (globalThis as { __camxoraAiSelection?: () => unknown })
    .__camxoraAiSelection;
});

function seed() {
  return executeCommandBatch(
    batch([
      { op: "layer.create", ref: "layer", name: "Hero layer" },
      {
        op: "asset.import",
        ref: "asset",
        name: "Hero car",
        kind: "image",
        url: PNG,
        width: 1024,
        height: 576,
      },
      {
        op: "node.create",
        ref: "node",
        kind: NodeKind.Media,
        name: "Hero car",
        layerId: "layer",
        assetId: "asset",
        mapping: { "behaviour.scale": 80, "transform.x": 12 },
      },
      {
        op: "effect.create",
        ref: "effect",
        type: "invert",
        targets: ["layer"],
        params: { strength: 0.5 },
      },
      {
        op: "analyzer.create",
        ref: "analyzer",
        name: "AI Bass",
        settings: { frequencyRange: [20, 250] },
        bind: ["node"],
      },
      {
        op: "automation.create",
        ref: "automation",
        type: "property",
        name: "Slide in",
        target: { kind: "node", nodeId: "node", propertyId: "transform.x" },
        keyframes: [
          { t: 0, value: -100, easing: "easeOutCubic" },
          { t: 1, value: 12, easing: "linear" },
        ],
      },
    ]),
    host,
  );
}

describe("semantic AI snapshot", () => {
  it("summarises the composition without asset bytes or URLs", () => {
    const result = seed();
    expect(result.ok).toBe(true);
    const snapshot = buildSemanticSnapshot(host, {
      selection: { nodeId: result.idMap.node, layerId: result.idMap.layer },
      audio: { loaded: true, name: "track.wav", duration: 180, impactMax: 900 },
      registryVersion: "editor:1:test",
    });
    const json = JSON.stringify(snapshot);

    expect(json).not.toContain("data:");
    expect(json).not.toContain("base64");
    expect(snapshot.schemaVersion).toBe(1);
    expect((snapshot.project as { width: number }).width).toBe(1920);

    const layers = snapshot.layers as Array<{ id: string; nodeIds: string[] }>;
    expect(layers[0].id).toBe(result.idMap.layer);
    expect(layers[0].nodeIds).toHaveLength(1);

    const nodes = snapshot.nodes as Array<Record<string, unknown>>;
    expect(nodes[0]).toMatchObject({
      id: result.idMap.node,
      kind: NodeKind.Media,
      name: "Hero car",
      layerId: result.idMap.layer,
      assetId: result.idMap.asset,
      assetName: "Hero car",
    });
    expect(
      (nodes[0].properties as Record<string, unknown>)["transform.x"],
    ).toBe(12);

    const assets = snapshot.assets as Array<Record<string, unknown>>;
    expect(assets[0]).toMatchObject({
      id: result.idMap.asset,
      name: "Hero car",
      urlKind: "embedded",
    });
    expect(assets[0]).not.toHaveProperty("url");

    const effects = snapshot.effects as Array<Record<string, unknown>>;
    expect(effects[0]).toMatchObject({ type: "invert", enabled: true });
    expect((effects[0].params as Record<string, unknown>).strength).toBe(0.5);

    const automations = snapshot.automations as Array<
      Record<string, unknown>
    >;
    expect(automations[0]).toMatchObject({
      type: "property",
      name: "Slide in",
      keyframes: 2,
    });
    expect(automations[0].target).toMatchObject({
      nodeId: result.idMap.node,
      propertyId: "transform.x",
    });

    expect(snapshot.selection).toEqual({
      nodeId: result.idMap.node,
      layerId: result.idMap.layer,
      nodeName: "",
      layerName: "",
    });
    expect(snapshot.audio).toMatchObject({ loaded: true, name: "track.wav" });
    expect(snapshot.registryVersion).toBe("editor:1:test");
  });

  it("never embeds long asset URLs for any scheme", () => {
    seed();
    const snapshot = buildSemanticSnapshot(host, {});
    const serialized = JSON.stringify(snapshot);
    expect(serialized).not.toMatch(/https?:\/\//);
    expect(serialized).not.toContain("/ai-assets/");
    expect(serialized).not.toContain("/media/");
  });

  it("falls back to no selection when the editor does not expose one", () => {
    expect(readSelection()).toEqual({
      nodeId: null,
      layerId: null,
      nodeName: "",
      layerName: "",
    });
    (globalThis as { __camxoraAiSelection?: () => unknown }).__camxoraAiSelection =
      () => ({ nodeId: "node-a", layerId: "layer-a", nodeName: "Hero", layerName: "Base" });
    expect(readSelection()).toEqual({
      nodeId: "node-a",
      layerId: "layer-a",
      nodeName: "Hero",
      layerName: "Base",
    });
  });
});
