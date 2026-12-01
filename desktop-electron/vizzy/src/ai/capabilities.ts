/**
 * Live Editor Capability Registry.
 *
 * Every section is derived from the editor's own definitions:
 *  - node controllers from `createNode(kind).createControllerSetups()`
 *  - analyser controllers from `analyzerControllerSetups()`
 *  - effect definitions from `EFFECT_CATALOGUE`
 *  - spectrum presets from `SPECTRUM_CATALOGUE`
 *  - canvas defaults from `createProject()`
 *
 * The registry is deliberately built lazily (when the AI panel asks for it),
 * because a few probes create canvases, media elements or local asset fetches.
 */
import {
  createNode,
  type AnyNode,
  type NodeContext,
} from "../domain/nodes";
import {
  ContainerKind,
  NodeKind,
  type AudioImpactSettings,
  type PropertyDescriptor,
} from "../domain/types";
import {
  EFFECT_CATALOGUE,
  type EffectDefinition,
  type EffectParam,
} from "../domain/effects";
import {
  createAnalyzer,
  FREQUENCY_SCALES,
  PER_BAND_WEIGHTINGS,
  SAMPLE_PROVIDERS,
  WINDOW_FUNCTIONS,
  type Analyzer,
} from "../domain/analyzers";
import { analyzerControllerSetups } from "../domain/analyzer-controllers";
import { createProject } from "../domain/project";
import { EASING_OPTIONS } from "../domain/easing";
import { SPECTRUM_CATALOGUE } from "../domain/presets";
import {
  createSpectrumLayer,
  type SpectrumLayer,
} from "../domain/spectrum-layers";
import {
  CAPABILITY_SCHEMA_VERSION,
  type AnalyserCapabilities,
  type AnimationCapabilities,
  type AssetCapabilities,
  type AutomationCapabilities,
  type CanvasCapabilities,
  type CapabilityContainer,
  type CapabilityParameter,
  type CapabilityValue,
  type CompatibilityRule,
  type EditorCapabilityRegistry,
  type EffectCapabilities,
  type LayerCapabilities,
  type NodeTypeCapabilities,
  type PerformanceClass,
  type PerformanceProfile,
  type RegistryWarning,
  type SpectrumCapabilities,
  type SpectrumLayerCapabilities,
  type SpectrumPresetSummary,
  type ShaderCapabilities,
} from "./registry-types";

/** Human names used only when a live probe cannot create the node. */
const KIND_LABELS: Record<string, string> = {
  [NodeKind.Layer]: "Layer",
  [NodeKind.Media]: "Image",
  [NodeKind.Particles]: "Particles",
  [NodeKind.Effects]: "Spectrum",
  [NodeKind.Cube]: "Cube",
  [NodeKind.Square]: "Square",
  [NodeKind.Plane]: "Plane",
  [NodeKind.PointLight]: "Point Light",
  [NodeKind.ProgressBar]: "Progress Bar",
  [NodeKind.Logo]: "Logo",
  [NodeKind.Ground]: "Ground",
  [NodeKind.Noise]: "Noise",
  [NodeKind.SkiaText]: "Text",
  [NodeKind.AnimatedText]: "Animated Text",
  [NodeKind.Lyrics]: "Lyrics",
  [NodeKind.AudioWave]: "Audio wave",
  [NodeKind.BasicSpectrumBars]: "3D Bars",
  [NodeKind.ParticleLines]: "Particle Lines",
  [NodeKind.Model]: "Model",
  [NodeKind.LineBed]: "Line Bed",
  [NodeKind.SphericalField]: "Spherical Field",
  [NodeKind.InstancedParticleSystem]: "Instanced Particle System",
  [NodeKind.ParticleSystem]: "Particle System",
  [NodeKind.Confetti]: "Confetti",
  [NodeKind.ShaderItem]: "Shader Item",
  [NodeKind.Skottie]: "Skottie",
  [NodeKind.Video]: "Video",
  [NodeKind.WasmVideo]: "Wasm Video",
  [NodeKind.Video2]: "Video 2",
  [NodeKind.Butterchurn]: "Butterchurn",
  [NodeKind.ParticleTimeLine]: "Timeline",
};

const MEDIA_KINDS = new Set<NodeKind>([
  NodeKind.Media,
  NodeKind.Video,
  NodeKind.WasmVideo,
  NodeKind.Video2,
]);

const HIGH_COST_NODES = new Set<NodeKind>([
  NodeKind.Butterchurn,
  NodeKind.ShaderItem,
  NodeKind.Model,
  NodeKind.SphericalField,
  NodeKind.InstancedParticleSystem,
  NodeKind.ParticleSystem,
  NodeKind.ParticleLines,
  NodeKind.Confetti,
  NodeKind.Video,
  NodeKind.WasmVideo,
  NodeKind.Video2,
  NodeKind.Skottie,
]);

