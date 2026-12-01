/**
 * AI Editor Command API — project/layer/node executors.
 *
 * The executors intentionally delegate to the editor's existing mutations
 * (`addNodeOfKind`, `deleteSelected`, `duplicateNode`, `moveNodeToLayer`, ...)
 * through `CommandHost`. This keeps rendering, analyzer ownership, selection,
 * history and UI refresh behavior identical to manual editing.
 *
 * `src/ai/commands.ts` owns validation/id resolution/transactions; `main.ts`
 * only supplies the live editor context.
 */
import {
  createEffect,
  definitionsFor,
  effectOrder,
  GLOBAL_TARGET,
  type EffectInstance,
  type EffectValue,
} from "../domain/effects";
import {
  assignUser,
  createAnalyzer,
  detachUser,
  restoreOwnership,
  snapshotOwnership,
  type Analyzer,
} from "../domain/analyzers";
import { EASING_OPTIONS } from "../domain/easing";
import type { AnyNode } from "../domain/nodes";
import type {
  AssetStore,
  CompositionLayer,
  MediaAsset,
  Project,
} from "../domain/project";
import type { History } from "../domain/undo";
import { NodeKind } from "../domain/types";
import type {
  AudioImpactSettings,
  Automation,
  Keyframe,
} from "../domain/types";
import { HistoryTransaction } from "./transaction";
import {
  compositionIssueKey,
  validateCommandBatch,
  validateComposition,
  type RefKind,
} from "./validate";
import type {
  AnalyzerBindCommand,
  AnalyzerCreateCommand,
  AnalyzerDeleteCommand,
  AnalyzerUpdateCommand,
  AssetImportCommand,
  AssetRemoveCommand,
  AutomationCreateCommand,
  AutomationDeleteCommand,
  AutomationPatch,
  AutomationTarget,
  AutomationUpdateCommand,
  ClientId,
  CommandBatch,
  CommandError,
  CommandResult,
  EditorMutationCommand,
  EffectCreateCommand,
  EffectDeleteCommand,
  EffectPatch,
  EffectReorderCommand,
  EffectTarget,
  EffectUpdateCommand,
  IdRef,
  LayerCreateCommand,
  LayerDeleteCommand,
  LayerMoveNodeCommand,
  LayerPatch,
  LayerReorderCommand,
  LayerUpdateCommand,
  NodeBasePatch,
  NodeCreateCommand,
  NodeDeleteCommand,
  NodeDuplicateCommand,
  NodePropertyPatch,
  NodeReorderCommand,
  NodeSetPropsCommand,
  NodeUpdateCommand,
  ProjectPatch,
  ProjectUpdateCommand,
  ValidationIssue,
  ValidationReport,
} from "./command-types";

export interface CommandHost {
  project: Project;
  assets: AssetStore;
  history: History;
  /** Cheap content fingerprint used for stale-plan checks. */
  revision(): string;
  /** Optional; when present, plans must target this registry version. */
  registryVersion?(): string | null;
  findNode(id: string): AnyNode | undefined;
  findLayer(id: string): CompositionLayer | undefined;
  layerOfNode(nodeId: string): CompositionLayer | undefined;
  addNode(
    kind: NodeKind,
    name: string,
    layerId: string | undefined,
    configure?: (node: AnyNode) => void,
  ): AnyNode;
  addAsset(
    name: string,
    kind: MediaAsset["kind"],
    url: string,
    width?: number,
    height?: number,
  ): MediaAsset;
  deleteNode(nodeId: string): boolean;
  duplicateNode(nodeId: string, layerId: string | null, name?: string): AnyNode | null;
  moveNodeToLayer(
    nodeId: string,
    layerId: string,
    targetNodeId: string | null,
    after: boolean,
  ): boolean;
  deleteLayer(layerId: string): boolean;
  bindAnalyzer(node: AnyNode, analyzerId: string | null): void;
  removeEffect(effect: EffectInstance): void;
  deleteAnalyzer(analyzer: Analyzer): boolean;
  deleteAutomation(automation: Automation): void;
  ensureAudioImpactNormaliser(): void;
  refreshAll(): void;
  refreshNode(node: AnyNode): void;
  refreshProject(): void;
  refreshEffects(): void;
  refreshAnalyzers(): void;
  refreshAutomations(): void;
  refreshAssets(): void;
  select(nodeId: string | null): void;
  setStatus(message: string): void;
  newId(prefix: string): string;
}

export class CommandExecutionError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly commandId?: string,
    readonly path?: string,
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
    this.name = "CommandExecutionError";
  }
}

interface ExecutionContext {
  host: CommandHost;
  idMap: Record<ClientId, string>;
  affected: Set<string>;
  applied: string[];
}

let installedHost: CommandHost | null = null;

/** Called once by `main.ts` after the editor globals exist. */
export function installCommandHost(host: CommandHost): void {
  installedHost = host;
}

export function getCommandHost(): CommandHost {
  if (!installedHost) {
    throw new CommandExecutionError(
      "HOST_NOT_READY",
      "The editor command host has not been installed yet.",
    );
  }
  return installedHost;
}

function commandIdOf(command: { id?: string }, index: number): string {
  return command.id ?? `cmd-${index + 1}`;
}

function resolveLayerId(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): string {
  const id = idMap[ref] ?? ref;
  const layer = host.findLayer(id);
  if (!layer) {
    throw new CommandExecutionError(
      "LAYER_NOT_FOUND",
      `Layer "${ref}" does not exist.`,
      commandId,
      "layerId",
    );
  }
  return layer.id;
}

function resolveNodeId(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): string {
  const id = idMap[ref] ?? ref;
  if (!host.findNode(id)) {
    throw new CommandExecutionError(
      "NODE_NOT_FOUND",
      `Node "${ref}" does not exist.`,
      commandId,
      "nodeId",
    );
  }
  return id;
}

function setRef(
  context: ExecutionContext,
  ref: ClientId | undefined,
  realId: string,
  commandId: string,
): void {
  if (!ref) return;
  if (context.idMap[ref]) {
    throw new CommandExecutionError(
      "DUPLICATE_REF",
      `The command ref "${ref}" was already created in this batch.`,
      commandId,
      "ref",
    );
  }
  context.idMap[ref] = realId;
}

function controllerOf(node: AnyNode, id: string) {
  return node.createControllerSetups().controllers.find((entry) => entry.id === id);
}

function applyNodePropsDirect(
  node: AnyNode,
  props: Record<string, EffectValue> | undefined,
  mapping: Record<string, number> | undefined,
): void {
  if (props) {
    for (const [id, value] of Object.entries(props)) {
      const controller = controllerOf(node, id);
      if (!controller) {
        throw new CommandExecutionError(
          "PROPERTY_NOT_FOUND",
          `Node "${node.name}" has no controller "${id}".`,
          undefined,
          id,
        );
      }
      if (controller.disabled) {
        throw new CommandExecutionError(
          "PROPERTY_DISABLED",
          `Controller "${id}" is not backed by the editor and cannot be set.`,
          undefined,
          id,
        );
      }
      controller.write(value);
    }
  }
  if (mapping) {
    const paths = new Set(node.animatablePaths());
    for (const [path, value] of Object.entries(mapping)) {
      if (!paths.has(path)) {
        throw new CommandExecutionError(
          "PATH_NOT_ANIMATABLE",
          `Node "${node.name}" has no animatable path "${path}".`,
          undefined,
          path,
        );
      }
      node.objectMapping.set(path, Number(value));
    }
  }
}

type NodeChange = {
  before: unknown;
  after: unknown;
  apply: (value: unknown) => void;
};

