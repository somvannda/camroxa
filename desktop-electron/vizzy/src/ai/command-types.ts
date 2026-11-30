/**
 * AI Editor Command API — serializable contracts.
 *
 * A command batch is produced by the AI planner and executed by the editor.
 * Every command is validated against the capability registry before mutation.
 * Commands reference newly created objects through `ref` and receive the real
 * ids back in `CommandResult.idMap`.
 */
import type { Analyzer } from "../domain/analyzers";
import type { EffectValue } from "../domain/effects";
import type { CompositionLayer, MediaAsset, Project } from "../domain/project";
import type {
  AudioImpactSettings,
  AutomationType,
  Comparator,
  Keyframe,
  NodeKind,
} from "../domain/types";

export type ClientId = string;

/** A real editor id, or a `ref` declared earlier in the same batch. */
export type IdRef = string;

export type EffectTarget = "global" | IdRef;

export type AutomationTarget =
  | { kind: "node"; nodeId: IdRef; propertyId: string }
  | { kind: "effect"; effectId: IdRef; parameterId: string }
  | { kind: "automation"; automationId: IdRef; input: string };

export interface CommandBase {
  /** Stable command id for logs/errors. Optional; the executor assigns one. */
  id?: string;
  op: string;
}

export interface ProjectPatch {
  name?: string;
  width?: number;
  height?: number;
  fps?: number;
  bpm?: number;
  duration?: number;
  background?: string;
  creatorNote?: string;
  volume?: number;
  muted?: boolean;
  spectrumLayerColorMode?: "lighten" | "darken";
  spectrumLayerColorShift?: number;
  globals?: number[];
  audioSettings?: Partial<Project["audioSettings"]>;
}

export interface LayerCamera {
  type: "Orthographic" | "Perspective";
  fov: number;
  near: number;
  far: number;
}

export interface LayerTransform {
  position: [number, number, number];
  rotation: [number, number, number];
  scale: [number, number, number];
}

export interface LayerPatch {
  name?: string;
  enabled?: boolean;
  renderToBuffer?: boolean;
  audioAnalyzer?: string | null;
  camera?: LayerCamera;
  transform?: LayerTransform;
}

export interface NodeBasePatch {
  name?: string;
  start?: number;
  duration?: number;
  visible?: boolean;
  z?: number;
  trackRow?: number;
  solo?: boolean;
  shy?: boolean;
  ignoreTimeSpan?: boolean;
  analyzerId?: string | null;
}

export interface NodePropertyPatch {
  /** Controller ids from the node's registry parameters. */
  props?: Record<string, EffectValue>;
  /** Animatable numeric paths from `animatablePaths`. */
  mapping?: Record<string, number>;
}

export interface ProjectUpdateCommand extends CommandBase {
  op: "project.update";
  patch: ProjectPatch;
}

export interface LayerCreateCommand extends CommandBase {
  op: "layer.create";
  ref?: ClientId;
  name: string;
  enabled?: boolean;
  renderToBuffer?: boolean;
  audioAnalyzer?: string | null;
  camera?: LayerCamera;
  transform?: LayerTransform;
}

export interface LayerUpdateCommand extends CommandBase {
  op: "layer.update";
  layerId: IdRef;
  patch: LayerPatch;
}

export interface LayerDeleteCommand extends CommandBase {
  op: "layer.delete";
  layerId: IdRef;
  /** Defaults to false: refuse to delete a non-empty layer. */
  deleteItems?: boolean;
}

export interface LayerReorderCommand extends CommandBase {
  op: "layer.reorder";
  layerId: IdRef;
  beforeId?: IdRef;
  afterId?: IdRef;
  index?: number;
}

export interface LayerMoveNodeCommand extends CommandBase {
  op: "layer.moveNode";
  nodeId: IdRef;
  layerId: IdRef;
}