const MEDIUM_COST_NODES = new Set<NodeKind>([
  NodeKind.Particles,
  NodeKind.Effects,
  NodeKind.Noise,
  NodeKind.AudioWave,
  NodeKind.BasicSpectrumBars,
  NodeKind.ParticleTimeLine,
  NodeKind.Lyrics,
  NodeKind.AnimatedText,
  NodeKind.SkiaText,
  NodeKind.Ground,
]);

const HIGH_COST_EFFECTS = new Set<string>([
  "bloom",
  "glow-bloom",
  "streak-glow",
  "god-rays",
  "box-blur",
  "two-pass-blur",
  "blur-triangle",
  "channel-blur",
  "displacement",
  "rgb-displace",
  "liquify",
  "morphing-fractal",
  "impact-ripple",
  "repeating-ripple",
  "vhs",
  "vhs2",
  "glitch",
  "bokeh-blur",
  "directional-blur",
  "radial-blur",
]);

const MEDIUM_COST_EFFECTS = new Set<string>([
  "chromatic-aberration",
  "pixelate",
  "gradient-map",
  "chroma-key",
  "outline",
  "advanced-outline",
  "drop-shadow",
  "advanced-shadow",
  "distance-field",
  "edge-detection",
  "fxaa",
  "scale",
  "transform",
]);

const LEGACY_EASINGS = ["hold", "ease-in", "ease-out"] as const;

const MATH_VARIABLES = [
  "t",
  "p",
  "a",
  "m",
  "d",
  "u1",
  "u2",
  "u3",
  "u4",
  "u5",
  "g1",
  "g2",
  "g3",
  "g4",
  "g5",
  "rx",
  "ry",
] as const;

const COMMON_COMPATIBILITY: readonly string[] = [
  "Effects target the global composition or a composition layer; item-targeted effects are recorded but not rendered.",
  "Audio-impact automations require a loaded audio track and project.audioImpactMax > 0; otherwise they stay at the minimum value.",
  "An analyser owns items through Analyzer.users; a node.analyzerId is only the display mirror.",
  "A composition layer locks its items to a 2D or 3D dimension.",
];

function clampString(value: unknown, fallback: string): string {
  return typeof value === "string" && value.length > 0 ? value : fallback;
}

function safeRead(controller: PropertyDescriptor): CapabilityValue | undefined {
  try {
    return controller.read() as CapabilityValue;
  } catch {
    return undefined;
  }
}

function safeRange(
  controller: PropertyDescriptor,
): readonly [number, number] | undefined {
  if (!controller.readRange) return undefined;
  try {
    const value = controller.readRange();
    return [value[0], value[1]];
  } catch {
    return undefined;
  }
}

function toParameter(controller: PropertyDescriptor): CapabilityParameter {
  const parameter: CapabilityParameter = {
    id: controller.id,
    label: controller.label,
    kind: controller.kind,
    container: controller.container,
    parentId: controller.parentId,
    animatable: controller.animatable,
  };
  if (controller.options) parameter.options = [...controller.options];
  if (controller.min !== undefined) parameter.min = controller.min;
  if (controller.max !== undefined) parameter.max = controller.max;
  if (controller.step !== undefined) parameter.step = controller.step;
  if (controller.unit !== undefined) parameter.unit = controller.unit;
  if (controller.disabled) parameter.disabled = true;
  if (controller.tooltip) parameter.tooltip = controller.tooltip;
  if (controller.constraint) parameter.hasConstraint = true;
  const value = safeRead(controller);
  if (value !== undefined) parameter.defaultValue = value;
  const range = safeRange(controller);
  if (range) parameter.range = range;
  return parameter;
}

function toContainer(container: {
  id: string;
  label: string;
  kind: ContainerKind;
  parentId?: string;
}): CapabilityContainer {
  return {
    id: container.id,
    label: container.label,
    kind: container.kind,
    parentId: container.parentId,
  };
}

function nodePerformance(kind: NodeKind): PerformanceProfile {
  if (HIGH_COST_NODES.has(kind)) {
    return {
      impact: "high",
      reason:
        "Large canvas/GPU work, many draw calls, or per-frame analysis; check frame time before committing.",
    };
  }
  if (MEDIUM_COST_NODES.has(kind)) {
    return {
      impact: "medium",
      reason: "Moderate geometry or per-frame work; multiple copies add up.",
    };
  }
  return {
    impact: "low",
    reason: "Lightweight geometry/texture work.",
  };
}

function effectPerformance(effect: EffectDefinition): PerformanceProfile {
  if (HIGH_COST_EFFECTS.has(effect.type)) {
    return {
      impact: "high",
      reason:
        "Multi-pass/global blur, distortion or lighting chain; global scope multiplies the cost.",
    };
  }
  if (MEDIUM_COST_EFFECTS.has(effect.type)) {
    return {
      impact: "medium",
      reason: "Per-pixel or multi-sample pass; fine in a small layer chain.",
    };
  }
  return {
    impact: "low",
    reason: "Single cheap pass.",
  };
}