function applyNodePatch(
  host: CommandHost,
  node: AnyNode,
  patch: NodeBasePatch & NodePropertyPatch,
): boolean {
  const changes: NodeChange[] = [];
  const baseKeys: (keyof NodeBasePatch)[] = [
    "name",
    "start",
    "duration",
    "visible",
    "z",
    "trackRow",
    "solo",
    "shy",
    "ignoreTimeSpan",
  ];
  for (const key of baseKeys) {
    if (patch[key] === undefined) continue;
    const before = (node as unknown as Record<string, unknown>)[key];
    const after = patch[key];
    changes.push({
      before,
      after,
      apply: (value) => {
        (node as unknown as Record<string, unknown>)[key] = value;
      },
    });
  }
  if (patch.analyzerId !== undefined) {
    const before = node.analyzerId;
    const after = patch.analyzerId;
    changes.push({
      before,
      after,
      apply: (value) => host.bindAnalyzer(node, value as string | null),
    });
  }
  if (patch.props) {
    for (const [id, value] of Object.entries(patch.props)) {
      const controller = controllerOf(node, id);
      if (!controller) {
        throw new CommandExecutionError(
          "PROPERTY_NOT_FOUND",
          `Node "${node.name}" has no controller "${id}".`,
          undefined,
          id,
        );
      }
      if (controller.disabled) {
        throw new CommandExecutionError(
          "PROPERTY_DISABLED",
          `Controller "${id}" is not backed by the editor and cannot be set.`,
          undefined,
          id,
        );
      }
      const before = controller.read();
      changes.push({
        before,
        after: value,
        apply: (next) => controller.write(next as number | string | boolean),
      });
    }
  }
  if (patch.mapping) {
    const paths = new Set(node.animatablePaths());
    for (const [path, value] of Object.entries(patch.mapping)) {
      if (!paths.has(path)) {
        throw new CommandExecutionError(
          "PATH_NOT_ANIMATABLE",
          `Node "${node.name}" has no animatable path "${path}".`,
          undefined,
          path,
        );
      }
      const before = node.objectMapping.get(path);
      changes.push({
        before,
        after: value,
        apply: (next) => {
          if (next === undefined) node.objectMapping.delete(path);
          else node.objectMapping.set(path, Number(next));
        },
      });
    }
  }
  if (changes.length === 0) return false;

  const apply = (which: "before" | "after"): void => {
    for (const change of changes) {
      change.apply(which === "before" ? change.before : change.after);
    }
    host.refreshNode(node);
  };
  apply("after");
  host.history.push({
    label: `update ${String(patch.name ?? node.name)}`,
    undo: () => apply("before"),
    redo: () => apply("after"),
  });
  return true;
}

type ProjectChange = {
  before: unknown;
  after: unknown;
  apply: (value: unknown) => void;
};

function applyProjectPatch(host: CommandHost, patch: ProjectPatch): void {
  const project = host.project;
  const changes: ProjectChange[] = [];
  const scalarKeys: (keyof ProjectPatch)[] = [
    "name",
    "width",
    "height",
    "fps",
    "bpm",
    "duration",
    "background",
    "creatorNote",
    "volume",
    "muted",
    "spectrumLayerColorMode",
    "spectrumLayerColorShift",
  ];
  if (patch.width !== undefined && (!Number.isFinite(patch.width) || patch.width < 16)) {
    throw new CommandExecutionError("INVALID_WIDTH", "Project width must be at least 16.");
  }
  if (patch.height !== undefined && (!Number.isFinite(patch.height) || patch.height < 16)) {
    throw new CommandExecutionError("INVALID_HEIGHT", "Project height must be at least 16.");
  }
  if (patch.fps !== undefined && (!Number.isFinite(patch.fps) || patch.fps < 1)) {
    throw new CommandExecutionError("INVALID_FPS", "Project fps must be at least 1.");
  }
  if (patch.duration !== undefined && (!Number.isFinite(patch.duration) || patch.duration <= 0)) {
    throw new CommandExecutionError("INVALID_DURATION", "Project duration must be positive.");
  }
  if (patch.bpm !== undefined && (!Number.isFinite(patch.bpm) || patch.bpm < 1)) {
    throw new CommandExecutionError("INVALID_BPM", "Project bpm must be positive.");
  }
  if (patch.globals && patch.globals.length !== project.globals.length) {
    throw new CommandExecutionError(
      "INVALID_GLOBALS",
      `Project globals must have ${project.globals.length} entries.`,
    );
  }
  for (const key of scalarKeys) {
    if (patch[key] === undefined) continue;
    const before = (project as unknown as Record<string, unknown>)[key];
    const after = patch[key];
    changes.push({
      before,
      after,
      apply: (value) => {
        (project as unknown as Record<string, unknown>)[key] = value;
      },
    });
  }
  if (patch.globals) {
    const before = [...project.globals];
    const after = [...patch.globals];
    changes.push({
      before,
      after,
      apply: (value) => {
        project.globals = [...(value as number[])];
      },
    });
  }
  if (patch.audioSettings) {
    const before = { ...project.audioSettings };
    const after = { ...project.audioSettings, ...patch.audioSettings };
    changes.push({
      before,
      after,
      apply: (value) => {
        project.audioSettings = { ...(value as Project["audioSettings"]) };
      },
    });
  }
  if (changes.length === 0) return;
  const apply = (which: "before" | "after"): void => {
    for (const change of changes) {
      change.apply(which === "before" ? change.before : change.after);
    }
    host.refreshProject();
  };
  apply("after");
  host.history.push({
    label: "update composition",
    undo: () => apply("before"),
    redo: () => apply("after"),
  });
}

function cloneLayerCamera(value: CompositionLayer["camera"]) {
  return value ? { ...value } : undefined;
}

function cloneLayerTransform(value: CompositionLayer["transform"]) {
  return value
    ? {
        position: [...value.position] as [number, number, number],
        rotation: [...value.rotation] as [number, number, number],
        scale: [...value.scale] as [number, number, number],
      }
    : undefined;
}

function applyLayerPatch(host: CommandHost, layer: CompositionLayer, patch: LayerPatch): void {
  const changes: Array<{ before: unknown; after: unknown; apply: (value: unknown) => void }> = [];
  if (patch.name !== undefined) {
    const before = layer.name;
    changes.push({
      before,
      after: patch.name,
      apply: (value) => {
        layer.name = String(value);
      },
    });
  }
  if (patch.enabled !== undefined) {
    const before = layer.enabled;
    changes.push({
      before,
      after: patch.enabled,
      apply: (value) => {
        layer.enabled = Boolean(value);
      },
    });
  }
  if (patch.renderToBuffer !== undefined) {
    const before = layer.renderToBuffer;
    changes.push({
      before,
      after: patch.renderToBuffer,
      apply: (value) => {
        layer.renderToBuffer = Boolean(value);
      },
    });
  }
  if (patch.audioAnalyzer !== undefined) {
    const before = layer.audioAnalyzer ?? null;
    changes.push({
      before,
      after: patch.audioAnalyzer,
      apply: (value) => {
        layer.audioAnalyzer = value as string | null;
      },
    });
  }
  if (patch.camera !== undefined) {
    const before = cloneLayerCamera(layer.camera);
    const after = cloneLayerCamera(patch.camera);
    changes.push({
      before,
      after,
      apply: (value) => {
        const camera = value as CompositionLayer["camera"];
        if (camera) layer.camera = camera;
        else delete layer.camera;
      },
    });
  }
  if (patch.transform !== undefined) {
    const before = cloneLayerTransform(layer.transform);
    const after = cloneLayerTransform(patch.transform);
    changes.push({
      before,
      after,
      apply: (value) => {
        const transform = value as CompositionLayer["transform"];
        if (transform) layer.transform = transform;
        else delete layer.transform;
      },
    });
  }
  if (changes.length === 0) return;
  const apply = (which: "before" | "after"): void => {
    for (const change of changes) {
      change.apply(which === "before" ? change.before : change.after);
    }
    host.refreshAll();
  };
  apply("after");
  host.history.push({
    label: `update ${layer.name}`,
    undo: () => apply("before"),
    redo: () => apply("after"),
  });
}

function uniqueLayerName(project: Project, requested: string): string {
  const base = requested.trim() || "Layer";
  if (!project.layers.some((entry) => entry.name === base)) return base;
  let index = 2;
  while (project.layers.some((entry) => entry.name === `${base} ${index}`)) index += 1;
  return `${base} ${index}`;
}

function executeProjectUpdate(
  command: ProjectUpdateCommand,
  context: ExecutionContext,
): void {
  applyProjectPatch(context.host, command.patch);
}

function executeLayerCreate(
  command: LayerCreateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const layer: CompositionLayer = {
    id: host.newId("layer"),
    name: uniqueLayerName(host.project, command.name),
    nodeIds: [],
    enabled: command.enabled ?? true,
    renderToBuffer: command.renderToBuffer ?? false,
    audioAnalyzer: command.audioAnalyzer ?? null,
    camera: cloneLayerCamera(command.camera),
    transform: cloneLayerTransform(command.transform),
  };
  const index = host.project.layers.length;
  const add = (): void => {
    if (!host.project.layers.includes(layer)) host.project.layers.splice(index, 0, layer);
    host.refreshAll();
  };
  add();
  host.history.push({
    label: `create ${layer.name}`,
    undo: () => {
      host.project.layers = host.project.layers.filter((entry) => entry !== layer);
      host.refreshAll();
    },
    redo: add,
  });
  setRef(context, command.ref, layer.id, commandId);
  context.affected.add(layer.id);
}

