import { createAnalyzer } from "../../vizzy/src/domain/analyzers";
import { History } from "../../vizzy/src/domain/undo";
import {
  ContainerKind,
  NodeKind,
  PropertyKind,
} from "../../vizzy/src/domain/types";
import type { AnyNode } from "../../vizzy/src/domain/nodes";
import type { MediaAsset, Project } from "../../vizzy/src/domain/project";
import type { CommandHost } from "../../vizzy/src/ai/commands";

export interface FakeHost extends CommandHost {
  setRevision(value: string): void;
  registryVersion(): string;
}

export function createFakeProject(): Project {
  return {
    id: "project_test",
    name: "Test",
    width: 1920,
    height: 1080,
    fps: 30,
    bpm: 120,
    markers: [],
    duration: 12,
    background: "#000000",
    creatorNote: "",
    volume: 100,
    muted: false,
    spectrumLayerColorMode: "lighten",
    spectrumLayerColorShift: 0.5,
    nodes: [],
    layers: [],
    automations: [],
    automationGroups: [],
    audioImpactMax: 0,
    globals: [0, 0, 0, 0, 0],
    audioSettings: {
      bassBoost: 0,
      frequency: 60,
      playbackRate: 1,
      attenuator: false,
      additionalGainDb: 0,
      compressor: false,
    },
    assets: [],
    effects: [],
    analyzers: [createAnalyzer("analyzer_default", "Default")],
  };
}

function makeNode(
  project: Project,
  id: string,
  kind: NodeKind,
  name: string,
): AnyNode {
  const mapping = new Map<string, number>([
    ["transform.x", 0],
    ["transform.y", 0],
    ["transform.z", 0],
    ["transform.scaleX", 100],
    ["transform.scaleY", 100],
    ["transform.width", 100],
    ["transform.height", 100],
    ["behaviour.scale", 100],
    ["behaviour.opacity", 100],
    ["behaviour.bands", 64],
    ["behaviour.lineWidth", 3],
    ["behaviour.feather", 8],
    ["channel.circleSize", 100],
  ]);
  const values: Record<string, string | boolean> = {
    "behaviour.type": "Circle",
    "behaviour.draw": "Line",
    "behaviour.fillStyle": "Stroke",
    "behaviour.mirror": false,
    "channel.circleColor": "#8B5CF6",
  };

  const numericController = (controllerId: string) => ({
    id: controllerId,
    label: controllerId,
    kind: PropertyKind.Slider,
    container: ContainerKind.Controller,
    animatable: true,
    read: () => mapping.get(controllerId) ?? 0,
    write: (value: number | string | boolean) =>
      mapping.set(controllerId, Number(value)),
  });

  const valueController = (controllerId: string) => ({
    id: controllerId,
    label: controllerId,
    kind:
      controllerId === "channel.circleColor"
        ? PropertyKind.Color
        : typeof values[controllerId] === "boolean"
          ? PropertyKind.Boolean
          : PropertyKind.Select,
    container: ContainerKind.Controller,
    animatable: false,
    options:
      controllerId === "behaviour.type"
        ? ["Circle", "Bars", "Custom", "Image"]
        : undefined,
    read: () => values[controllerId],
    write: (value: number | string | boolean) => {
      values[controllerId] = value as string | boolean;
    },
  });

  const node = {
    id,
    kind,
    typeLabel: name,
    name,
    start: 0,
    duration: project.duration,
    visible: true,
    z: 0,
    trackRow: 0,
    solo: false,
    shy: false,
    ignoreTimeSpan: false,
    analyzerId: null as string | null,
    is3D: false,
    assetId: null as string | null,
    objectMapping: mapping,
    animatablePaths: () => [...mapping.keys()],
    readNumber: (path: string) => mapping.get(path) ?? 0,
    writeNumber: (path: string, value: number) => mapping.set(path, value),
    createControllerSetups: () => ({
      containers: [{ id: "basics", label: "Basics", kind: ContainerKind.Folder }],
      controllers: [
        numericController("behaviour.scale"),
        numericController("behaviour.opacity"),
        numericController("behaviour.bands"),
        numericController("behaviour.lineWidth"),
        numericController("behaviour.feather"),
        numericController("transform.x"),
        numericController("transform.y"),
        numericController("transform.z"),
        numericController("transform.scaleX"),
        numericController("transform.scaleY"),
        numericController("transform.width"),
        numericController("transform.height"),
        numericController("channel.circleSize"),
        valueController("behaviour.type"),
        valueController("behaviour.draw"),
        valueController("behaviour.fillStyle"),
        valueController("behaviour.mirror"),
        valueController("channel.circleColor"),
        {
          id: "channel.fitToScreen",
          label: "Fit to screen",
          kind: PropertyKind.Boolean,
          container: ContainerKind.Controller,
          animatable: false,
          read: () => false,
          write: () => undefined,
        },
      ],
    }),
  };
  return node as unknown as AnyNode;
}

