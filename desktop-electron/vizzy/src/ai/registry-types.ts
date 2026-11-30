/**
 * Editor Capability Registry — serializable contract.
 *
 * This is the only capability vocabulary the AI layer is allowed to plan
 * against. It is generated from the live editor by `capabilities.ts`; never
 * hand-maintain a separate list in prompts.
 */
import type { ContainerKind, NodeKind, PropertyKind } from "../domain/types";

export const CAPABILITY_SCHEMA_VERSION = 1 as const;

export type CapabilityValue =
  | number
  | string
  | boolean
  | readonly number[]
  | readonly string[]
  | null;

export interface CapabilityParameter {
  /** Stable controller/property id, e.g. `behaviour.type` or `radius`. */
  id: string;
  label: string;
  /** PropertyKind value, or `range` / `vector` for structural fields. */
  kind: PropertyKind | "range" | "vector" | string;
  container: ContainerKind;
  parentId?: string;
  options?: readonly string[];
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  defaultValue?: CapabilityValue;
  range?: readonly [number, number];
  animatable: boolean;
  disabled?: boolean;
  tooltip?: string;
  hasConstraint?: boolean;
}

export interface CapabilityContainer {
  id: string;
  label: string;
  kind: ContainerKind;
  parentId?: string;
}

export type PerformanceImpact = "low" | "medium" | "high";

export interface PerformanceProfile {
  impact: PerformanceImpact;
  reason: string;
}

export interface NodeBaseCapabilities {
  start: number;
  duration: number;
  visible: boolean;
  z: number;
  trackRow: number;
  solo: boolean;
  shy: boolean;
  ignoreTimeSpan: boolean;
  analyzerId: string | null;
}

export interface NodeTypeCapabilities {
  /** Stable registry id; equal to the NodeKind value. */
  id: string;
  kind: NodeKind;
  name: string;
  typeLabel: string;
  category: "layer" | "2D" | "3D" | "media";
  is3D: boolean;
  base: NodeBaseCapabilities;
  containers: CapabilityContainer[];
  parameters: CapabilityParameter[];
  animatablePaths: string[];
  mappingDefaults: Record<string, number>;
  performance: PerformanceProfile;
  compatibility: string[];
  /** Set when the live probe failed; the entry is descriptive but incomplete. */
  probeError?: string;
}

export interface CanvasCapabilities {
  defaults: {
    width: number;
    height: number;
    fps: number;
    duration: number;
    bpm: number;
    background: string;
    volume: number;
    muted: boolean;
    spectrumLayerColorMode: string;
    spectrumLayerColorShift: number;
    globals: number[];
    audioSettings: Record<string, CapabilityValue>;
  };
  parameters: CapabilityParameter[];
  resolutionSides: number[];
  aspects: string[];
  globalSlots: number;
  notes: string[];
}

export interface LayerCapabilities {
  id: "composition-layer";
  parameters: CapabilityParameter[];
  containers: CapabilityContainer[];
  cameraTypes: string[];
  notes: string[];
}

export interface SpectrumPresetSummary {
  id: string;
  name: string;
  category: string;
  source?: string;
  thumb?: string;
  params: Record<string, unknown>;
}

export interface SpectrumLayerCapabilities {
  parameters: CapabilityParameter[];
  colorTypes: string[];
  baseOnValues: string[];
}

export interface SpectrumCapabilities {
  nodeTypeId: string;
  types: readonly string[];
  drawModes: readonly string[];
  fillStyles: readonly string[];
  parameters: CapabilityParameter[];
  presets: SpectrumPresetSummary[];
  layers: SpectrumLayerCapabilities;
  notes: string[];
}

export interface EffectCapabilities {
  id: string;
  type: string;
  name: string;
  category: string;
  implemented: boolean;
  targetScopes: readonly ("global" | "layer")[];
  parameters: CapabilityParameter[];
  performance: PerformanceProfile;
  notes: string[];
}

export interface AnalyserCapabilities {
  id: "audio-analyzer";
  defaults: Record<string, CapabilityValue>;
  parameters: CapabilityParameter[];
  providers: readonly string[];
  windowFunctions: readonly string[];
  frequencyScales: readonly string[];
  perBandWeightings: readonly string[];
  notes: string[];
}