function executeLayerUpdate(
  command: LayerUpdateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const layerId = resolveLayerId(host, command.layerId, context.idMap, commandId);
  const layer = host.findLayer(layerId);
  if (!layer) {
    throw new CommandExecutionError("LAYER_NOT_FOUND", `Layer "${layerId}" does not exist.`, commandId);
  }
  applyLayerPatch(host, layer, command.patch);
  context.affected.add(layer.id);
}

function executeLayerDelete(
  command: LayerDeleteCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const layerId = resolveLayerId(host, command.layerId, context.idMap, commandId);
  const layer = host.findLayer(layerId);
  if (!layer) {
    throw new CommandExecutionError("LAYER_NOT_FOUND", `Layer "${layerId}" does not exist.`, commandId);
  }
  if (layer.nodeIds.length > 0 && !command.deleteItems) {
    throw new CommandExecutionError(
      "LAYER_NOT_EMPTY",
      `Layer "${layer.name}" has ${layer.nodeIds.length} item(s); pass deleteItems:true to remove them.`,
      commandId,
      "deleteItems",
    );
  }
  const nodeIds = [...layer.nodeIds];
  if (!host.deleteLayer(layer.id)) {
    throw new CommandExecutionError("LAYER_DELETE_FAILED", `Could not delete "${layer.name}".`, commandId);
  }
  context.affected.add(layer.id);
  for (const nodeId of nodeIds) context.affected.add(nodeId);
}

function executeLayerReorder(
  command: LayerReorderCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const layerId = resolveLayerId(host, command.layerId, context.idMap, commandId);
  const before = host.project.layers.map((layer) => layer.id);
  const from = before.indexOf(layerId);
  if (from < 0) {
    throw new CommandExecutionError("LAYER_NOT_FOUND", `Layer "${layerId}" does not exist.`, commandId);
  }
  const [layer] = host.project.layers.splice(from, 1);
  let insert: number;
  if (command.index !== undefined) {
    insert = Math.max(0, Math.min(host.project.layers.length, Math.round(command.index)));
  } else {
    const targetRef = command.beforeId ?? command.afterId;
    if (!targetRef) {
      throw new CommandExecutionError(
        "REORDER_TARGET_REQUIRED",
        "layer.reorder needs beforeId, afterId or index.",
        commandId,
      );
    }
    const targetId = resolveLayerId(host, targetRef, context.idMap, commandId);
    const targetIndex = host.project.layers.findIndex((entry) => entry.id === targetId);
    if (targetIndex < 0) {
      throw new CommandExecutionError("LAYER_NOT_FOUND", `Layer "${targetId}" does not exist.`, commandId);
    }
    insert = command.afterId ? targetIndex + 1 : targetIndex;
  }
  host.project.layers.splice(insert, 0, layer);
  const after = host.project.layers.map((entry) => entry.id);
  const order = (ids: string[]): void => {
    host.project.layers.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
    host.refreshAll();
  };
  order(after);
  host.history.push({
    label: `reorder ${layer.name}`,
    undo: () => order(before),
    redo: () => order(after),
  });
  context.affected.add(layer.id);
}

function executeLayerMoveNode(
  command: LayerMoveNodeCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  const layerId = resolveLayerId(host, command.layerId, context.idMap, commandId);
  if (!host.moveNodeToLayer(nodeId, layerId, null, false)) {
    throw new CommandExecutionError(
      "NODE_MOVE_FAILED",
      `Could not move node "${nodeId}" to layer "${layerId}".`,
      commandId,
    );
  }
  context.affected.add(nodeId);
  context.affected.add(layerId);
}

function executeNodeCreate(
  command: NodeCreateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  if (command.layerId) {
    resolveLayerId(host, command.layerId, context.idMap, commandId);
  }
  let created: AnyNode | null = null;
  const layerId = command.layerId
    ? resolveLayerId(host, command.layerId, context.idMap, commandId)
    : undefined;
  const asset = command.assetId
    ? resolveAsset(host, command.assetId, context.idMap, commandId)
    : null;
  const node = host.addNode(command.kind, command.name, layerId, (candidate) => {
    created = candidate;
    if (asset) {
      if (command.kind === NodeKind.Media) {
        if (asset.kind !== "image") {
          throw new CommandExecutionError(
            "ASSET_KIND_MISMATCH",
            `Image nodes need an image asset; "${asset.name}" is a ${asset.kind}.`,
            commandId,
            "assetId",
          );
        }
        (candidate as unknown as { assetId?: string }).assetId = asset.id;
      } else if (VIDEO_KINDS.has(command.kind)) {
        if (asset.kind !== "video") {
          throw new CommandExecutionError(
            "ASSET_KIND_MISMATCH",
            `Video nodes need a video asset; "${asset.name}" is a ${asset.kind}.`,
            commandId,
            "assetId",
          );
        }
        const source = candidate
          .createControllerSetups()
          .controllers.find((entry) => entry.id === "media.src");
        if (source) source.write(asset.url);
        else (candidate as unknown as { src?: string }).src = asset.url;
      } else {
        throw new CommandExecutionError(
          "ASSET_NODE_UNSUPPORTED",
          `Node kind "${command.kind}" does not consume a media asset.`,
          commandId,
          "assetId",
        );
      }
    }
    applyNodePropsDirect(candidate, command.props, command.mapping);
  });
  if (!created) {
    throw new CommandExecutionError("NODE_CREATE_FAILED", `Could not create "${command.name}".`, commandId);
  }
  setRef(context, command.ref, node.id, commandId);
  context.affected.add(node.id);
  if (
    command.start !== undefined ||
    command.duration !== undefined ||
    command.analyzerId !== undefined
  ) {
    applyNodePatch(host, node, {
      start: command.start,
      duration: command.duration,
      analyzerId: command.analyzerId,
    });
  }
}

function executeNodeUpdate(
  command: NodeUpdateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  const node = host.findNode(nodeId);
  if (!node) {
    throw new CommandExecutionError("NODE_NOT_FOUND", `Node "${nodeId}" does not exist.`, commandId);
  }
  applyNodePatch(host, node, command.patch);
  context.affected.add(node.id);
}

function executeNodeSetProps(
  command: NodeSetPropsCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  const node = host.findNode(nodeId);
  if (!node) {
    throw new CommandExecutionError("NODE_NOT_FOUND", `Node "${nodeId}" does not exist.`, commandId);
  }
  applyNodePatch(host, node, { props: command.props, mapping: command.mapping });
  context.affected.add(node.id);
}

function executeNodeDelete(
  command: NodeDeleteCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  if (!host.deleteNode(nodeId)) {
    throw new CommandExecutionError("NODE_DELETE_FAILED", `Could not delete node "${nodeId}".`, commandId);
  }
  context.affected.add(nodeId);
}

function executeNodeDuplicate(
  command: NodeDuplicateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  const layerId = command.layerId
    ? resolveLayerId(host, command.layerId, context.idMap, commandId)
    : null;
  const copy = host.duplicateNode(nodeId, layerId, command.name);
  if (!copy) {
    throw new CommandExecutionError("NODE_DUPLICATE_FAILED", `Could not duplicate "${nodeId}".`, commandId);
  }
  setRef(context, command.ref, copy.id, commandId);
  context.affected.add(copy.id);
}