export function createFakeHost(): FakeHost {
  const project = createFakeProject();
  const history = new History();
  const assets = new Map<string, MediaAsset>();
  let revision = "rev-1";
  let nextId = 1;
  const id = (prefix: string) => `${prefix}_${nextId++}`;

  const findNode = (nodeId: string) =>
    project.nodes.find((node) => node.id === nodeId);
  const findLayer = (layerId: string) =>
    project.layers.find((layer) => layer.id === layerId);
  const layerOfNode = (nodeId: string) =>
    project.layers.find((layer) => layer.nodeIds.includes(nodeId));

  const host: FakeHost = {
    project,
    history,
    assets: {
      record: (assetId: string) => assets.get(assetId) ?? null,
      register: (asset: MediaAsset) => {
        assets.set(asset.id, asset);
      },
      load: async () => null,
      addImage: (name: string, url: string, width: number, height: number) => {
        const asset: MediaAsset = { id: id("asset"), name, kind: "image", url, width, height };
        assets.set(asset.id, asset);
        return asset;
      },
      addVideo: (name: string, url: string, width = 0, height = 0) => {
        const asset: MediaAsset = { id: id("asset"), name, kind: "video", url, width, height };
        assets.set(asset.id, asset);
        return asset;
      },
    } as unknown as CommandHost["assets"],
    revision: () => revision,
    registryVersion: () => "test-registry",
    setRevision: (value) => {
      revision = value;
    },
    findNode,
    findLayer,
    layerOfNode,
    addNode: (kind, name, layerId, configure) => {
      const node = makeNode(project, id("node"), kind, name);
      configure?.(node);
      project.nodes.push(node);
      const layer = layerId ? findLayer(layerId) : undefined;
      if (layer) layer.nodeIds.push(node.id);
      history.push({
        label: `add ${name}`,
        undo: () => {
          project.nodes = project.nodes.filter((entry) => entry.id !== node.id);
          if (layer) layer.nodeIds = layer.nodeIds.filter((entry) => entry !== node.id);
        },
        redo: () => {
          project.nodes.push(node);
          if (layer && !layer.nodeIds.includes(node.id)) layer.nodeIds.push(node.id);
        },
      });
      return node;
    },
    addAsset: (name, kind, url, width, height) => {
      const asset: MediaAsset = {
        id: id("asset"),
        name,
        kind,
        url,
        width: width ?? 0,
        height: height ?? 0,
      };
      project.assets.push(asset);
      assets.set(asset.id, asset);
      return asset;
    },
    deleteNode: (nodeId) => {
      const node = findNode(nodeId);
      if (!node) return false;
      const index = project.nodes.indexOf(node);
      project.nodes.splice(index, 1);
      for (const layer of project.layers) {
        layer.nodeIds = layer.nodeIds.filter((entry) => entry !== node.id);
      }
      history.push({
        label: "remove node",
        undo: () => project.nodes.splice(index, 0, node),
        redo: () => {
          project.nodes = project.nodes.filter((entry) => entry.id !== node.id);
        },
      });
      return true;
    },
    duplicateNode: (nodeId, layerId, name) => {
      const source = findNode(nodeId);
      if (!source) return null;
      return host.addNode(source.kind, name ?? `${source.name} copy`, layerId ?? undefined);
    },
    moveNodeToLayer: (nodeId, layerId, targetNodeId, after) => {
      const layer = findLayer(layerId);
      const node = findNode(nodeId);
      if (!layer || !node) return false;
      for (const entry of project.layers) {
        entry.nodeIds = entry.nodeIds.filter((id) => id !== nodeId);
      }
      const index = targetNodeId ? layer.nodeIds.indexOf(targetNodeId) : -1;
      if (index >= 0) layer.nodeIds.splice(after ? index + 1 : index, 0, nodeId);
      else layer.nodeIds.push(nodeId);
      return true;
    },
    deleteLayer: (layerId) => {
      const index = project.layers.findIndex((layer) => layer.id === layerId);
      if (index < 0) return false;
      project.layers.splice(index, 1);
      return true;
    },
    bindAnalyzer: (node, analyzerId) => {
      for (const analyzer of project.analyzers) {
        analyzer.users = analyzer.users.filter((id) => id !== node.id);
      }
      node.analyzerId = analyzerId;
      const analyzer = project.analyzers.find((entry) => entry.id === analyzerId);
      if (analyzer && !analyzer.users.includes(node.id)) analyzer.users.push(node.id);
    },
    removeEffect: (effect) => {
      const index = project.effects.indexOf(effect);
      if (index < 0) return;
      project.effects.splice(index, 1);
      history.push({
        label: "remove effect",
        undo: () => project.effects.splice(index, 0, effect),
        redo: () => {
          project.effects = project.effects.filter((entry) => entry !== effect);
        },
      });
    },
    deleteAnalyzer: (analyzer) => {
      const index = project.analyzers.indexOf(analyzer);
      if (index < 0) return false;
      project.analyzers.splice(index, 1);
      return true;
    },
    deleteAutomation: (automation) => {
      const index = project.automations.indexOf(automation);
      if (index < 0) return;
      project.automations.splice(index, 1);
      history.push({
        label: "remove automation",
        undo: () => project.automations.splice(index, 0, automation),
        redo: () => {
          project.automations = project.automations.filter((entry) => entry !== automation);
        },
      });
    },
    ensureAudioImpactNormaliser: () => undefined,
    refreshAll: () => undefined,
    refreshNode: () => undefined,
    refreshProject: () => undefined,
    refreshEffects: () => undefined,
    refreshAnalyzers: () => undefined,
    refreshAutomations: () => undefined,
    refreshAssets: () => undefined,
    select: () => undefined,
    setStatus: () => undefined,
    newId: id,
  };
  return host;
}
