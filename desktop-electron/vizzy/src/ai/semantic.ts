/**
 * Semantic project snapshot for AI planning.
 *
 * This is what the backend sees instead of the full project file: names, ids,
 * kinds and selected property values, never asset bytes or base64 URLs.
 */
import type { CommandHost } from "./commands";
import type { AiAudioStatus } from "./audio";

export const SEMANTIC_SCHEMA_VERSION = 1;

const MAX_LAYERS = 24;
const MAX_NODES = 60;
const MAX_EFFECTS = 32;
const MAX_AUTOMATIONS = 24;
const MAX_PROPERTIES = 16;
const MAX_STRING = 120;

const PROPERTY_PRIORITY = [
  "transform.x",
  "transform.y",
  "transform.z",
  "transform.scaleX",
  "transform.scaleY",
  "transform.rotation",
  "behaviour.scale",
  "behaviour.opacity",
  "behaviour.bands",
  "behaviour.feather",
  "behaviour.type",
  "behaviour.draw",
  "behaviour.fillStyle",
  "behaviour.mirror",
  "channel.circleSize",
  "channel.circleColor",
  "channel.fitToScreen",
  "text.text",
  "text.color",
  "text.textSize",
  "media.fitToScreen",
];

export interface AiSelection {
  nodeId: string | null;
  layerId: string | null;
  nodeName?: string;
  layerName?: string;
}

export const NO_SELECTION: AiSelection = {
  nodeId: null,
  layerId: null,
  nodeName: "",
  layerName: "",
};

export function readSelection(): AiSelection {
  const reader = (
    globalThis as {
      __camxoraAiSelection?: () => unknown;
    }
  ).__camxoraAiSelection;
  if (typeof reader !== "function") return NO_SELECTION;
  try {
    const raw = reader();
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return NO_SELECTION;
    const record = raw as Record<string, unknown>;
    return {
      nodeId: typeof record.nodeId === "string" ? record.nodeId : null,
      layerId: typeof record.layerId === "string" ? record.layerId : null,
      nodeName: typeof record.nodeName === "string" ? record.nodeName : "",
      layerName: typeof record.layerName === "string" ? record.layerName : "",
    };
  } catch {
    return NO_SELECTION;
  }
}

export interface SemanticSnapshotOptions {
  selection?: AiSelection;
  audio?: AiAudioStatus;
  registryVersion?: string | null;
}

function text(value: unknown, fallback = ""): string {
  const result = typeof value === "string" ? value : fallback;
  return result.length > MAX_STRING ? `${result.slice(0, MAX_STRING)}…` : result;
}

function primitive(value: unknown): string | number | boolean | null {
  if (typeof value === "string") return text(value);
  if (typeof value === "number" && Number.isFinite(value)) {
    return Math.round(value * 1000) / 1000;
  }
  if (typeof value === "boolean") return value;
  return null;
}

function nodeProperties(node: unknown): Record<string, string | number | boolean> {
  const candidate = node as {
    objectMapping?: Map<string, number>;
    createControllerSetups?: () => {
      controllers?: Array<{ id: string; read?: () => unknown }>;
    };
  };
  const mapping = candidate.objectMapping;
  const output: Record<string, string | number | boolean> = {};
  let controllers: Map<string, () => unknown> | null = null;
  const readController = (key: string): unknown => {
    if (!controllers) {
      controllers = new Map();
      try {
        for (const entry of candidate.createControllerSetups?.().controllers ?? []) {
          if (typeof entry.read === "function") {
            controllers.set(entry.id, entry.read.bind(entry));
          }
        }
      } catch {
        controllers = new Map();
      }
    }
    try {
      return controllers.get(key)?.();
    } catch {
      return undefined;
    }
  };

  for (const key of PROPERTY_PRIORITY) {
    if (Object.keys(output).length >= MAX_PROPERTIES) break;
    const value = mapping?.has(key) ? mapping.get(key) : readController(key);
    const safe = primitive(value);
    if (safe !== null) output[key] = safe;
  }
  return output;
}