function nodeCompatibility(kind: NodeKind): string[] {
  const rules = [...COMMON_COMPATIBILITY];
  if (MEDIA_KINDS.has(kind)) {
    rules.push(
      "Media must resolve to a project asset (data URL or stable host asset URL) before save.",
    );
  }
  if (kind === NodeKind.ShaderItem) {
    rules.push(
      "Fragment/vertex GLSL must compile; validate the shader before committing the plan.",
    );
  }
  if (kind === NodeKind.Butterchurn) {
    rules.push(
      "Only bundled/reference Butterchurn preset names are valid; never invent a preset.",
    );
  }
  if (kind === NodeKind.Lyrics) {
    rules.push(
      "Lyrics require text or LRC input; the node cannot invent timed lyrics without a source.",
    );
  }
  if (kind === NodeKind.Video || kind === NodeKind.WasmVideo || kind === NodeKind.Video2) {
    rules.push(
      "Video assets must use a supported codec/container and a project asset URL.",
    );
  }
  return rules;
}

function toEffectParameter(param: EffectParam): CapabilityParameter {
  const kind = param.kind ?? "number";
  const parameter: CapabilityParameter = {
    id: param.key,
    label: param.label,
    kind,
    container: ContainerKind.Value,
    min: param.min,
    max: param.max,
    step: param.step,
    unit: param.unit,
    defaultValue: param.default,
    animatable: kind === "number" || kind === "color",
  };
  if (param.options) parameter.options = [...param.options];
  return parameter;
}

function probeNode(
  kind: NodeKind,
  context: NodeContext,
  warnings: RegistryWarning[],
): { node: AnyNode | null; error?: string } {
  const label = KIND_LABELS[kind] ?? kind;
  try {
    return { node: createNode(kind, label, context) };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    warnings.push({
      code: "node-probe-failed",
      message: `Could not probe ${label}: ${message}`,
      scope: kind,
    });
    return { node: null, error: message };
  }
}

function buildNodeTypes(
  context: NodeContext,
  skip: ReadonlySet<NodeKind>,
  warnings: RegistryWarning[],
): NodeTypeCapabilities[] {
  return Object.values(NodeKind).map((kind) => {
    const label = KIND_LABELS[kind] ?? kind;
    const skipped = skip.has(kind);
    const { node, error } = skipped
      ? { node: null, error: "Probe skipped by caller." }
      : probeNode(kind, context, warnings);
    const controllers = node?.createControllerSetups();
    const parameters = controllers?.controllers.map(toParameter) ?? [];
    const containers = controllers?.containers.map(toContainer) ?? [];
    const is3D = node?.is3D ?? false;
    const category: NodeTypeCapabilities["category"] =
      kind === NodeKind.Layer
        ? "layer"
        : MEDIA_KINDS.has(kind)
          ? "media"
          : is3D
            ? "3D"
            : "2D";
    const mappingDefaults = node
      ? Object.fromEntries(node.objectMapping.entries())
      : {};
    const entry: NodeTypeCapabilities = {
      id: kind,
      kind,
      name: label,
      typeLabel: node?.typeLabel ?? label,
      category,
      is3D,
      base: {
        start: node?.start ?? 0,
        duration: node?.duration ?? 10,
        visible: node?.visible ?? true,
        z: node?.z ?? 0,
        trackRow: node?.trackRow ?? 0,
        solo: node?.solo ?? false,
        shy: node?.shy ?? false,
        ignoreTimeSpan: node?.ignoreTimeSpan ?? false,
        analyzerId: node?.analyzerId ?? null,
      },
      containers,
      parameters,
      animatablePaths: node?.animatablePaths() ?? [],
      mappingDefaults,
      performance: nodePerformance(kind),
      compatibility: nodeCompatibility(kind),
    };
    if (error) entry.probeError = error;
    return entry;
  });
}