function executeNodeReorder(
  command: NodeReorderCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const nodeId = resolveNodeId(host, command.nodeId, context.idMap, commandId);
  const node = host.findNode(nodeId);
  if (!node) {
    throw new CommandExecutionError("NODE_NOT_FOUND", `Node "${nodeId}" does not exist.`, commandId);
  }
  const layer = host.layerOfNode(nodeId);
  if (!layer) {
    throw new CommandExecutionError("LAYER_NOT_FOUND", `Node "${nodeId}" is not in a layer.`, commandId);
  }

  let targetNodeId: string | null = null;
  let after = false;
  if (command.beforeId || command.afterId) {
    const targetRef = command.beforeId ?? command.afterId;
    const targetId = resolveNodeId(host, targetRef as IdRef, context.idMap, commandId);
    if (targetId === nodeId) {
      throw new CommandExecutionError("REORDER_SELF", "Cannot reorder a node relative to itself.", commandId);
    }
    targetNodeId = targetId;
    after = Boolean(command.afterId);
  } else if (command.index !== undefined) {
    const index = Math.max(0, Math.round(command.index));
    targetNodeId = layer.nodeIds[index] ?? null;
    if (targetNodeId === nodeId) {
      targetNodeId = layer.nodeIds[index + 1] ?? null;
      after = false;
    }
    if (targetNodeId === null) after = false;
  } else {
    throw new CommandExecutionError(
      "REORDER_TARGET_REQUIRED",
      "node.reorder needs beforeId, afterId or index.",
      commandId,
    );
  }

  if (!host.moveNodeToLayer(nodeId, layer.id, targetNodeId, after)) {
    throw new CommandExecutionError("NODE_REORDER_FAILED", `Could not reorder "${nodeId}".`, commandId);
  }
  context.affected.add(nodeId);
}

function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function replaceObject<T extends object>(target: T, source: T): void {
  const record = target as unknown as Record<string, unknown>;
  for (const key of Object.keys(record)) delete record[key];
  Object.assign(target, cloneJson(source));
}

function resolveEffect(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): EffectInstance {
  const id = idMap[ref] ?? ref;
  const effect = host.project.effects.find((entry) => entry.id === id);
  if (!effect) {
    throw new CommandExecutionError(
      "EFFECT_NOT_FOUND",
      `Effect "${ref}" does not exist.`,
      commandId,
      "effectId",
    );
  }
  return effect;
}

function resolveAnalyzer(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): Analyzer {
  const id = idMap[ref] ?? ref;
  const analyzer = host.project.analyzers.find((entry) => entry.id === id);
  if (!analyzer) {
    throw new CommandExecutionError(
      "ANALYZER_NOT_FOUND",
      `Analyzer "${ref}" does not exist.`,
      commandId,
      "analyzerId",
    );
  }
  return analyzer;
}

function resolveAsset(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): MediaAsset {
  const id = idMap[ref] ?? ref;
  const asset =
    host.project.assets.find((entry) => entry.id === id) ??
    host.assets.record(id);
  if (!asset) {
    throw new CommandExecutionError(
      "ASSET_NOT_FOUND",
      `Asset "${ref}" does not exist.`,
      commandId,
      "assetId",
    );
  }
  return asset;
}

function resolveAutomation(
  host: CommandHost,
  ref: IdRef,
  idMap: Record<ClientId, string>,
  commandId: string,
): Automation {
  const id = idMap[ref] ?? ref;
  const automation = host.project.automations.find((entry) => entry.id === id);
  if (!automation) {
    throw new CommandExecutionError(
      "AUTOMATION_NOT_FOUND",
      `Automation "${ref}" does not exist.`,
      commandId,
      "automationId",
    );
  }
  return automation;
}

function resolveEffectTargets(
  host: CommandHost,
  targets: readonly EffectTarget[],
  idMap: Record<ClientId, string>,
  commandId: string,
): string[] {
  const resolved: string[] = [];
  for (const target of targets) {
    if (target === "global") {
      resolved.push(GLOBAL_TARGET);
      continue;
    }
    resolved.push(resolveLayerId(host, target, idMap, commandId));
  }
  const unique = [...new Set(resolved)];
  if (unique.length === 0) {
    throw new CommandExecutionError(
      "EFFECT_TARGET_REQUIRED",
      "An effect needs at least one target (global or a composition layer).",
      commandId,
      "targets",
    );
  }
  return unique;
}

function validateEffectParams(
  type: string,
  params: Record<string, EffectValue>,
): void {
  const definition = definitionsFor(type);
  if (!definition || !definition.implemented) {
    throw new CommandExecutionError(
      "EFFECT_NOT_IMPLEMENTED",
      `Effect "${type}" is not implemented in this editor.`,
      undefined,
      "type",
    );
  }
  for (const [key, value] of Object.entries(params)) {
    const spec = definition.params.find((entry) => entry.key === key);
    if (!spec) {
      throw new CommandExecutionError(
        "EFFECT_PARAM_UNKNOWN",
        `Effect "${type}" has no parameter "${key}".`,
        undefined,
        key,
      );
    }
    const kind = spec.kind ?? "number";
    if (kind === "number") {
      if (typeof value !== "number" || !Number.isFinite(value)) {
        throw new CommandExecutionError(
          "EFFECT_PARAM_INVALID",
          `Effect parameter "${key}" must be a finite number.`,
          undefined,
          key,
        );
      }
      if (value < spec.min || value > spec.max) {
        throw new CommandExecutionError(
          "EFFECT_PARAM_RANGE",
          `Effect parameter "${key}" must be between ${spec.min} and ${spec.max}.`,
          undefined,
          key,
        );
      }
    } else if (kind === "boolean") {
      if (typeof value !== "boolean") {
        throw new CommandExecutionError(
          "EFFECT_PARAM_INVALID",
          `Effect parameter "${key}" must be a boolean.`,
          undefined,
          key,
        );
      }
    } else if (kind === "select") {
      if (
        typeof value !== "string" ||
        (spec.options && !spec.options.includes(value))
      ) {
        throw new CommandExecutionError(
          "EFFECT_PARAM_INVALID",
          `Effect parameter "${key}" is not one of its options.`,
          undefined,
          key,
        );
      }
    } else if (typeof value !== "string") {
      throw new CommandExecutionError(
        "EFFECT_PARAM_INVALID",
        `Effect parameter "${key}" must be a string.`,
        undefined,
        key,
      );
    }
  }
}

function validateEffectTime(value: [number, number] | null | undefined): void {
  if (!value) return;
  if (
    !Array.isArray(value) ||
    value.length !== 2 ||
    !value.every((entry) => Number.isFinite(entry)) ||
    value[1] < value[0]
  ) {
    throw new CommandExecutionError(
      "EFFECT_TIME_INVALID",
      "Effect time must be [start, end] with end >= start.",
      undefined,
      "time",
    );
  }
}

function executeEffectCreate(
  command: EffectCreateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const targets = resolveEffectTargets(host, command.targets, context.idMap, commandId);
  const effect = createEffect(command.type, targets, () => host.newId("effect"));
  if (!effect) {
    throw new CommandExecutionError(
      "EFFECT_NOT_IMPLEMENTED",
      `Effect "${command.type}" is not implemented in this editor.`,
      commandId,
      "type",
    );
  }
  if (command.name !== undefined) effect.name = command.name;
  if (command.enabled !== undefined) effect.enabled = command.enabled;
  if (command.time !== undefined) {
    validateEffectTime(command.time);
    effect.time = command.time;
  }
  if (command.ignoreTimeSpan !== undefined) {
    effect.ignoreTimeSpan = command.ignoreTimeSpan;
  }
  if (command.params) {
    validateEffectParams(effect.type, command.params);
    Object.assign(effect.params, command.params);
  }
  const index = host.project.effects.length;
  host.project.effects.push(effect);
  host.refreshEffects();
  host.history.push({
    label: `add ${effect.name}`,
    undo: () => {
      host.project.effects = host.project.effects.filter((entry) => entry !== effect);
      host.refreshEffects();
    },
    redo: () => {
      if (!host.project.effects.includes(effect)) {
        host.project.effects.splice(
          Math.min(index, host.project.effects.length),
          0,
          effect,
        );
      }
      host.refreshEffects();
    },
  });
  setRef(context, command.ref, effect.id, commandId);
  context.affected.add(effect.id);
}

function executeEffectUpdate(
  command: EffectUpdateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const effect = resolveEffect(host, command.effectId, context.idMap, commandId);
  const before = cloneJson(effect);
  const draft = cloneJson(effect);
  const patch: EffectPatch = command.patch;
  if (patch.name !== undefined) draft.name = patch.name;
  if (patch.enabled !== undefined) draft.enabled = patch.enabled;
  if (patch.ignoreTimeSpan !== undefined) draft.ignoreTimeSpan = patch.ignoreTimeSpan;
  if (patch.time !== undefined) {
    validateEffectTime(patch.time);
    draft.time = patch.time;
  }
  if (patch.targets !== undefined) {
    draft.targets = resolveEffectTargets(host, patch.targets, context.idMap, commandId);
  }
  if (patch.params !== undefined) {
    validateEffectParams(draft.type, patch.params);
    draft.params = { ...draft.params, ...patch.params };
  }
  replaceObject(effect, draft);
  host.refreshEffects();
  host.history.push({
    label: `update ${effect.name}`,
    undo: () => {
      replaceObject(effect, before);
      host.refreshEffects();
    },
    redo: () => {
      replaceObject(effect, draft);
      host.refreshEffects();
    },
  });
  context.affected.add(effect.id);
}

