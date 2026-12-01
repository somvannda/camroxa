import fs from "node:fs";
import { fileURLToPath } from "node:url";
import { beforeEach, describe, expect, it } from "vitest";
import { AiBuildSession } from "../../vizzy/src/ai/apply";
import { executeCommandBatch } from "../../vizzy/src/ai/commands";
import type {
  CommandBatch,
  EditorMutationCommand,
} from "../../vizzy/src/ai/command-types";
import type { AnyNode } from "../../vizzy/src/domain/nodes";
import { sampleAutomation } from "../../vizzy/src/domain/project";
import { createFakeHost, type FakeHost } from "./vizzy-ai-fixtures";

interface StageFixture {
  id: string;
  commands: EditorMutationCommand[];
}

interface ScenarioFixture {
  registryVersion: string;
  stages: StageFixture[];
}

function loadScenario(name: string): ScenarioFixture {
  const path = fileURLToPath(
    new URL(
      `../../../platform_api/tests/fixtures/ai_studio/${name}.stages.json`,
      import.meta.url,
    ),
  );
  return JSON.parse(fs.readFileSync(path, "utf8")) as ScenarioFixture;
}

function controllerValue(node: AnyNode, id: string): unknown {
  const controller = node
    .createControllerSetups()
    .controllers.find((entry) => entry.id === id);
  if (!controller) throw new Error(`Node has no controller ${id}`);
  return controller.read();
}

function applyScenario(host: FakeHost, fixture: ScenarioFixture) {
  const session = new AiBuildSession({
    host,
    registryVersion: host.registryVersion(),
  });
  for (const stage of fixture.stages) {
    const result = session.applyStage(stage.id, stage.commands);
    expect(result.ok, `${stage.id}: ${result.message ?? ""}`).toBe(true);
  }
  return { session, finished: session.complete() };
}

let host: FakeHost;

beforeEach(() => {
  host = createFakeHost();
});

describe("scenario 1 - basic visualizer", () => {
  it("applies background, title and circle spectrum as one undoable build", () => {
    const fixture = loadScenario("scenario-basic");
    const { session, finished } = applyScenario(host, fixture);

    expect(finished.canUndo).toBe(true);
    expect(finished.stages).toBe(fixture.stages.length);
    expect(host.project.layers.map((layer) => layer.name)).toEqual([
      "Backdrop",
      "Artist name",
      "Bass ring",
    ]);
    expect(host.project.nodes.map((node) => node.kind)).toEqual([
      "media",
      "skia-text",
      "effects",
    ]);
    expect(host.project.layers.map((layer) => layer.nodeIds.length)).toEqual([1, 1, 1]);

    const spectrum = host.project.nodes.find((node) => node.name === "Bass ring");
    expect(spectrum).toBeTruthy();
    expect(controllerValue(spectrum as AnyNode, "behaviour.type")).toBe("Circle");
    expect(spectrum?.objectMapping.get("behaviour.bands")).toBe(64);
    expect(spectrum?.objectMapping.get("channel.circleSize")).toBe(50);
    expect(spectrum?.objectMapping.get("transform.y")).toBe(50);

    const title = host.project.nodes.find((node) => node.name === "Artist name");
    expect(title?.objectMapping.get("transform.scaleY")).toBe(14);
    expect(title?.objectMapping.get("transform.y")).toBe(-290);

    expect(host.project.analyzers).toHaveLength(5);
    expect(host.project.automations).toHaveLength(3);
    expect(host.project.effects).toHaveLength(0);

    const automation = host.project.automations[0];
    expect(automation.type).toBe("audioImpact");
    expect(automation.nodeId).toBe(spectrum?.id);
    expect(automation.propertyId).toBe("behaviour.scale");
    expect(automation.impact?.max).toBe(112);
    const bass = host.project.analyzers.find((entry) => entry.name === "AI Bass");
    expect(automation.audioAnalyzer).toBe(bass?.id);
    expect(bass?.frequencyRange).toEqual([20, 250]);

    expect(session.resolvedRefs["spectrum-node"]).toBe(spectrum?.id);
    expect(host.history.labels()).toHaveLength(1);

    host.history.undo();
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
    expect(host.project.analyzers).toHaveLength(1);
    expect(host.project.automations).toHaveLength(0);
    expect(host.project.background).toBe("#000000");

    host.history.redo();
    expect(host.project.layers).toHaveLength(3);
    expect(host.project.background).toBe("#05070d");
  });
});