export interface NodeCreateCommand extends CommandBase {
  op: "node.create";
  ref?: ClientId;
  kind: NodeKind;
  name: string;
  layerId?: IdRef;
  start?: number;
  duration?: number;
  analyzerId?: string | null;
  /** Asset id or a `ref` created by an earlier `asset.import`. */
  assetId?: IdRef;
  props?: Record<string, EffectValue>;
  mapping?: Record<string, number>;
}

export interface NodeUpdateCommand extends CommandBase {
  op: "node.update";
  nodeId: IdRef;
  patch: NodeBasePatch & NodePropertyPatch;
}

export interface NodeSetPropsCommand extends CommandBase {
  op: "node.setProps";
  nodeId: IdRef;
  props: Record<string, EffectValue>;
  mapping?: Record<string, number>;
}

export interface NodeDeleteCommand extends CommandBase {
  op: "node.delete";
  nodeId: IdRef;
}

export interface NodeDuplicateCommand extends CommandBase {
  op: "node.duplicate";
  nodeId: IdRef;
  ref?: ClientId;
  name?: string;
  layerId?: IdRef;
}

export interface NodeReorderCommand extends CommandBase {
  op: "node.reorder";
  nodeId: IdRef;
  beforeId?: IdRef;
  afterId?: IdRef;
  index?: number;
}

export interface EffectPatch {
  name?: string;
  enabled?: boolean;
  time?: [number, number] | null;
  ignoreTimeSpan?: boolean;
  targets?: EffectTarget[];
  params?: Record<string, EffectValue>;
}

export interface EffectCreateCommand extends CommandBase {
  op: "effect.create";
  ref?: ClientId;
  type: string;
  name?: string;
  targets: EffectTarget[];
  params?: Record<string, EffectValue>;
  enabled?: boolean;
  time?: [number, number] | null;
  ignoreTimeSpan?: boolean;
}

export interface EffectUpdateCommand extends CommandBase {
  op: "effect.update";
  effectId: IdRef;
  patch: EffectPatch;
}

export interface EffectDeleteCommand extends CommandBase {
  op: "effect.delete";
  effectId: IdRef;
}

export interface EffectReorderCommand extends CommandBase {
  op: "effect.reorder";
  effectId: IdRef;
  target: EffectTarget;
  beforeEffectId?: IdRef;
  afterEffectId?: IdRef;
  index?: number;
}

export type AnalyzerSettings = Partial<Omit<Analyzer, "id" | "users">>;

export interface AnalyzerCreateCommand extends CommandBase {
  op: "analyzer.create";
  ref?: ClientId;
  name: string;
  settings?: AnalyzerSettings;
  bind?: IdRef[];
}

export interface AnalyzerUpdateCommand extends CommandBase {
  op: "analyzer.update";
  analyzerId: IdRef;
  name?: string;
  settings?: AnalyzerSettings;
}

export interface AnalyzerDeleteCommand extends CommandBase {
  op: "analyzer.delete";
  analyzerId: IdRef;
}

export interface AnalyzerBindCommand extends CommandBase {
  op: "analyzer.bind";
  analyzerId: IdRef;
  nodeIds: IdRef[];
  mode?: "replace" | "add" | "remove";
}

export interface AutomationPatch {
  name?: string;
  enabled?: boolean;
  target?: AutomationTarget;
  audioAnalyzer?: string;
  keyframes?: Keyframe[];
  impact?: AudioImpactSettings;
  formula?: string;
  units?: number[];
  variant?: "number" | "color";
  colors?: { from: string; to: string };
  comparator?: Comparator;
  threshold?: number;
  groupId?: string;
}

export interface AutomationCreateCommand extends CommandBase {
  op: "automation.create";
  ref?: ClientId;
  type: AutomationType;
  target: AutomationTarget;
  name?: string;
  enabled?: boolean;
  keyframes?: Keyframe[];
  impact?: AudioImpactSettings;
  formula?: string;
  audioAnalyzer?: string;
  units?: number[];
  variant?: "number" | "color";
  colors?: { from: string; to: string };
  comparator?: Comparator;
  threshold?: number;
  groupId?: string;
}

