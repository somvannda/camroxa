/**
 * Compact capability digest for LLM prompts.
 *
 * Pure by design: the digest is derived from the serializable registry and has
 * no dependency on three.js, DOM probes or the live editor. The full registry
 * remains the validation source.
 */
import type {
  CapabilityDigest,
  CapabilityParameter,
  EditorCapabilityRegistry,
} from "./registry-types";

function digestParameters(
  parameters: CapabilityParameter[],
): CapabilityDigest["nodeTypes"][number]["parameters"] {
  return parameters.map((parameter) => ({
    id: parameter.id,
    kind: parameter.kind,
    options: parameter.options,
  }));
}

export function buildCapabilityDigest(
  registry: EditorCapabilityRegistry,
): CapabilityDigest {
  const analyser = registry.analysers[0];
  return {
    schemaVersion: registry.schemaVersion,
    registryVersion: registry.registryVersion,
    editorVersion: registry.editorVersion,
    canvas: {
      defaults: {
        width: registry.canvas.defaults.width,
        height: registry.canvas.defaults.height,
        fps: registry.canvas.defaults.fps,
        duration: registry.canvas.defaults.duration,
        bpm: registry.canvas.defaults.bpm,
        background: registry.canvas.defaults.background,
      },
      resolutionSides: registry.canvas.resolutionSides,
      aspects: registry.canvas.aspects,
      globalSlots: registry.canvas.globalSlots,
    },
    layers: {
      cameraTypes: registry.layers[0]?.cameraTypes ?? [],
      parameterIds: (registry.layers[0]?.parameters ?? []).map((entry) => entry.id),
    },
    nodeTypes: registry.nodeTypes.map((entry) => ({
      id: entry.id,
      kind: entry.kind,
      name: entry.name,
      category: entry.category,
      is3D: entry.is3D,
      animatablePaths: entry.animatablePaths,
      parameters: digestParameters(entry.parameters),
    })),
    spectrums: {
      types: registry.spectrums[0]?.types ?? [],
      drawModes: registry.spectrums[0]?.drawModes ?? [],
      fillStyles: registry.spectrums[0]?.fillStyles ?? [],
      presetIds: (registry.spectrums[0]?.presets ?? []).map((entry) => entry.id),
      presetNames: (registry.spectrums[0]?.presets ?? []).map((entry) => entry.name),
    },
    effects: registry.effects.map((entry) => ({
      type: entry.type,
      name: entry.name,
      category: entry.category,
      targetScopes: entry.targetScopes,
      parameters: digestParameters(entry.parameters),
    })),
    analysers: {
      providers: analyser?.providers ?? [],
      windowFunctions: analyser?.windowFunctions ?? [],
      frequencyScales: analyser?.frequencyScales ?? [],
      perBandWeightings: analyser?.perBandWeightings ?? [],
      parameterIds: (analyser?.parameters ?? []).map((entry) => entry.id),
    },
    automations: {
      types: registry.automations.types,
      easings: registry.automations.keyframe.easings,
      impactFields: registry.automations.impact.fields.map((entry) => entry.id),
      mathVariables: registry.automations.math.variables,
      conditional: false,
      beatDetection: false,
    },
    assets: {
      imageExtensions: registry.assets.image.extensions,
      videoExtensions: registry.assets.video.extensions,
      stableUrlScheme: registry.assets.stableUrlScheme,
    },
    compatibility: registry.compatibility.map((entry) => entry.rule),
  };
}