function buildCanvas(): CanvasCapabilities {
  const project = createProject();
  const defaults: CanvasCapabilities["defaults"] = {
    width: project.width,
    height: project.height,
    fps: project.fps,
    duration: project.duration,
    bpm: project.bpm,
    background: project.background,
    volume: project.volume,
    muted: project.muted,
    spectrumLayerColorMode: project.spectrumLayerColorMode,
    spectrumLayerColorShift: project.spectrumLayerColorShift,
    globals: [...project.globals],
    audioSettings: { ...project.audioSettings } as Record<string, CapabilityValue>,
  };
  const parameters: CapabilityParameter[] = [
    {
      id: "width",
      label: "Width",
      kind: "number",
      container: ContainerKind.Value,
      min: 16,
      max: 7680,
      step: 1,
      defaultValue: project.width,
      animatable: false,
    },
    {
      id: "height",
      label: "Height",
      kind: "number",
      container: ContainerKind.Value,
      min: 16,
      max: 4320,
      step: 1,
      defaultValue: project.height,
      animatable: false,
    },
    {
      id: "fps",
      label: "Frame rate",
      kind: "number",
      container: ContainerKind.Value,
      min: 1,
      max: 120,
      step: 1,
      defaultValue: project.fps,
      animatable: false,
    },
    {
      id: "duration",
      label: "Duration",
      kind: "number",
      container: ContainerKind.Value,
      min: 0.1,
      max: 3600,
      step: 0.1,
      unit: "s",
      defaultValue: project.duration,
      animatable: false,
    },
    {
      id: "bpm",
      label: "Tempo",
      kind: "number",
      container: ContainerKind.Value,
      min: 20,
      max: 300,
      step: 1,
      unit: "bpm",
      defaultValue: project.bpm,
      animatable: false,
    },
    {
      id: "background",
      label: "Background",
      kind: "color",
      container: ContainerKind.Value,
      defaultValue: project.background,
      animatable: false,
    },
    {
      id: "volume",
      label: "Volume",
      kind: "number",
      container: ContainerKind.Value,
      min: 0,
      max: 100,
      step: 1,
      defaultValue: project.volume,
      animatable: false,
    },
    {
      id: "spectrumLayerColorShift",
      label: "Spectrum layer colour shift",
      kind: "number",
      container: ContainerKind.Value,
      min: 0,
      max: 1,
      step: 0.01,
      defaultValue: project.spectrumLayerColorShift,
      animatable: false,
    },
  ];
  return {
    defaults,
    parameters,
    resolutionSides: [360, 480, 720, 1080],
    aspects: ["16:9", "9:16", "1:1"],
    globalSlots: project.globals.length,
    notes: [
      "Resolution controls use the short side (360/480/720/1080); width and height are derived from the aspect.",
      "Globals g1-g5 are shader uniforms shared by Shader Item nodes.",
      "Audio settings control the analyser input; audio-impact automations still need a loaded track.",
    ],
  };
}

function fallbackLayerParameters(): CapabilityParameter[] {
  return [
    {
      id: "enabled",
      label: "Enabled",
      kind: "boolean",
      container: ContainerKind.Value,
      defaultValue: true,
      animatable: false,
    },
    {
      id: "renderToBuffer",
      label: "Render to buffer",
      kind: "boolean",
      container: ContainerKind.Value,
      defaultValue: false,
      animatable: false,
    },
    {
      id: "camera.type",
      label: "Camera",
      kind: "select",
      container: ContainerKind.Value,
      options: ["Orthographic", "Perspective"],
      defaultValue: "Orthographic",
      animatable: false,
    },
    {
      id: "audioAnalyzer",
      label: "Audio analyzer",
      kind: "analyzer",
      container: ContainerKind.Value,
      defaultValue: null,
      animatable: false,
    },
  ];
}

function buildLayer(
  context: NodeContext,
  warnings: RegistryWarning[],
): LayerCapabilities {
  let parameters = fallbackLayerParameters();
  let containers: CapabilityContainer[] = [];
  try {
    const node = createNode(NodeKind.Layer, "Layer", context);
    const setups = node.createControllerSetups();
    parameters = setups.controllers.map(toParameter);
    containers = setups.containers.map(toContainer);
  } catch (error) {
    warnings.push({
      code: "layer-probe-failed",
      message: `Could not probe the composition layer: ${
        error instanceof Error ? error.message : String(error)
      }`,
      scope: "composition-layer",
    });
  }
  return {
    id: "composition-layer",
    parameters,
    containers,
    cameraTypes: ["Orthographic", "Perspective"],
    notes: [
      "Layers are draw-order containers; items are sorted by layer order, then node z.",
      "renderToBuffer exposes the layer's rendered frame to other layers' effects/shader items.",
      "A layer's audioAnalyzer is inherited by its items unless the item has its own binding.",
      "A layer locks its items to a 2D or 3D dimension.",
    ],
  };
}

