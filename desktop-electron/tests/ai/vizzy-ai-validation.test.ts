import { beforeEach, describe, expect, it } from "vitest";
import {
  validateCommandBatch,
  validateComposition,
} from "../../vizzy/src/ai/validate";
import type { CommandBatch } from "../../vizzy/src/ai/command-types";
import type { EffectInstance } from "../../vizzy/src/domain/effects";
import { createFakeHost, type FakeHost } from "./vizzy-ai-fixtures";

let host: FakeHost;
let counter = 0;

function batch(commands: CommandBatch["commands"]): CommandBatch {
  counter += 1;
  return {
    v: 1,
    groupId: `validate-${counter}`,
    transactionId: `validate-tx-${counter}`,
    label: "Validation batch",
    registryVersion: "test-registry",
    commands,
  };
}

beforeEach(() => {
  host = createFakeHost();
  counter = 0;
});

describe("AI command preflight", () => {
  it("rejects unknown effect parameters and out-of-range values", () => {
    const report = validateCommandBatch(
      batch([
        {
          op: "effect.create",
          type: "invert",
          targets: ["global"],
          params: { strength: 2 },
        },
      ]),
      host,
    );
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "EFFECT_PARAM_RANGE")).toBe(true);
  });

  it("requires a formula for math automations", () => {
    const report = validateCommandBatch(
      batch([
        {
          op: "automation.create",
          type: "math",
          target: { kind: "node", nodeId: host.project.nodes[0]?.id ?? "missing", propertyId: "transform.x" },
        },
      ]),
      host,
    );
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "FORMULA_REQUIRED")).toBe(true);
  });

  it("rejects unstable asset URLs", () => {
    const report = validateCommandBatch(
      batch([
        {
          op: "asset.import",
          name: "Unstable",
          kind: "image",
          url: "camxora-media://local/session-token",
        },
      ]),
      host,
    );
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "ASSET_URL_UNSTABLE")).toBe(true);
  });

  it("rejects a missing automation target", () => {
    const report = validateCommandBatch(
      batch([
        {
          op: "automation.create",
          type: "property",
          target: { kind: "node", nodeId: "missing", propertyId: "transform.x" },
        },
      ]),
      host,
    );
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "REF_NOT_FOUND")).toBe(true);
  });
});

describe("AI composition validation", () => {
  it("flags duplicate ids and missing references", () => {
    host.project.layers.push(
      {
        id: "layer_same",
        name: "A",
        nodeIds: ["missing_node"],
        enabled: true,
        renderToBuffer: false,
      },
      {
        id: "layer_same",
        name: "B",
        nodeIds: [],
        enabled: true,
        renderToBuffer: false,
      },
    );
    host.project.assets.push({
      id: "asset_bad",
      name: "Bad",
      kind: "image",
      url: "camxora-media://local/session",
      width: 0,
      height: 0,
    });
    const report = validateComposition(host);
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "DUPLICATE_ID")).toBe(true);
    expect(report.issues.some((entry) => entry.code === "LAYER_NODE_MISSING")).toBe(true);
    expect(report.issues.some((entry) => entry.code === "ASSET_URL_UNSTABLE")).toBe(true);
  });

  it("flags effects that target a missing layer", () => {
    const effect = {
      id: "effect_bad",
      type: "invert",
      name: "Invert",
      targets: ["missing_layer"],
      enabled: true,
      time: null,
      ignoreTimeSpan: true,
      params: { strength: 1 },
      orderByTarget: {},
    } as EffectInstance;
    host.project.effects.push(effect);
    const report = validateComposition(host);
    expect(report.ok).toBe(false);
    expect(report.issues.some((entry) => entry.code === "EFFECT_TARGET_MISSING")).toBe(
      true,
    );
  });

  it("warns when an audio-impact row has no loaded-track normaliser", () => {
    host.project.analyzers[0].users.push("node_missing");
    host.project.automations.push({
      id: "automation_audio",
      type: "audioImpact",
      nodeId: "",
      propertyId: "",
      connections: {},
      keyframes: [],
      impact: {
        min: 0,
        max: 1,
        sensitivity: 1,
        smoothing: 0.5,
        floor: 0,
        ceiling: 0,
        cumulative: false,
      },
    });
    const report = validateComposition(host);
    expect(report.issues.some((entry) => entry.code === "IMPACT_NO_AUDIO")).toBe(true);
    expect(report.issues.some((entry) => entry.code === "ANALYZER_USER_MISSING")).toBe(
      true,
    );
  });
});