describe("scenario 2 - complex EDM", () => {
  it("applies layered visuals, effects and audio automations", () => {
    const fixture = loadScenario("scenario-edm");
    const { finished } = applyScenario(host, fixture);

    expect(finished.canUndo).toBe(true);
    expect(host.project.layers.map((layer) => layer.name)).toEqual([
      "City",
      "Hero",
      "Sparks",
      "Track title",
      "Main bars",
    ]);
    expect(host.project.nodes.map((node) => node.kind)).toEqual([
      "media",
      "media",
      "particles",
      "skia-text",
      "effects",
    ]);
    expect(host.project.effects.map((effect) => effect.type)).toEqual([
      "bloom",
      "glitch",
    ]);
    expect(host.project.effects.every((effect) => effect.targets.includes("global"))).toBe(
      true,
    );

    const spectrum = host.project.nodes.find((node) => node.name === "Main bars");
    expect(controllerValue(spectrum as AnyNode, "behaviour.type")).toBe("Bars");
    expect(controllerValue(spectrum as AnyNode, "behaviour.mirror")).toBe(true);
    expect(spectrum?.objectMapping.get("behaviour.bands")).toBe(128);
    expect(spectrum?.objectMapping.get("transform.width")).toBe(84);
    expect(spectrum?.objectMapping.get("transform.height")).toBe(16);

    const sparks = host.project.nodes.find((node) => node.name === "Sparks");
    expect(sparks?.objectMapping.get("behaviour.opacity")).toBe(100);

    expect(host.project.analyzers.map((entry) => entry.name)).toEqual([
      "Default",
      "AI Bass",
      "AI Mid",
      "AI Treble",
      "AI Overall",
    ]);
    const overall = host.project.analyzers.find(
      (entry) => entry.name === "AI Overall",
    );
    expect(overall?.frequencyRange).toEqual([20, 16000]);
    expect(overall?.sampleOutCount).toBe(32);

    const bass = host.project.analyzers.find((entry) => entry.name === "AI Bass");
    expect(bass?.users).toContain(spectrum?.id);
    expect(host.project.automations).toHaveLength(3);
    expect(host.project.automations[0].nodeId).toBe(spectrum?.id);
    const shimmer = host.project.automations.find(
      (automation) => automation.name === "Treble shimmer",
    );
    expect(shimmer?.propertyId).toBe("behaviour.feather");
    expect(shimmer?.impact?.max).toBe(24);
    const fade = host.project.automations.find(
      (automation) => automation.name === "Intro fade",
    );
    expect(fade?.type).toBe("property");
    expect(fade?.propertyId).toBe("behaviour.opacity");
    expect(fade?.keyframes).toHaveLength(2);
    expect(fade?.keyframes[1].value).toBe(100);
    if (fade) {
      expect(sampleAutomation(fade, 0)).toBe(0);
      const midway = sampleAutomation(fade, 0.35) ?? 0;
      expect(midway).toBeGreaterThan(50);
      expect(sampleAutomation(fade, 1)).toBe(100);
    }

    host.history.undo();
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
    expect(host.project.effects).toHaveLength(0);
    expect(host.project.automations).toHaveLength(0);
    expect(host.project.analyzers).toHaveLength(1);
  });

  it("rolls back every stage when a late stage is rejected", () => {
    const fixture = loadScenario("scenario-edm");
    const session = new AiBuildSession({
      host,
      registryVersion: host.registryVersion(),
    });
    for (const stage of fixture.stages.slice(0, 3)) {
      const result = session.applyStage(stage.id, stage.commands);
      expect(result.ok).toBe(true);
    }
    expect(host.project.layers.length).toBeGreaterThan(0);

    const broken = session.applyStage("broken", [
      {
        op: "node.create",
        kind: "not-a-native-kind",
        name: "Broken",
      } as unknown as EditorMutationCommand,
    ]);
    expect(broken.ok).toBe(false);
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
    expect(host.project.analyzers).toHaveLength(1);
    expect(host.history.labels()).toHaveLength(0);
  });
});