export interface AutomationUpdateCommand extends CommandBase {
  op: "automation.update";
  automationId: IdRef;
  patch: AutomationPatch;
}

export interface AutomationDeleteCommand extends CommandBase {
  op: "automation.delete";
  automationId: IdRef;
}

export type AssetKind = MediaAsset["kind"];

export interface AssetImportCommand extends CommandBase {
  op: "asset.import";
  ref?: ClientId;
  name: string;
  kind: AssetKind;
  url: string;
  width?: number;
  height?: number;
  source?: "generated" | "upload" | "library" | "template";
  metadata?: Record<string, string | number | boolean | null>;
}

export interface AssetRemoveCommand extends CommandBase {
  op: "asset.remove";
  assetId: IdRef;
}

export interface SnapshotGetCommand extends CommandBase {
  op: "snapshot.get";
}

export interface ValidateCommand extends CommandBase {
  op: "validate";
  scope?: "all" | "draft";
}

export interface AudioStatusCommand extends CommandBase {
  op: "audio.status";
}

export type EditorMutationCommand =
  | ProjectUpdateCommand
  | LayerCreateCommand
  | LayerUpdateCommand
  | LayerDeleteCommand
  | LayerReorderCommand
  | LayerMoveNodeCommand
  | NodeCreateCommand
  | NodeUpdateCommand
  | NodeSetPropsCommand
  | NodeDeleteCommand
  | NodeDuplicateCommand
  | NodeReorderCommand
  | EffectCreateCommand
  | EffectUpdateCommand
  | EffectDeleteCommand
  | EffectReorderCommand
  | AnalyzerCreateCommand
  | AnalyzerUpdateCommand
  | AnalyzerDeleteCommand
  | AnalyzerBindCommand
  | AutomationCreateCommand
  | AutomationUpdateCommand
  | AutomationDeleteCommand
  | AssetImportCommand
  | AssetRemoveCommand;

export type EditorQueryCommand =
  | SnapshotGetCommand
  | ValidateCommand
  | AudioStatusCommand;

export type EditorCommand = EditorMutationCommand | EditorQueryCommand;

export interface CommandBatch {
  v: 1;
  groupId: string;
  transactionId: string;
  label: string;
  stage?: string;
  registryVersion: string;
  /** Reject the batch when the live composition revision has moved. */
  expectedRevision?: string | number;
  /** Validate only; never mutate. */
  dryRun?: boolean;
  commands: EditorMutationCommand[];
}

export interface QuickCommand {
  v: 1;
  query: EditorQueryCommand;
}

export type ValidationSeverity = "error" | "warning" | "info";

export interface ValidationIssue {
  code: string;
  severity: ValidationSeverity;
  message: string;
  commandId?: string;
  path?: string;
  nodeId?: string;
  layerId?: string;
  effectId?: string;
  analyzerId?: string;
  automationId?: string;
  assetId?: string;
}

export interface CompositionStats {
  nodes: number;
  layers: number;
  effects: number;
  analyzers: number;
  automations: number;
  assets: number;
}

export interface ValidationReport {
  ok: boolean;
  issues: ValidationIssue[];
  checked: string[];
  stats?: CompositionStats;
}

export interface CommandError {
  code: string;
  message: string;
  commandId?: string;
  path?: string;
  details?: Record<string, unknown>;
  retryable?: boolean;
}

export interface CommandResult {
  ok: boolean;
  transactionId: string;
  applied: string[];
  idMap: Record<ClientId, string>;
  affectedIds: string[];
  warnings: ValidationIssue[];
  validation?: ValidationReport;
  error?: CommandError;
}

export type TransactionStatus =
  | "open"
  | "committed"
  | "rolled-back"
  | "failed";

/**
 * Layers are serialized through the public `CompositionLayer` shape so the
 * command API cannot introduce a competing composition model.
 */
export type LayerSnapshot = Pick<
  CompositionLayer,
  "id" | "name" | "nodeIds" | "enabled" | "renderToBuffer" | "audioAnalyzer" | "camera" | "transform"
>;