function executeEffectDelete(
  command: EffectDeleteCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const effect = resolveEffect(host, command.effectId, context.idMap, commandId);
  const used = host.project.automations.some(
    (automation) => (automation.connections[effect.id]?.length ?? 0) > 0,
  );
  if (used) {
    throw new CommandExecutionError(
      "EFFECT_IN_USE",
      `Effect "${effect.name}" is referenced by an automation; remove that connection first.`,
      commandId,
      "effectId",
    );
  }
  host.removeEffect(effect);
  context.affected.add(effect.id);
}

function executeEffectReorder(
  command: EffectReorderCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const effect = resolveEffect(host, command.effectId, context.idMap, commandId);
  const target =
    command.target === "global"
      ? GLOBAL_TARGET
      : resolveLayerId(host, command.target, context.idMap, commandId);
  if (!effect.targets.includes(target)) {
    throw new CommandExecutionError(
      "EFFECT_TARGET_MISSING",
      `Effect "${effect.name}" does not target that chain.`,
      commandId,
      "target",
    );
  }
  const before = new Map(
    host.project.effects.map((entry) => [entry.id, { ...entry.orderByTarget }]),
  );
  const chain = host.project.effects
    .filter((entry) => entry.targets.includes(target))
    .sort((a, b) => effectOrder(a, target) - effectOrder(b, target));
  const from = chain.indexOf(effect);
  if (from < 0) {
    throw new CommandExecutionError(
      "EFFECT_TARGET_MISSING",
      `Effect "${effect.name}" is not in that chain.`,
      commandId,
    );
  }
  chain.splice(from, 1);
  let insert: number;
  if (command.index !== undefined) {
    insert = Math.max(0, Math.min(chain.length, Math.round(command.index)));
  } else {
    const targetRef = command.beforeEffectId ?? command.afterEffectId;
    if (!targetRef) {
      throw new CommandExecutionError(
        "REORDER_TARGET_REQUIRED",
        "effect.reorder needs beforeEffectId, afterEffectId or index.",
        commandId,
      );
    }
    const targetEffect = resolveEffect(host, targetRef, context.idMap, commandId);
    const targetIndex = chain.indexOf(targetEffect);
    if (targetIndex < 0) {
      throw new CommandExecutionError(
        "EFFECT_TARGET_MISSING",
        `Effect "${targetEffect.name}" is not in that chain.`,
        commandId,
      );
    }
    insert = command.afterEffectId ? targetIndex + 1 : targetIndex;
  }
  chain.splice(insert, 0, effect);
  chain.forEach((entry, index) => {
    entry.orderByTarget[target] = index;
  });
  const after = new Map(
    host.project.effects.map((entry) => [entry.id, { ...entry.orderByTarget }]),
  );
  const apply = (snapshot: Map<string, Record<string, number>>): void => {
    for (const entry of host.project.effects) {
      entry.orderByTarget = { ...(snapshot.get(entry.id) ?? entry.orderByTarget) };
    }
    host.refreshEffects();
  };
  apply(after);
  host.history.push({
    label: `reorder ${effect.name}`,
    undo: () => apply(before),
    redo: () => apply(after),
  });
  context.affected.add(effect.id);
}

function analyzerFieldNames(): Set<string> {
  return new Set(Object.keys(createAnalyzer("probe", "Probe")));
}

function validateAnalyzerSettings(settings: Record<string, unknown>): void {
  const allowed = analyzerFieldNames();
  for (const key of Object.keys(settings)) {
    if (key === "id" || key === "users") {
      throw new CommandExecutionError(
        "ANALYZER_FIELD_INVALID",
        `Analyzer field "${key}" cannot be set.`,
        undefined,
        key,
      );
    }
    if (!allowed.has(key)) {
      throw new CommandExecutionError(
        "ANALYZER_FIELD_UNKNOWN",
        `Analyzer field "${key}" is not supported.`,
        undefined,
        key,
      );
    }
  }
  const range = settings.frequencyRange;
  if (
    range !== undefined &&
    (!Array.isArray(range) ||
      range.length !== 2 ||
      !range.every((entry) => Number.isFinite(entry)))
  ) {
    throw new CommandExecutionError(
      "ANALYZER_RANGE_INVALID",
      "frequencyRange must be [lowHz, highHz].",
      undefined,
      "frequencyRange",
    );
  }
}

function executeAnalyzerCreate(
  command: AnalyzerCreateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  if (command.settings) validateAnalyzerSettings(command.settings);
  const analyzer = createAnalyzer(
    host.newId("analyzer"),
    command.name || "Analyzer",
    command.settings as Parameters<typeof createAnalyzer>[2],
  );
  const index = host.project.analyzers.length;
  host.project.analyzers.push(analyzer);
  host.refreshAnalyzers();
  host.history.push({
    label: `add ${analyzer.name}`,
    undo: () => {
      host.project.analyzers = host.project.analyzers.filter(
        (entry) => entry !== analyzer,
      );
      host.refreshAnalyzers();
    },
    redo: () => {
      if (!host.project.analyzers.includes(analyzer)) {
        host.project.analyzers.splice(
          Math.min(index, host.project.analyzers.length),
          0,
          analyzer,
        );
      }
      host.refreshAnalyzers();
    },
  });
  setRef(context, command.ref, analyzer.id, commandId);
  context.affected.add(analyzer.id);
  if (command.bind && command.bind.length > 0) {
    executeAnalyzerBind(
      {
        op: "analyzer.bind",
        analyzerId: analyzer.id,
        nodeIds: command.bind,
        mode: "replace",
      },
      context,
      commandId,
    );
  }
}

function executeAnalyzerUpdate(
  command: AnalyzerUpdateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const analyzer = resolveAnalyzer(host, command.analyzerId, context.idMap, commandId);
  const before = cloneJson(analyzer);
  const draft = cloneJson(analyzer);
  if (command.name !== undefined) draft.name = command.name;
  if (command.settings) {
    validateAnalyzerSettings(command.settings);
    Object.assign(draft, cloneJson(command.settings));
  }
  replaceObject(analyzer, draft);
  host.refreshAnalyzers();
  host.history.push({
    label: `update ${analyzer.name}`,
    undo: () => {
      replaceObject(analyzer, before);
      host.refreshAnalyzers();
    },
    redo: () => {
      replaceObject(analyzer, draft);
      host.refreshAnalyzers();
    },
  });
  context.affected.add(analyzer.id);
}

function executeAnalyzerDelete(
  command: AnalyzerDeleteCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const analyzer = resolveAnalyzer(host, command.analyzerId, context.idMap, commandId);
  if (analyzer.name === "Default" || analyzer.id === "analyzer:default") {
    throw new CommandExecutionError(
      "DEFAULT_ANALYZER",
      "The Default analyzer is permanent.",
      commandId,
      "analyzerId",
    );
  }
  const used =
    analyzer.users.length > 0 ||
    host.project.layers.some((layer) => layer.audioAnalyzer === analyzer.id) ||
    host.project.automations.some(
      (automation) => automation.audioAnalyzer === analyzer.id,
    );
  if (used) {
    throw new CommandExecutionError(
      "ANALYZER_IN_USE",
      `Analyzer "${analyzer.name}" still owns items, layers or automations.`,
      commandId,
      "analyzerId",
    );
  }
  if (!host.deleteAnalyzer(analyzer)) {
    throw new CommandExecutionError(
      "ANALYZER_DELETE_FAILED",
      `Could not delete analyzer "${analyzer.name}".`,
      commandId,
    );
  }
  context.affected.add(analyzer.id);
}