function buildSpectrums(
  nodeTypes: NodeTypeCapabilities[],
): SpectrumCapabilities {
  const node = nodeTypes.find((entry) => entry.kind === NodeKind.Effects);
  const parameters = node?.parameters ?? [];
  const typeParameter = parameters.find((entry) => entry.id === "behaviour.type");
  const drawParameter = parameters.find((entry) => entry.id === "behaviour.draw");
  const fillParameter = parameters.find((entry) => entry.id === "behaviour.fillStyle");
  const sampleLayer = createSpectrumLayer(0);
  return {
    nodeTypeId: NodeKind.Effects,
    types: typeParameter?.options ?? ["Circle", "Bars", "Custom", "Image"],
    drawModes: drawParameter?.options ?? ["Curve", "Line", "Plexus", "Point"],
    fillStyles: fillParameter?.options ?? ["Fill", "Stroke"],
    parameters,
    presets: SPECTRUM_CATALOGUE.map(toSpectrumPreset),
    layers: buildSpectrumLayerCapabilities(sampleLayer),
    notes: [
      "Native spectrum types are Circle, Bars, Custom and Image; mirror is a toggle and draw is Curve/Line/Plexus/Point.",
      "Do not invent linear/radial/horizontal/vertical spectrum types; use Bars + mirror for a linear mirrored look.",
      "A spectrum node owns an array of SpectrumLayer entries with per-layer analyzer/color/blur/shadow settings.",
    ],
  };
}

function toSpectrumPreset(preset: (typeof SPECTRUM_CATALOGUE)[number]): SpectrumPresetSummary {
  return {
    id: preset.id,
    name: preset.name,
    category: preset.category,
    source: preset.source,
    thumb: preset.thumb,
    params: { ...preset.params } as Record<string, unknown>,
  };
}

function buildSpectrumLayerCapabilities(
  sample: SpectrumLayer,
): SpectrumLayerCapabilities {
  return {
    parameters: [
      {
        id: "multiplier",
        label: "Multiplier",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.multiplier,
        animatable: true,
      },
      {
        id: "ceiling",
        label: "Ceiling",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.ceiling,
        animatable: true,
      },
      {
        id: "alpha",
        label: "Alpha",
        kind: "number",
        container: ContainerKind.Value,
        min: 0,
        max: 1,
        step: 0.01,
        defaultValue: sample.alpha,
        animatable: true,
      },
      {
        id: "colorType",
        label: "Color type",
        kind: "select",
        container: ContainerKind.Value,
        options: ["Solid", "From-to", "Gradient", "Shader"],
        defaultValue: sample.colorType,
        animatable: false,
      },
      {
        id: "color",
        label: "Color",
        kind: "color",
        container: ContainerKind.Value,
        defaultValue: sample.color,
        animatable: false,
      },
      {
        id: "colorFrom",
        label: "Color from",
        kind: "color",
        container: ContainerKind.Value,
        defaultValue: sample.colorFrom,
        animatable: false,
      },
      {
        id: "colorTo",
        label: "Color to",
        kind: "color",
        container: ContainerKind.Value,
        defaultValue: sample.colorTo,
        animatable: false,
      },
      {
        id: "colorMix",
        label: "Color mix",
        kind: "number",
        container: ContainerKind.Value,
        min: 0,
        max: 1,
        step: 0.01,
        defaultValue: sample.colorMix,
        animatable: true,
      },
      {
        id: "colorGradient",
        label: "Gradient",
        kind: "text",
        container: ContainerKind.Value,
        defaultValue: sample.colorGradient,
        animatable: false,
      },
      {
        id: "baseOn",
        label: "Base on",
        kind: "select",
        container: ContainerKind.Value,
        options: [
          "Value",
          "Y-Position",
          "X-Position",
          "Distance from center",
        ],
        defaultValue: sample.baseOn,
        animatable: false,
      },
      {
        id: "shadowAlpha",
        label: "Shadow alpha",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.shadowAlpha,
        animatable: true,
      },
      {
        id: "shadowColor",
        label: "Shadow color",
        kind: "color",
        container: ContainerKind.Value,
        defaultValue: sample.shadowColor,
        animatable: false,
      },
      {
        id: "shadowScale",
        label: "Shadow scale",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.shadowScale,
        animatable: true,
      },
      {
        id: "blurAmount",
        label: "Blur amount",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.blurAmount,
        animatable: true,
      },
      {
        id: "rotation",
        label: "Rotation",
        kind: "number",
        container: ContainerKind.Value,
        unit: "deg",
        defaultValue: sample.rotation,
        animatable: true,
      },
      {
        id: "scale",
        label: "Scale",
        kind: "number",
        container: ContainerKind.Value,
        defaultValue: sample.scale,
        animatable: true,
      },
      {
        id: "enabled",
        label: "Enabled",
        kind: "boolean",
        container: ContainerKind.Value,
        defaultValue: sample.enabled,
        animatable: false,
      },
      {
        id: "audioAnalyzer",
        label: "Audio analyzer",
        kind: "analyzer",
        container: ContainerKind.Value,
        defaultValue: sample.audioAnalyzer,
        animatable: false,
      },
    ],
    colorTypes: ["Solid", "From-to", "Gradient", "Shader"],
    baseOnValues: ["Value", "Y-Position", "X-Position", "Distance from center"],
  };
}