function urlKind(url: string): string {
  if (url.startsWith("data:")) return "embedded";
  if (url.startsWith("/ai-assets/")) return "stable-ai-asset";
  if (url.startsWith("/media/")) return "media";
  if (url.startsWith("/creations/")) return "template";
  if (/^https?:\/\//i.test(url)) return "remote";
  return "other";
}

export function buildSemanticSnapshot(
  host: CommandHost,
  options: SemanticSnapshotOptions = {},
): Record<string, unknown> {
  const project = host.project;
  const assetsById = new Map(project.assets.map((asset) => [asset.id, asset]));

  const layers = project.layers.slice(0, MAX_LAYERS).map((layer) => ({
    id: layer.id,
    name: text(layer.name),
    enabled: layer.enabled,
    renderToBuffer: layer.renderToBuffer,
    nodeIds: [...layer.nodeIds],
  }));

  const nodes = project.nodes.slice(0, MAX_NODES).map((node) => {
    const layer = host.layerOfNode(node.id);
    const assetId = (node as unknown as { assetId?: string | null }).assetId ?? null;
    const asset = assetId ? assetsById.get(assetId) : undefined;
    return {
      id: node.id,
      kind: node.kind,
      name: text(node.name),
      layerId: layer?.id ?? null,
      start: Math.round(node.start * 1000) / 1000,
      duration: Math.round(node.duration * 1000) / 1000,
      visible: node.visible,
      z: node.z,
      analyzerId: node.analyzerId ?? null,
      assetId,
      assetName: asset ? text(asset.name) : null,
      properties: nodeProperties(node),
    };
  });

  const effects = project.effects.slice(0, MAX_EFFECTS).map((effect) => ({
    id: effect.id,
    type: effect.type,
    name: text(effect.name),
    enabled: effect.enabled,
    targets: [...effect.targets],
    params: Object.fromEntries(
      Object.entries(effect.params)
        .slice(0, 24)
        .map(([key, value]) => [key, primitive(value)])
        .filter(([, value]) => value !== null),
    ),
  }));

  const analyzers = project.analyzers.map((analyzer) => ({
    id: analyzer.id,
    name: text(analyzer.name),
    frequencyRange: [...analyzer.frequencyRange],
    users: analyzer.users.length,
  }));

  const automations = project.automations.slice(0, MAX_AUTOMATIONS).map((automation) => ({
    id: automation.id,
    type: automation.type,
    name: text(automation.name ?? ""),
    enabled: automation.enabled ?? true,
    target: {
      nodeId: automation.nodeId || null,
      propertyId: automation.propertyId || null,
      effects: Object.keys(automation.connections ?? {}),
      automations: Object.keys(automation.automationConnections ?? {}),
    },
    analyzerId: automation.audioAnalyzer ?? null,
    keyframes: automation.keyframes.length,
    impact: automation.impact
      ? {
          min: automation.impact.min,
          max: automation.impact.max,
          smoothing: automation.impact.smoothing,
        }
      : null,
  }));

  const assets = project.assets.slice(0, MAX_NODES).map((asset) => ({
    id: asset.id,
    name: text(asset.name),
    kind: asset.kind,
    width: asset.width,
    height: asset.height,
    urlKind: urlKind(asset.url),
  }));

  const selection = options.selection ?? NO_SELECTION;

  return {
    schemaVersion: SEMANTIC_SCHEMA_VERSION,
    project: {
      id: text(project.id),
      name: text(project.name),
      width: project.width,
      height: project.height,
      fps: project.fps,
      duration: project.duration,
      bpm: project.bpm,
      background: project.background,
    },
    layers,
    nodes,
    effects,
    analyzers,
    automations,
    assets,
    selection: {
      nodeId: selection.nodeId,
      layerId: selection.layerId,
      nodeName: text(selection.nodeName ?? ""),
      layerName: text(selection.layerName ?? ""),
    },
    audio: options.audio ?? {
      loaded: false,
      name: "",
      duration: 0,
      impactMax: 0,
    },
    registryVersion: options.registryVersion ?? null,
    truncated: {
      layers: project.layers.length > MAX_LAYERS,
      nodes: project.nodes.length > MAX_NODES,
      effects: project.effects.length > MAX_EFFECTS,
      automations: project.automations.length > MAX_AUTOMATIONS,
    },
  };
}