function executeAnalyzerBind(
  command: AnalyzerBindCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const analyzer = resolveAnalyzer(host, command.analyzerId, context.idMap, commandId);
  const nodes = command.nodeIds.map((ref) =>
    resolveNodeId(host, ref, context.idMap, commandId),
  );
  const mode = command.mode ?? "replace";
  const beforeOwnership = snapshotOwnership(host.project.analyzers);
  const beforeNodes = new Map(nodes.map((id) => [id, host.findNode(id)?.analyzerId ?? null]));
  const apply = (ownership: Record<string, string[]>, nodeIds: Map<string, string | null>): void => {
    restoreOwnership(host.project.analyzers, ownership);
    for (const [id, analyzerId] of nodeIds) {
      const node = host.findNode(id);
      if (node) node.analyzerId = analyzerId;
    }
    host.refreshAnalyzers();
  };

  if (mode === "remove") {
    for (const nodeId of nodes) {
      if (!analyzer.users.includes(nodeId)) continue;
      detachUser(host.project.analyzers, nodeId);
      const node = host.findNode(nodeId);
      if (node) node.analyzerId = null;
    }
  } else {
    for (const nodeId of nodes) {
      assignUser(host.project.analyzers, nodeId, analyzer.id);
      const node = host.findNode(nodeId);
      if (node) node.analyzerId = analyzer.id;
    }
  }
  const afterOwnership = snapshotOwnership(host.project.analyzers);
  const afterNodes = new Map(nodes.map((id) => [id, host.findNode(id)?.analyzerId ?? null]));
  host.refreshAnalyzers();
  host.history.push({
    label: `${mode} analyzer binding`,
    undo: () => apply(beforeOwnership, beforeNodes),
    redo: () => apply(afterOwnership, afterNodes),
  });
  context.affected.add(analyzer.id);
  for (const nodeId of nodes) context.affected.add(nodeId);
}

const AUTOMATION_EASINGS = new Set<string>([
  ...EASING_OPTIONS,
  "hold",
  "ease-in",
  "ease-out",
]);

function validateKeyframes(keyframes: Keyframe[]): Keyframe[] {
  return keyframes
    .map((keyframe) => {
      if (
        !Number.isFinite(keyframe.t) ||
        keyframe.t < 0 ||
        !Number.isFinite(keyframe.value)
      ) {
        throw new CommandExecutionError(
          "KEYFRAME_INVALID",
          "Keyframes need a finite time >= 0 and a finite value.",
          undefined,
          "keyframes",
        );
      }
      if (!AUTOMATION_EASINGS.has(keyframe.easing)) {
        throw new CommandExecutionError(
          "EASING_INVALID",
          `Unknown easing "${keyframe.easing}".`,
          undefined,
          "easing",
        );
      }
      return { ...keyframe };
    })
    .sort((a, b) => a.t - b.t);
}

function validateImpact(impact: AudioImpactSettings): AudioImpactSettings {
  const numeric: [keyof AudioImpactSettings, number][] = [
    ["min", impact.min],
    ["max", impact.max],
    ["sensitivity", impact.sensitivity],
    ["smoothing", impact.smoothing],
    ["floor", impact.floor],
    ["ceiling", impact.ceiling],
  ];
  for (const [key, value] of numeric) {
    if (!Number.isFinite(value)) {
      throw new CommandExecutionError(
        "IMPACT_INVALID",
        `Audio impact "${key}" must be finite.`,
        undefined,
        String(key),
      );
    }
  }
  if (impact.smoothing < 0 || impact.smoothing > 1) {
    throw new CommandExecutionError(
      "IMPACT_INVALID",
      "Audio impact smoothing must be between 0 and 1.",
      undefined,
      "smoothing",
    );
  }
  if (impact.sensitivity < 0 || impact.sensitivity > 5) {
    throw new CommandExecutionError(
      "IMPACT_INVALID",
      "Audio impact sensitivity must be between 0 and 5.",
      undefined,
      "sensitivity",
    );
  }
  return { ...impact };
}

interface AutomationTargetFields {
  nodeId: string;
  propertyId: string;
  connections: Record<string, string[]>;
  automationConnections: Record<string, string[]>;
}

function buildAutomationTarget(
  host: CommandHost,
  target: AutomationTarget,
  variant: "number" | "color" | undefined,
  idMap: Record<ClientId, string>,
  commandId: string,
): AutomationTargetFields {
  if (target.kind === "node") {
    const nodeId = resolveNodeId(host, target.nodeId, idMap, commandId);
    const node = host.findNode(nodeId);
    if (!node) {
      throw new CommandExecutionError("NODE_NOT_FOUND", `Node "${target.nodeId}" does not exist.`, commandId);
    }
    const controller = controllerOf(node, target.propertyId);
    if (!controller) {
      throw new CommandExecutionError(
        "AUTOMATION_TARGET_INVALID",
        `Node "${node.name}" has no controller "${target.propertyId}".`,
        commandId,
        "propertyId",
      );
    }
    const numeric = node.animatablePaths().includes(target.propertyId) || controller.animatable;
    const color = controller.kind === "color";
    if (variant === "color" ? !color : !numeric) {
      throw new CommandExecutionError(
        "AUTOMATION_TARGET_INVALID",
        `Controller "${target.propertyId}" is not a valid ${variant === "color" ? "color" : "numeric"} automation target.`,
        commandId,
        "propertyId",
      );
    }
    return {
      nodeId,
      propertyId: target.propertyId,
      connections: {},
      automationConnections: {},
    };
  }
  if (target.kind === "effect") {
    const effect = resolveEffect(host, target.effectId, idMap, commandId);
    const spec = definitionsFor(effect.type)?.params.find(
      (entry) => entry.key === target.parameterId,
    );
    if (!spec) {
      throw new CommandExecutionError(
        "AUTOMATION_TARGET_INVALID",
        `Effect "${effect.name}" has no parameter "${target.parameterId}".`,
        commandId,
        "parameterId",
      );
    }
    const specKind = spec.kind ?? "number";
    if (specKind !== "number" && specKind !== "color") {
      throw new CommandExecutionError(
        "AUTOMATION_TARGET_INVALID",
        `Effect parameter "${target.parameterId}" is not animatable.`,
        commandId,
        "parameterId",
      );
    }
    return {
      nodeId: "",
      propertyId: "",
      connections: { [effect.id]: [target.parameterId] },
      automationConnections: {},
    };
  }
  const automation = resolveAutomation(host, target.automationId, idMap, commandId);
  return {
    nodeId: "",
    propertyId: "",
    connections: {},
    automationConnections: { [automation.id]: [target.input] },
  };
}

function executeAutomationCreate(
  command: AutomationCreateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const target = buildAutomationTarget(
    host,
    command.target,
    command.variant,
    context.idMap,
    commandId,
  );
  const automation: Automation = {
    id: host.newId("automation"),
    type: command.type,
    ...target,
    keyframes: command.keyframes ? validateKeyframes(command.keyframes) : [],
  };
  if (command.name !== undefined) automation.name = command.name;
  if (command.enabled !== undefined) automation.enabled = command.enabled;
  if (command.formula !== undefined) automation.formula = command.formula;
  if (command.units !== undefined) {
    if (command.units.length !== 5 || !command.units.every((entry) => Number.isFinite(entry))) {
      throw new CommandExecutionError(
        "UNITS_INVALID",
        "Math automation units must be five finite numbers.",
        commandId,
        "units",
      );
    }
    automation.units = [...command.units];
  }
  if (command.variant !== undefined) automation.variant = command.variant;
  if (command.colors !== undefined) automation.colors = { ...command.colors };
  if (command.comparator !== undefined) automation.comparator = command.comparator;
  if (command.threshold !== undefined) automation.threshold = command.threshold;
  if (command.groupId !== undefined) {
    if (!host.project.automationGroups.some((group) => group.id === command.groupId)) {
      throw new CommandExecutionError(
        "AUTOMATION_GROUP_NOT_FOUND",
        `Automation group "${command.groupId}" does not exist.`,
        commandId,
        "groupId",
      );
    }
    automation.groupId = command.groupId;
  }
  if (command.type === "audioImpact") {
    if (!command.impact) {
      throw new CommandExecutionError(
        "IMPACT_REQUIRED",
        "Audio-impact automations need an impact range.",
        commandId,
        "impact",
      );
    }
    automation.impact = validateImpact(command.impact);
    const analyzerRef = command.audioAnalyzer ?? host.project.analyzers[0]?.id;
    if (!analyzerRef) {
      throw new CommandExecutionError(
        "ANALYZER_NOT_FOUND",
        "An audio-impact automation needs an analyzer.",
        commandId,
        "audioAnalyzer",
      );
    }
    automation.audioAnalyzer = resolveAnalyzer(
      host,
      analyzerRef,
      context.idMap,
      commandId,
    ).id;
  } else if (command.audioAnalyzer) {
    automation.audioAnalyzer = resolveAnalyzer(
      host,
      command.audioAnalyzer,
      context.idMap,
      commandId,
    ).id;
  }
  if (command.type === "math" && !automation.formula) {
    throw new CommandExecutionError(
      "FORMULA_REQUIRED",
      "Math automations need a formula.",
      commandId,
      "formula",
    );
  }
  if (automation.variant === "color" && !automation.colors) {
    throw new CommandExecutionError(
      "COLORS_REQUIRED",
      "Color automations need from/to colors.",
      commandId,
      "colors",
    );
  }

  const index = host.project.automations.length;
  host.project.automations.push(automation);
  if (automation.type === "audioImpact") host.ensureAudioImpactNormaliser();
  host.refreshAutomations();
  host.history.push({
    label: `add ${automation.name ?? automation.type} automation`,
    undo: () => {
      host.project.automations = host.project.automations.filter(
        (entry) => entry !== automation,
      );
      host.refreshAutomations();
    },
    redo: () => {
      if (!host.project.automations.includes(automation)) {
        host.project.automations.splice(
          Math.min(index, host.project.automations.length),
          0,
          automation,
        );
      }
      host.refreshAutomations();
    },
  });
  setRef(context, command.ref, automation.id, commandId);
  context.affected.add(automation.id);
}