function buildEffects(): EffectCapabilities[] {
  return EFFECT_CATALOGUE.map((effect) => ({
    id: effect.type,
    type: effect.type,
    name: effect.name,
    category: effect.category,
    implemented: effect.implemented,
    targetScopes: ["global", "layer"] as const,
    parameters: effect.params.map(toEffectParameter),
    performance: effectPerformance(effect),
    notes: [
      "Targets are global or composition-layer ids; item targets are not rendered.",
      effect.type === "render-layer" || effect.type === "transform"
        ? "This effect may read/write another layer's buffer; validate target layers."
        : "Parameters are animatable where the parameter kind is numeric or color.",
    ],
  }));
}

function buildAnalysers(): AnalyserCapabilities {
  const analyzer = createAnalyzer("analyzer_probe", "Probe");
  const setups = analyzerControllerSetups(analyzer);
  const defaults: Record<string, CapabilityValue> = {
    sampleProvider: analyzer.sampleProvider,
    outputMultiplier: analyzer.outputMultiplier,
    sampleOutCount: analyzer.sampleOutCount,
    frequencyRange: [...analyzer.frequencyRange],
    windowFunction: analyzer.windowFunction,
    smoothingTimeConstant: analyzer.smoothingTimeConstant ?? 0,
    audioReactionAlignment: analyzer.audioReactionAlignment ?? -1,
    windowParameter: analyzer.windowParameter ?? 1,
    windowSkew: analyzer.windowSkew ?? 0,
    frequencyScale: analyzer.frequencyScale ?? "linear",
    hzLinearFactor: analyzer.hzLinearFactor ?? 0.5,
    cqtResolution: analyzer.cqtResolution ?? 7,
    cqtWindowFunction: analyzer.cqtWindowFunction ?? "hann",
    cqtWindowParameter: analyzer.cqtWindowParameter ?? 1,
    cqtWindowSkew: analyzer.cqtWindowSkew ?? 0,
    spectrumConstantQ: analyzer.spectrumConstantQ ?? false,
    cqtBandwidth: analyzer.cqtBandwidth ?? 8,
    perBinFrequencyTilt: analyzer.perBinFrequencyTilt ?? 0,
    perBandFrequencyTilt: analyzer.perBandFrequencyTilt ?? 0,
    perBandWeighting: analyzer.perBandWeighting ?? "a",
    perBandWeightingAmount: analyzer.perBandWeightingAmount ?? 0,
    downSample: analyzer.downSample ?? true,
    audioDuration: analyzer.audioDuration,
    audioOffset: analyzer.audioOffset,
    users: [...analyzer.users],
  };
  return {
    id: "audio-analyzer",
    defaults,
    parameters: setups.controllers.map(toParameter),
    providers: SAMPLE_PROVIDERS,
    windowFunctions: WINDOW_FUNCTIONS,
    frequencyScales: FREQUENCY_SCALES,
    perBandWeightings: PER_BAND_WEIGHTINGS,
    notes: [
      "The default frequencyRange is 20-130 Hz (bass-narrow); set a full range explicitly for overall energy.",
      "Bass/mid/treble are frequency ranges on separate analyzers, not distinct analyzer types.",
      "One analyzer can own many items through users; binding is exclusive per item.",
      "Audio-impact automations normalize by project.audioImpactMax, which is scanned from a loaded track.",
    ],
  };
}

