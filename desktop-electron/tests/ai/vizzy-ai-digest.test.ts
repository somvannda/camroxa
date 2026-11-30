import { describe, expect, it } from "vitest";
import { buildCapabilityDigest } from "../../vizzy/src/ai/digest";
import type { EditorCapabilityRegistry } from "../../vizzy/src/ai/registry-types";

function registryFixture(): EditorCapabilityRegistry {
  return {
    schemaVersion: 1,
    registryVersion: "editor:1:abcd",
    editorVersion: "editor-test",
    generatedAt: "2026-01-01T00:00:00.000Z",
    canvas: {
      defaults: {
        width: 1920,
        height: 1080,
        fps: 30,
        duration: 12,
        bpm: 120,
        background: "#000000",
        volume: 100,
        muted: false,
        spectrumLayerColorMode: "lighten",
        spectrumLayerColorShift: 0.5,
        globals: [0, 0, 0, 0, 0],
        audioSettings: {},
      },
      parameters: [],
      resolutionSides: [360, 480, 720, 1080],
      aspects: ["16:9", "9:16", "1:1"],
      globalSlots: 5,
      notes: [],
    },
    layers: [
      {
        id: "composition-layer",
        parameters: [
          {
            id: "camera.type",
            label: "Camera",
            kind: "select",
            container: "value" as never,
            options: ["Orthographic", "Perspective"],
            animatable: false,
          },
        ],
        containers: [],
        cameraTypes: ["Orthographic", "Perspective"],
        notes: [],
      },
    ],
    nodeTypes: [
      {
        id: "effects",
        kind: "effects" as never,
        name: "Spectrum",
        typeLabel: "Spectrum",
        category: "2D",
        is3D: false,
        base: {
          start: 0,
          duration: 10,
          visible: true,
          z: 0,
          trackRow: 0,
          solo: false,
          shy: false,
          ignoreTimeSpan: false,
          analyzerId: null,
        },
        containers: [],
        parameters: [
          {
            id: "behaviour.type",
            label: "Type",
            kind: "select",
            container: "value" as never,
            options: ["Circle", "Bars", "Custom", "Image"],
            animatable: false,
          },
        ],
        animatablePaths: ["behaviour.scale"],
        mappingDefaults: { "behaviour.scale": 100 },
        performance: { impact: "medium", reason: "spectrum" },
        compatibility: [],
      },
    ],
    spectrums: [
      {
        nodeTypeId: "effects",
        types: ["Circle", "Bars", "Custom", "Image"],
        drawModes: ["Curve", "Line", "Plexus", "Point"],
        fillStyles: ["Fill", "Stroke"],
        parameters: [],
        presets: [
          {
            id: "preset-1",
            name: "Preset 1",
            category: "Circle",
            params: {},
          },
        ],
        layers: { parameters: [], colorTypes: [], baseOnValues: [] },
        notes: [],
      },
    ],
    effects: [
      {
        id: "invert",
        type: "invert",
        name: "Invert",
        category: "Color",
        implemented: true,
        targetScopes: ["global", "layer"],
        parameters: [
          {
            id: "strength",
            label: "Strength",
            kind: "number",
            container: "value" as never,
            min: 0,
            max: 1,
            defaultValue: 1,
            animatable: true,
          },
        ],
        performance: { impact: "low", reason: "single pass" },
        notes: [],
      },
    ],
    analysers: [
      {
        id: "audio-analyzer",
        defaults: {},
        parameters: [{ id: "frequencyRange", label: "Range", kind: "range", container: "value" as never, animatable: false }],
        providers: ["goertzel", "filter bank"],
        windowFunctions: ["hann"],
        frequencyScales: ["linear"],
        perBandWeightings: ["a"],
        notes: [],
      },
    ],
    automations: {
      types: ["property", "audioImpact", "math"],
      keyframe: { fields: [], easings: ["linear", "easeInQuad"] },
      impact: { fields: [{ id: "sensitivity", label: "Sensitivity", kind: "number", container: "value" as never, animatable: false }], defaults: {} },
      math: { variables: ["t", "u1"], unitInputs: 5, globalInputs: 5 },
      connections: {
        nodeProperty: true,
        effectParameter: true,
        automation: true,
        colorVariant: true,
      },
      conditional: false,
      beatDetection: false,
      notes: [],
    },
    animations: {
      sources: ["automation.property.keyframes"],
      easings: ["linear"],
      keyframe: { fields: [] },
      notes: [],
    },
    shaders: {
      nodeTypeId: "shader-item",
      globalCount: 5,
      globalIds: ["g1", "g2", "g3", "g4", "g5"],
      fields: [],
      supportsVertex: true,
      supportsFragment: true,
      validation: "compile",
      notes: [],
    },
    assets: {
      image: { extensions: [".png"], mimeTypes: ["image/png"] },
      video: { extensions: [".mp4"], mimeTypes: ["video/mp4"] },
      maxProjectBytes: 64 * 1024 * 1024,
      urlModes: ["data-url"],
      stableUrlScheme: "/ai-assets/*",
      notes: [],
    },
    performance: [],
    compatibility: [{ id: "rule-1", rule: "effects target layers", severity: "error" }],
    warnings: [],
  };
}

describe("capability digest", () => {
  it("keeps the prompt-facing shape compact but complete", () => {
    const digest = buildCapabilityDigest(registryFixture());
    expect(digest.registryVersion).toBe("editor:1:abcd");
    expect(digest.canvas.defaults.width).toBe(1920);
    expect(digest.canvas.aspects).toEqual(["16:9", "9:16", "1:1"]);
    expect(digest.layers.cameraTypes).toEqual(["Orthographic", "Perspective"]);
    expect(digest.nodeTypes).toHaveLength(1);
    expect(digest.nodeTypes[0].parameters[0].options).toEqual([
      "Circle",
      "Bars",
      "Custom",
      "Image",
    ]);
    expect(digest.spectrums.presetIds).toEqual(["preset-1"]);
    expect(digest.effects[0].targetScopes).toEqual(["global", "layer"]);
    expect(digest.effects[0].parameters[0].id).toBe("strength");
    expect(digest.analysers.providers).toEqual(["goertzel", "filter bank"]);
    expect(digest.automations.conditional).toBe(false);
    expect(digest.automations.beatDetection).toBe(false);
    expect(digest.assets.stableUrlScheme).toBe("/ai-assets/*");
    expect(digest.compatibility).toEqual(["effects target layers"]);
  });
});