function executeAutomationUpdate(
  command: AutomationUpdateCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const automation = resolveAutomation(host, command.automationId, context.idMap, commandId);
  const before = cloneJson(automation);
  const draft = cloneJson(automation);
  const patch: AutomationPatch = command.patch;
  if (patch.name !== undefined) draft.name = patch.name;
  if (patch.enabled !== undefined) draft.enabled = patch.enabled;
  if (patch.target) {
    Object.assign(
      draft,
      buildAutomationTarget(
        host,
        patch.target,
        patch.variant ?? draft.variant,
        context.idMap,
        commandId,
      ),
    );
  }
  if (patch.audioAnalyzer !== undefined) {
    draft.audioAnalyzer = resolveAnalyzer(
      host,
      patch.audioAnalyzer,
      context.idMap,
      commandId,
    ).id;
  }
  if (patch.keyframes !== undefined) draft.keyframes = validateKeyframes(patch.keyframes);
  if (patch.impact !== undefined) draft.impact = validateImpact(patch.impact);
  if (patch.formula !== undefined) draft.formula = patch.formula;
  if (patch.units !== undefined) {
    if (patch.units.length !== 5 || !patch.units.every((entry) => Number.isFinite(entry))) {
      throw new CommandExecutionError(
        "UNITS_INVALID",
        "Math automation units must be five finite numbers.",
        commandId,
        "units",
      );
    }
    draft.units = [...patch.units];
  }
  if (patch.variant !== undefined) draft.variant = patch.variant;
  if (patch.colors !== undefined) draft.colors = { ...patch.colors };
  if (patch.comparator !== undefined) draft.comparator = patch.comparator;
  if (patch.threshold !== undefined) draft.threshold = patch.threshold;
  if (patch.groupId !== undefined) {
    if (!host.project.automationGroups.some((group) => group.id === patch.groupId)) {
      throw new CommandExecutionError(
        "AUTOMATION_GROUP_NOT_FOUND",
        `Automation group "${patch.groupId}" does not exist.`,
        commandId,
        "groupId",
      );
    }
    draft.groupId = patch.groupId;
  }
  if (draft.type === "math" && !draft.formula) {
    throw new CommandExecutionError(
      "FORMULA_REQUIRED",
      "Math automations need a formula.",
      commandId,
      "formula",
    );
  }
  if (draft.variant === "color" && !draft.colors) {
    throw new CommandExecutionError(
      "COLORS_REQUIRED",
      "Color automations need from/to colors.",
      commandId,
      "colors",
    );
  }
  replaceObject(automation, draft);
  host.refreshAutomations();
  host.history.push({
    label: `update ${automation.name ?? automation.type} automation`,
    undo: () => {
      replaceObject(automation, before);
      host.refreshAutomations();
    },
    redo: () => {
      replaceObject(automation, draft);
      host.refreshAutomations();
    },
  });
  context.affected.add(automation.id);
}

function executeAutomationDelete(
  command: AutomationDeleteCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const automation = resolveAutomation(host, command.automationId, context.idMap, commandId);
  const referenced = host.project.automations.some(
    (entry) =>
      entry.id !== automation.id &&
      (entry.automationConnections?.[automation.id]?.length ?? 0) > 0,
  );
  if (referenced) {
    throw new CommandExecutionError(
      "AUTOMATION_IN_USE",
      `Automation "${automation.name ?? automation.id}" feeds another automation; disconnect it first.`,
      commandId,
      "automationId",
    );
  }
  host.deleteAutomation(automation);
  context.affected.add(automation.id);
}

const VIDEO_KINDS = new Set<NodeKind>([
  NodeKind.Video,
  NodeKind.WasmVideo,
  NodeKind.Video2,
]);

function validateAssetUrl(kind: MediaAsset["kind"], url: string): void {
  if (typeof url !== "string" || url.trim().length === 0) {
    throw new CommandExecutionError(
      "ASSET_URL_INVALID",
      "Asset URL cannot be empty.",
      undefined,
      "url",
    );
  }
  if (url.startsWith("data:")) {
    const prefix = kind === "image" ? "data:image/" : "data:video/";
    if (!url.startsWith(prefix)) {
      throw new CommandExecutionError(
        "ASSET_URL_INVALID",
        `A ${kind} data URL must start with ${prefix}.`,
        undefined,
        "url",
      );
    }
    return;
  }
  if (
    url.startsWith("/ai-assets/") ||
    url.startsWith("/media/") ||
    url.startsWith("/creations/") ||
    /^https?:\/\//i.test(url)
  ) {
    return;
  }
  throw new CommandExecutionError(
    "ASSET_URL_UNSTABLE",
    "Asset URLs must be data URLs, /ai-assets/, /media/, /creations/ or http(s). Session-only camxora-media/blob/file URLs are rejected.",
    undefined,
    "url",
  );
}

function executeAssetImport(
  command: AssetImportCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  validateAssetUrl(command.kind, command.url);
  if (
    command.width !== undefined &&
    (!Number.isFinite(command.width) || command.width < 0)
  ) {
    throw new CommandExecutionError(
      "ASSET_SIZE_INVALID",
      "Asset width must be a non-negative number.",
      commandId,
      "width",
    );
  }
  if (
    command.height !== undefined &&
    (!Number.isFinite(command.height) || command.height < 0)
  ) {
    throw new CommandExecutionError(
      "ASSET_SIZE_INVALID",
      "Asset height must be a non-negative number.",
      commandId,
      "height",
    );
  }
  const asset = host.addAsset(
    command.name || "Asset",
    command.kind,
    command.url,
    command.width ?? 0,
    command.height ?? 0,
  );
  const index = host.project.assets.indexOf(asset);
  host.refreshAssets();
  host.history.push({
    label: `import ${asset.name}`,
    undo: () => {
      host.project.assets = host.project.assets.filter(
        (entry) => entry.id !== asset.id,
      );
      host.refreshAssets();
    },
    redo: () => {
      if (!host.project.assets.some((entry) => entry.id === asset.id)) {
        host.project.assets.splice(
          Math.min(index, host.project.assets.length),
          0,
          asset,
        );
        host.assets.register(asset);
        if (asset.kind === "image" && asset.url) {
          void host.assets.load(asset);
        }
      }
      host.refreshAssets();
    },
  });
  setRef(context, command.ref, asset.id, commandId);
  context.affected.add(asset.id);
}