function buildAutomations(): AutomationCapabilities {
  const easings = [...EASING_OPTIONS, ...LEGACY_EASINGS];
  const keyframeFields: CapabilityParameter[] = [
    {
      id: "t",
      label: "Time",
      kind: "number",
      container: ContainerKind.Value,
      min: 0,
      unit: "s",
      animatable: false,
    },
    {
      id: "value",
      label: "Value",
      kind: "number",
      container: ContainerKind.Value,
      animatable: false,
    },
    {
      id: "easing",
      label: "Easing",
      kind: "select",
      container: ContainerKind.Value,
      options: easings,
      defaultValue: "linear",
      animatable: false,
    },
  ];
  const impactDefaults: AudioImpactSettings = {
    min: 100,
    max: 105,
    sensitivity: 1,
    smoothing: 0.95,
    floor: 0,
    ceiling: 3000,
    cumulative: false,
    deltaSmoothing: false,
    deltaDecay: 0.01,
    deltaThreshold: 0,
    color: false,
  };
  return {
    types: ["property", "audioImpact", "math"],
    keyframe: {
      fields: keyframeFields,
      easings,
    },
    impact: {
      defaults: { ...impactDefaults } as Record<string, CapabilityValue>,
      fields: [
        {
          id: "min",
          label: "Min",
          kind: "number",
          container: ContainerKind.Value,
          defaultValue: impactDefaults.min,
          animatable: false,
        },
        {
          id: "max",
          label: "Max",
          kind: "number",
          container: ContainerKind.Value,
          defaultValue: impactDefaults.max,
          animatable: false,
        },
        {
          id: "sensitivity",
          label: "Sensitivity",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          max: 5,
          step: 0.01,
          defaultValue: impactDefaults.sensitivity,
          animatable: false,
        },
        {
          id: "smoothing",
          label: "Smoothing",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          max: 1,
          step: 0.01,
          defaultValue: impactDefaults.smoothing,
          animatable: false,
        },
        {
          id: "floor",
          label: "Floor",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          defaultValue: impactDefaults.floor,
          animatable: false,
        },
        {
          id: "ceiling",
          label: "Ceiling",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          defaultValue: impactDefaults.ceiling,
          animatable: false,
        },
        {
          id: "cumulative",
          label: "Cumulative",
          kind: "boolean",
          container: ContainerKind.Value,
          defaultValue: impactDefaults.cumulative,
          animatable: false,
        },
        {
          id: "deltaSmoothing",
          label: "Delta smoothing",
          kind: "boolean",
          container: ContainerKind.Value,
          defaultValue: impactDefaults.deltaSmoothing ?? false,
          animatable: false,
        },
        {
          id: "deltaDecay",
          label: "Delta decay",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          step: 0.01,
          defaultValue: impactDefaults.deltaDecay ?? 0.01,
          animatable: false,
        },
        {
          id: "deltaThreshold",
          label: "Delta threshold",
          kind: "number",
          container: ContainerKind.Value,
          min: 0,
          step: 0.01,
          defaultValue: impactDefaults.deltaThreshold ?? 0,
          animatable: false,
        },
        {
          id: "color",
          label: "Color",
          kind: "boolean",
          container: ContainerKind.Value,
          defaultValue: impactDefaults.color ?? false,
          animatable: false,
        },
      ],
    },
    math: {
      variables: MATH_VARIABLES,
      unitInputs: 5,
      globalInputs: 5,
    },
    connections: {
      nodeProperty: true,
      effectParameter: true,
      automation: true,
      colorVariant: true,
    },
    conditional: false,
    beatDetection: false,
    notes: [
      "Only property keyframes, audioImpact and math automations exist; comparator/threshold fields are not evaluated.",
      "Color automation is a variant that interpolates between two hex endpoints.",
      "Automation rows can drive node properties, effect parameters and other automations (u1-u5).",
      "There is no beat/onset detector; use keyframes on the BPM grid for beat-like motion.",
    ],
  };
}

function buildAnimations(
  automations: AutomationCapabilities,
): AnimationCapabilities {
  return {
    sources: [
      "automation.property.keyframes",
      "automation.audioImpact",
      "automation.math",
      "node.builtInAnimationParameters",
    ],
    easings: automations.keyframe.easings,
    keyframe: {
      fields: automations.keyframe.fields,
    },
    notes: [
      "There is no separate animation entity; keyframes live on automations.",
      "Built-in entrance/exit/liquid/shake controls are node parameters and appear in nodeTypes.",
      "Transitions and loops are keyframe/timeline constructs, not first-class objects.",
      "Conditional automation and beat detection are not implemented.",
    ],
  };
}

function buildShaders(nodeTypes: NodeTypeCapabilities[]): ShaderCapabilities {
  const node = nodeTypes.find((entry) => entry.kind === NodeKind.ShaderItem);
  return {
    nodeTypeId: NodeKind.ShaderItem,
    globalCount: 5,
    globalIds: ["g1", "g2", "g3", "g4", "g5"],
    fields: node?.parameters ?? [],
    supportsVertex: true,
    supportsFragment: true,
    validation:
      "Compile the fragment/vertex source before committing; reject shader errors and oversized source.",
    notes: [
      "Shader Item uses the reference's 1000-unit stage mapping on an orthographic layer.",
      "Global uniforms g1-g5 come from the project; layer textures are optional inputs.",
      "Never execute arbitrary code outside the shader compile sandbox.",
    ],
  };
}

function buildAssets(): AssetCapabilities {
  return {
    image: {
      extensions: [".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"],
      mimeTypes: ["image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml"],
    },
    video: {
      extensions: [".mp4", ".webm"],
      mimeTypes: ["video/mp4", "video/webm"],
    },
    maxProjectBytes: 64 * 1024 * 1024,
    urlModes: ["data-url", "/media/*", "/creations/*", "https"],
    stableUrlScheme: "/ai-assets/*",
    notes: [
      "Uploaded media currently becomes a data URL in project.assets.",
      "camxora-media://local/<token> tokens are process-lifetime; do not persist them in a project.",
      "AI-generated assets must be written to host-managed storage and imported as independent files.",
    ],
  };
}