export interface AutomationCapabilities {
  types: readonly string[];
  keyframe: {
    fields: CapabilityParameter[];
    easings: readonly string[];
  };
  impact: {
    fields: CapabilityParameter[];
    defaults: Record<string, CapabilityValue>;
  };
  math: {
    variables: readonly string[];
    unitInputs: number;
    globalInputs: number;
  };
  connections: {
    nodeProperty: boolean;
    effectParameter: boolean;
    automation: boolean;
    colorVariant: boolean;
  };
  conditional: false;
  beatDetection: false;
  notes: string[];
}

export interface AnimationCapabilities {
  sources: readonly string[];
  easings: readonly string[];
  keyframe: {
    fields: CapabilityParameter[];
  };
  notes: string[];
}

export interface ShaderCapabilities {
  nodeTypeId: string;
  globalCount: number;
  globalIds: readonly string[];
  fields: CapabilityParameter[];
  supportsVertex: boolean;
  supportsFragment: boolean;
  validation: string;
  notes: string[];
}

export interface AssetCapabilities {
  image: {
    extensions: readonly string[];
    mimeTypes: readonly string[];
  };
  video: {
    extensions: readonly string[];
    mimeTypes: readonly string[];
  };
  maxProjectBytes: number;
  urlModes: readonly string[];
  stableUrlScheme: string;
  notes: string[];
}

export interface CompatibilityRule {
  id: string;
  rule: string;
  severity: "error" | "warning" | "info";
}

export interface PerformanceClass {
  id: string;
  name: string;
  impact: PerformanceImpact;
  notes: string;
}

export interface RegistryWarning {
  code: string;
  message: string;
  scope?: string;
}

export interface EditorCapabilityRegistry {
  schemaVersion: typeof CAPABILITY_SCHEMA_VERSION;
  /** Stable hash of the capability payload + editor version. */
  registryVersion: string;
  editorVersion: string;
  generatedAt: string;
  canvas: CanvasCapabilities;
  layers: LayerCapabilities[];
  nodeTypes: NodeTypeCapabilities[];
  spectrums: SpectrumCapabilities[];
  effects: EffectCapabilities[];
  analysers: AnalyserCapabilities[];
  automations: AutomationCapabilities;
  animations: AnimationCapabilities;
  shaders: ShaderCapabilities;
  assets: AssetCapabilities;
  performance: PerformanceClass[];
  compatibility: CompatibilityRule[];
  warnings: RegistryWarning[];
}

/** Compact registry view for an LLM prompt; full details stay server-side. */
export interface CapabilityDigest {
  schemaVersion: number;
  registryVersion: string;
  editorVersion: string;
  canvas: {
    defaults: Record<string, CapabilityValue>;
    resolutionSides: number[];
    aspects: string[];
    globalSlots: number;
  };
  layers: {
    cameraTypes: string[];
    parameterIds: string[];
  };
  nodeTypes: Array<{
    id: string;
    kind: string;
    name: string;
    category: string;
    is3D: boolean;
    animatablePaths: string[];
    parameters: Array<{
      id: string;
      kind: string;
      options?: readonly string[];
    }>;
  }>;
  spectrums: {
    types: readonly string[];
    drawModes: readonly string[];
    fillStyles: readonly string[];
    presetIds: string[];
    presetNames: string[];
  };
  effects: Array<{
    type: string;
    name: string;
    category: string;
    targetScopes: readonly string[];
    parameters: Array<{
      id: string;
      kind: string;
      options?: readonly string[];
    }>;
  }>;
  analysers: {
    providers: readonly string[];
    windowFunctions: readonly string[];
    frequencyScales: readonly string[];
    perBandWeightings: readonly string[];
    parameterIds: string[];
  };
  automations: {
    types: readonly string[];
    easings: readonly string[];
    impactFields: string[];
    mathVariables: readonly string[];
    conditional: false;
    beatDetection: false;
  };
  assets: {
    imageExtensions: readonly string[];
    videoExtensions: readonly string[];
    stableUrlScheme: string;
  };
  compatibility: string[];
}