describe("scenario 3 - conversational edit", () => {
  function seedHost(): void {
    const batch: CommandBatch = {
      v: 1,
      groupId: "conversation-seed",
      transactionId: "conversation-seed",
      label: "Seed",
      registryVersion: host.registryVersion(),
      commands: [
        { op: "layer.create", ref: "backdrop", name: "Backdrop" },
        { op: "layer.create", ref: "hero", name: "Hero" },
        { op: "layer.create", ref: "spectrum", name: "Bass ring" },
        {
          op: "node.create",
          ref: "backdrop-node",
          kind: "media",
          name: "Backdrop",
          layerId: "backdrop",
          props: { "channel.fitToScreen": true },
          mapping: { "transform.x": 0, "transform.y": 0, "behaviour.opacity": 100 },
        },
        {
          op: "node.create",
          ref: "hero-node",
          kind: "media",
          name: "Hero",
          layerId: "hero",
          mapping: {
            "transform.x": 0,
            "transform.y": 50,
            "behaviour.scale": 70,
            "behaviour.opacity": 100,
          },
        },
        {
          op: "node.create",
          ref: "spectrum-node",
          kind: "effects",
          name: "Bass ring",
          layerId: "spectrum",
          props: {
            "behaviour.type": "Circle",
            "behaviour.draw": "Line",
            "behaviour.fillStyle": "Stroke",
            "behaviour.mirror": false,
            "channel.circleColor": "#8B5CF6",
          },
          mapping: {
            "behaviour.scale": 40,
            "behaviour.bands": 64,
            "behaviour.opacity": 100,
            "channel.circleSize": 40,
            "transform.x": 0,
            "transform.y": 0,
          },
        },
      ],
    };
    expect(executeCommandBatch(batch, host).ok).toBe(true);
  }

  it("changes only the selected spectrum and keeps the rest intact", () => {
    seedHost();
    const backdrop = host.project.nodes.find((node) => node.name === "Backdrop");
    const hero = host.project.nodes.find((node) => node.name === "Hero");
    const spectrum = host.project.nodes.find((node) => node.name === "Bass ring");
    expect(backdrop && hero && spectrum).toBeTruthy();

    const before = {
      backdrop: [...(backdrop?.objectMapping.entries() ?? [])],
      hero: [...(hero?.objectMapping.entries() ?? [])],
      heroId: hero?.id,
      backdropId: backdrop?.id,
      layerIds: host.project.layers.map((layer) => layer.id),
    };

    const fixture = loadScenario("scenario-conversational");
    const commands = fixture.stages
      .flatMap((stage) => stage.commands)
      .map((command) =>
        (command as { nodeId?: string }).nodeId === "node-spectrum"
          ? ({ ...command, nodeId: spectrum?.id } as EditorMutationCommand)
          : command,
      );
    expect(commands).toHaveLength(1);
    expect(commands[0].op).toBe("node.setProps");

    const session = new AiBuildSession({
      host,
      registryVersion: host.registryVersion(),
    });
    const applied = session.applyStage("spectrum", commands);
    expect(applied.ok, applied.message).toBe(true);
    expect(session.complete().canUndo).toBe(true);

    expect(host.project.layers.map((layer) => layer.id)).toEqual(before.layerIds);
    expect(host.project.nodes.find((node) => node.name === "Backdrop")?.id).toBe(
      before.backdropId,
    );
    expect(host.project.nodes.find((node) => node.name === "Hero")?.id).toBe(
      before.heroId,
    );
    expect([...(backdrop?.objectMapping.entries() ?? [])]).toEqual(before.backdrop);
    expect([...(hero?.objectMapping.entries() ?? [])]).toEqual(before.hero);

    expect(spectrum?.objectMapping.get("behaviour.scale")).toBe(60);
    expect(spectrum?.objectMapping.get("channel.circleSize")).toBe(60);
    const color = spectrum
      ?.createControllerSetups()
      .controllers.find((controller) => controller.id === "channel.circleColor")
      ?.read();
    expect(color).toBe("#F72585");

    host.history.undo();
    expect(spectrum?.objectMapping.get("behaviour.scale")).toBe(40);
    expect(
      spectrum
        ?.createControllerSetups()
        .controllers.find((controller) => controller.id === "channel.circleColor")
        ?.read(),
    ).toBe("#8B5CF6");
    expect(host.project.layers).toHaveLength(3);
    expect(host.project.nodes).toHaveLength(3);
  });
});

describe("scenario 5 - reference reconstruction", () => {
  it("applies the reference blueprint as a normal editable composition", () => {
    const fixture = loadScenario("scenario-reference");
    const { finished } = applyScenario(host, fixture);

    expect(finished.canUndo).toBe(true);
    expect(host.project.layers.map((layer) => layer.name)).toEqual([
      "Reference background",
      "Artist title",
      "Reference ring",
    ]);
    expect(host.project.nodes.map((node) => node.kind)).toEqual([
      "media",
      "skia-text",
      "effects",
    ]);
    const spectrum = host.project.nodes.find(
      (node) => node.name === "Reference ring",
    );
    expect(
      spectrum
        ?.createControllerSetups()
        .controllers.find((controller) => controller.id === "behaviour.type")
        ?.read(),
    ).toBe("Circle");
    expect(host.project.analyzers.length).toBeGreaterThan(1);

    host.history.undo();
    expect(host.project.layers).toHaveLength(0);
    expect(host.project.nodes).toHaveLength(0);
    expect(host.project.analyzers).toHaveLength(1);
  });
});