function buildPerformanceClasses(): PerformanceClass[] {
  return [
    {
      id: "low",
      name: "Low impact",
      impact: "low",
      notes: "Images, text, simple primitives, single cheap effects.",
    },
    {
      id: "medium",
      name: "Medium impact",
      impact: "medium",
      notes: "Particles, spectrum, noise, audio waves, small blur chains.",
    },
    {
      id: "high",
      name: "High impact",
      impact: "high",
      notes: "Butterchurn, shader items, 3D models, particle systems, global bloom/blur/distortion.",
    },
  ];
}

function buildCompatibilityRules(): CompatibilityRule[] {
  return [
    ...COMMON_COMPATIBILITY.map((rule, index) => ({
      id: `common-${index + 1}`,
      rule,
      severity: "error" as const,
    })),
    {
      id: "effect-target-scope",
      rule: "An effect target must be 'global' or an existing composition layer id; item ids are not rendered.",
      severity: "error",
    },
    {
      id: "automation-target",
      rule: "A node automation must target an animatable path from that node's animatablePaths; an effect automation must target a registered effect parameter.",
      severity: "error",
    },
    {
      id: "analyzer-binding",
      rule: "Bind an item to exactly one analyzer; an analyzer owns items through its users list.",
      severity: "error",
    },
    {
      id: "audio-impact-audio",
      rule: "Audio-impact rows need a loaded track and a positive audioImpactMax; otherwise the value stays at min.",
      severity: "warning",
    },
    {
      id: "layer-dimension",
      rule: "Do not mix 2D and 3D items in a composition layer once its dimension is locked.",
      severity: "error",
    },
    {
      id: "shader-compile",
      rule: "Shader source must compile and stay within the source-size limit before commit.",
      severity: "error",
    },
    {
      id: "asset-stability",
      rule: "Project assets must use data URLs, /media, /creations or a stable /ai-assets URL; never a session media token.",
      severity: "error",
    },
  ];
}

/** A NodeContext that can build probes without a renderer or audio graph. */
export function createProbeContext(): NodeContext {
  const empty = new Float32Array(64);
  return {
    spectrum: () => empty,
    waveform: () => empty,
    waveformWindow: () => empty,
    waveformWindowChannels: () => [empty, empty],
    sampleRate: () => 48_000,
    texture: () => null,
    analyzerBands: () => null,
    analyzerGain: () => 1,
    spectrumFor: () => empty,
    spectrumBandsFor: () => empty,
    defaultAnalyzerId: () => "analyzer_default",
    maxAudioImpact: () => 0,
    spectrumScanFor: () => empty,
    resolution: () => ({ x: 1920, y: 1080 }),
    projectDuration: () => 12,
    projectName: () => "Probe",
    globalVar: () => 0,
    audioName: () => "",
    layerTexture: () => null,
    orthographicLayer: () => true,
    playing: () => false,
  };
}

export interface BuildCapabilityRegistryOptions {
  editorVersion?: string;
  /** Use the renderer's context when available; otherwise a no-op probe context. */
  context?: NodeContext;
  /** Optional list for callers that cannot probe heavy/networked nodes yet. */
  skipNodeKinds?: readonly NodeKind[];
}

function editorVersionDefault(): string {
  const value = (globalThis as { __CAMXORA_EDITOR_VERSION__?: unknown })
    .__CAMXORA_EDITOR_VERSION__;
  return typeof value === "string" && value.length > 0 ? value : "unknown";
}

function fnv1a(value: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

export function buildCapabilityRegistry(
  options: BuildCapabilityRegistryOptions = {},
): EditorCapabilityRegistry {
  const editorVersion = options.editorVersion ?? editorVersionDefault();
  const context = options.context ?? createProbeContext();
  const skip = new Set<NodeKind>(options.skipNodeKinds ?? []);
  const warnings: RegistryWarning[] = [];

  const nodeTypes = buildNodeTypes(context, skip, warnings);
  const canvas = buildCanvas();
  const layers = [buildLayer(context, warnings)];
  const spectrums = [buildSpectrums(nodeTypes)];
  const effects = buildEffects();
  const analysers = [buildAnalysers()];
  const automations = buildAutomations();
  const animations = buildAnimations(automations);
  const shaders = buildShaders(nodeTypes);
  const assets = buildAssets();
  const performance = buildPerformanceClasses();
  const compatibility = buildCompatibilityRules();

  const payload = {
    canvas,
    layers,
    nodeTypes,
    spectrums,
    effects,
    analysers,
    automations,
    animations,
    shaders,
    assets,
    performance,
    compatibility,
  };
  const registryVersion = `${editorVersion}:${CAPABILITY_SCHEMA_VERSION}:${fnv1a(
    JSON.stringify(payload),
  )}`;

  return {
    schemaVersion: CAPABILITY_SCHEMA_VERSION,
    registryVersion,
    editorVersion,
    generatedAt: new Date().toISOString(),
    ...payload,
    warnings,
  };
}