function executeAssetRemove(
  command: AssetRemoveCommand,
  context: ExecutionContext,
  commandId: string,
): void {
  const host = context.host;
  const asset = resolveAsset(host, command.assetId, context.idMap, commandId);
  const used = host.project.nodes.some(
    (node) => (node as unknown as { assetId?: string | null }).assetId === asset.id,
  );
  if (used) {
    throw new CommandExecutionError(
      "ASSET_IN_USE",
      `Asset "${asset.name}" is still assigned to a node.`,
      commandId,
      "assetId",
    );
  }
  const index = host.project.assets.findIndex((entry) => entry.id === asset.id);
  if (index < 0) {
    throw new CommandExecutionError(
      "ASSET_NOT_FOUND",
      `Asset "${asset.name}" is not in the project library.`,
      commandId,
      "assetId",
    );
  }
  const remove = (): void => {
    host.project.assets = host.project.assets.filter(
      (entry) => entry.id !== asset.id,
    );
    host.refreshAssets();
  };
  remove();
  host.history.push({
    label: `remove ${asset.name}`,
    undo: () => {
      if (!host.project.assets.some((entry) => entry.id === asset.id)) {
        host.project.assets.splice(
          Math.min(index, host.project.assets.length),
          0,
          asset,
        );
        host.assets.register(asset);
        if (asset.kind === "image" && asset.url) {
          void host.assets.load(asset);
        }
      }
      host.refreshAssets();
    },
    redo: remove,
  });
  context.affected.add(asset.id);
}

function executeMutation(
  command: EditorMutationCommand,
  context: ExecutionContext,
  index: number,
): void {
  const commandId = commandIdOf(command, index);
  switch (command.op) {
    case "project.update":
      executeProjectUpdate(command, context);
      break;
    case "layer.create":
      executeLayerCreate(command, context, commandId);
      break;
    case "layer.update":
      executeLayerUpdate(command, context, commandId);
      break;
    case "layer.delete":
      executeLayerDelete(command, context, commandId);
      break;
    case "layer.reorder":
      executeLayerReorder(command, context, commandId);
      break;
    case "layer.moveNode":
      executeLayerMoveNode(command, context, commandId);
      break;
    case "node.create":
      executeNodeCreate(command, context, commandId);
      break;
    case "node.update":
      executeNodeUpdate(command, context, commandId);
      break;
    case "node.setProps":
      executeNodeSetProps(command, context, commandId);
      break;
    case "node.delete":
      executeNodeDelete(command, context, commandId);
      break;
    case "node.duplicate":
      executeNodeDuplicate(command, context, commandId);
      break;
    case "node.reorder":
      executeNodeReorder(command, context, commandId);
      break;
    case "effect.create":
      executeEffectCreate(command, context, commandId);
      break;
    case "effect.update":
      executeEffectUpdate(command, context, commandId);
      break;
    case "effect.delete":
      executeEffectDelete(command, context, commandId);
      break;
    case "effect.reorder":
      executeEffectReorder(command, context, commandId);
      break;
    case "analyzer.create":
      executeAnalyzerCreate(command, context, commandId);
      break;
    case "analyzer.update":
      executeAnalyzerUpdate(command, context, commandId);
      break;
    case "analyzer.delete":
      executeAnalyzerDelete(command, context, commandId);
      break;
    case "analyzer.bind":
      executeAnalyzerBind(command, context, commandId);
      break;
    case "automation.create":
      executeAutomationCreate(command, context, commandId);
      break;
    case "automation.update":
      executeAutomationUpdate(command, context, commandId);
      break;
    case "automation.delete":
      executeAutomationDelete(command, context, commandId);
      break;
    case "asset.import":
      executeAssetImport(command, context, commandId);
      break;
    case "asset.remove":
      executeAssetRemove(command, context, commandId);
      break;
    default: {
      const op = (command as { op?: string }).op ?? "unknown";
      throw new CommandExecutionError(
        "COMMAND_NOT_IMPLEMENTED",
        `Command "${op}" is not implemented in this slice.`,
        commandId,
        "op",
      );
    }
  }
  context.applied.push(commandId);
}

function failure(
  batch: CommandBatch,
  error: CommandExecutionError,
  validation?: ValidationReport,
): CommandResult {
  const commandError: CommandError = {
    code: error.code,
    message: error.message,
    commandId: error.commandId,
    path: error.path,
    details: error.details,
  };
  return {
    ok: false,
    transactionId: batch.transactionId,
    applied: [],
    idMap: {},
    affectedIds: [],
    warnings: warningsOf(validation),
    validation,
    error: commandError,
  };
}

function warningsOf(
  ...reports: (ValidationReport | undefined)[]
): ValidationIssue[] {
  const seen = new Set<string>();
  const warnings: ValidationIssue[] = [];
  for (const report of reports) {
    for (const issue of report?.issues ?? []) {
      if (issue.severity === "error") continue;
      const key = compositionIssueKey(issue);
      if (seen.has(key)) continue;
      seen.add(key);
      warnings.push(issue);
    }
  }
  return warnings;
}

export interface ExecuteBatchOptions {
  /**
   * Transaction owned by a multi-stage build. When provided, the batch joins it
   * instead of opening and committing its own undo group, so every stage of one
   * AI build undoes as a single entry.
   */
  transaction?: HistoryTransaction;
  /**
   * Ref map owned by a multi-stage build. Shared so a later stage can reference
   * a layer, node or asset created by an earlier stage.
   */
  refs?: Record<ClientId, string>;
  /**
   * Ref kinds collected by earlier stages, so preflight can resolve a ref that
   * was created by a previous stage's batch.
   */
  validateRefs?: Map<string, RefKind>;
}

export function executeCommandBatch(
  batch: CommandBatch,
  host: CommandHost = getCommandHost(),
  options: ExecuteBatchOptions = {},
): CommandResult {
  const preflight = validateCommandBatch(batch, host, options.validateRefs);

  if (batch.dryRun) {
    if (!preflight.ok) {
      return failure(
        batch,
        new CommandExecutionError(
          "VALIDATION_FAILED",
          "The command batch failed preflight validation.",
          undefined,
          undefined,
          { issues: preflight.issues },
        ),
        preflight,
      );
    }
    return {
      ok: true,
      transactionId: batch.transactionId,
      applied: [],
      idMap: {},
      affectedIds: [],
      warnings: warningsOf(preflight),
      validation: preflight,
    };
  }

  if (!preflight.ok) {
    return failure(
      batch,
      new CommandExecutionError(
        "VALIDATION_FAILED",
        "The command batch failed preflight validation.",
        undefined,
        undefined,
        { issues: preflight.issues },
      ),
      preflight,
    );
  }

  // A project can already contain warnings/errors that the AI edit did not
  // introduce. Only new errors block the commit; pre-existing issues are kept
  // in the report so the caller can surface them.
  const baseline = validateComposition(host);
  const baselineErrors = new Set(
    baseline.issues
      .filter((entry) => entry.severity === "error")
      .map((entry) => compositionIssueKey(entry)),
  );

  let transaction: HistoryTransaction | null = null;
  const ownsTransaction = !options.transaction;
  try {
    transaction =
      options.transaction ??
      new HistoryTransaction(host.history, batch.label || "AI edit");
    const context: ExecutionContext = {
      host,
      idMap: options.refs ?? {},
      affected: new Set<string>(),
      applied: [],
    };
    batch.commands.forEach((command, index) => {
      try {
        executeMutation(command, context, index);
      } catch (error) {
        if (error instanceof CommandExecutionError) throw error;
        throw new CommandExecutionError(
          "COMMAND_FAILED",
          error instanceof Error ? error.message : String(error),
          commandIdOf(command, index),
        );
      }
    });

    const post = validateComposition(host);
    const newErrors = post.issues.filter(
      (entry) =>
        entry.severity === "error" &&
        !baselineErrors.has(compositionIssueKey(entry)),
    );
    const validation: ValidationReport = {
      ...post,
      ok: newErrors.length === 0,
    };
    if (newErrors.length > 0) {
      if (ownsTransaction) transaction.rollback();
      return failure(
        batch,
        new CommandExecutionError(
          "COMPOSITION_INVALID",
          "The resulting composition failed validation; the batch was rolled back.",
          undefined,
          undefined,
          { issues: newErrors },
        ),
        validation,
      );
    }

    if (ownsTransaction) transaction.commit();
    return {
      ok: true,
      transactionId: batch.transactionId,
      applied: context.applied,
      idMap: context.idMap,
      affectedIds: [...context.affected],
      warnings: warningsOf(preflight, validation),
      validation,
    };
  } catch (error) {
    if (ownsTransaction) transaction?.rollback();
    const commandError =
      error instanceof CommandExecutionError
        ? error
        : new CommandExecutionError(
            "COMMAND_FAILED",
            error instanceof Error ? error.message : String(error),
          );
    return failure(batch, commandError);
  }
}
