/**
 * AI composition validation.
 *
 * `validateCommandBatch` is a non-mutating preflight over the requested plan.
 * `validateComposition` checks the live result before the transaction commits.
 * The executor still performs the final type/range checks; this layer catches
 * broken references, unsupported targets, duplicate ids and clearly invalid
 * compositions.
 */
import { definitionsFor, GLOBAL_TARGET } from "../domain/effects";
import type { MediaAsset, Project } from "../domain/project";
import { NodeKind } from "../domain/types";
import { EASING_OPTIONS } from "../domain/easing";
import type { CommandHost } from "./commands";
import type {
  AnalyzerBindCommand,
  AnalyzerCreateCommand,
  AnalyzerDeleteCommand,
  AnalyzerUpdateCommand,
  AssetImportCommand,
  AssetRemoveCommand,
  AutomationCreateCommand,
  AutomationDeleteCommand,
  AutomationTarget,
  AutomationUpdateCommand,
  CommandBatch,
  EffectCreateCommand,
  EffectDeleteCommand,
  EffectReorderCommand,
  EffectTarget,
  EffectUpdateCommand,
  EditorMutationCommand,
  IdRef,
  LayerCreateCommand,
  LayerDeleteCommand,
  LayerMoveNodeCommand,
  LayerReorderCommand,
  LayerUpdateCommand,
  NodeCreateCommand,
  NodeDeleteCommand,
  NodeDuplicateCommand,
  NodeReorderCommand,
  NodeSetPropsCommand,
  NodeUpdateCommand,
  ProjectUpdateCommand,
  ValidationIssue,
  ValidationReport,
} from "./command-types";

export type RefKind = "layer" | "node" | "effect" | "analyzer" | "automation" | "asset";

const NODE_KINDS = new Set<string>(Object.values(NodeKind));
const VIDEO_KINDS = new Set<string>([
  NodeKind.Video,
  NodeKind.WasmVideo,
  NodeKind.Video2,
]);
const EASINGS = new Set<string>([...EASING_OPTIONS, "hold", "ease-in", "ease-out"]);

const ISSUE_LIMIT = 200;

function issue(
  issues: ValidationIssue[],
  severity: ValidationIssue["severity"],
  code: string,
  message: string,
  extra: Omit<ValidationIssue, "code" | "severity" | "message"> = {},
): void {
  if (issues.length >= ISSUE_LIMIT) return;
  issues.push({ code, severity, message, ...extra });
}

function errorCount(issues: ValidationIssue[]): number {
  return issues.filter((entry) => entry.severity === "error").length;
}

function commandIdOf(command: { id?: string }, index: number): string {
  return command.id ?? `cmd-${index + 1}`;
}

function checkRef(
  host: CommandHost,
  refs: Map<string, RefKind>,
  kind: RefKind,
  ref: IdRef | undefined,
  commandId: string,
  path: string,
  issues: ValidationIssue[],
): void {
  if (!ref) {
    issue(issues, "error", "REF_REQUIRED", `${path} is required.`, {
      commandId,
      path,
    });
    return;
  }
  const known = refs.get(ref);
  if (known) {
    if (known !== kind) {
      issue(
        issues,
        "error",
        "REF_KIND_MISMATCH",
        `"${ref}" was created as a ${known}, not a ${kind}.`,
        { commandId, path },
      );
    }
    return;
  }
  let exists = false;
  if (kind === "layer") exists = Boolean(host.findLayer(ref));
  else if (kind === "node") exists = Boolean(host.findNode(ref));
  else if (kind === "effect") exists = host.project.effects.some((entry) => entry.id === ref);
  else if (kind === "analyzer") exists = host.project.analyzers.some((entry) => entry.id === ref);
  else if (kind === "automation") exists = host.project.automations.some((entry) => entry.id === ref);
  else exists = host.project.assets.some((entry) => entry.id === ref);
  if (!exists) {
    issue(issues, "error", "REF_NOT_FOUND", `${kind} "${ref}" does not exist.`, {
      commandId,
      path,
    });
  }
}

function recordRef(
  refs: Map<string, RefKind>,
  kind: RefKind,
  ref: string | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!ref) return;
  if (refs.has(ref)) {
    issue(
      issues,
      "error",
      "DUPLICATE_REF",
      `The ref "${ref}" is declared more than once in this batch.`,
      { commandId, path: "ref" },
    );
    return;
  }
  refs.set(ref, kind);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isVec3(value: unknown): boolean {
  return (
    Array.isArray(value) &&
    value.length === 3 &&
    value.every((entry) => isFiniteNumber(entry))
  );
}

function validateCamera(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const camera = value as Record<string, unknown>;
  return (
    (camera.type === "Orthographic" || camera.type === "Perspective") &&
    isFiniteNumber(camera.fov) &&
    isFiniteNumber(camera.near) &&
    isFiniteNumber(camera.far)
  );
}

function validateTransform(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const transform = value as Record<string, unknown>;
  return (
    isVec3(transform.position) &&
    isVec3(transform.rotation) &&
    isVec3(transform.scale)
  );
}

function validateEffectTargets(
  host: CommandHost,
  refs: Map<string, RefKind>,
  targets: readonly EffectTarget[],
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!Array.isArray(targets) || targets.length === 0) {
    issue(issues, "error", "EFFECT_TARGET_REQUIRED", "An effect needs at least one target.", {
      commandId,
      path: "targets",
    });
    return;
  }
  for (const target of targets) {
    if (target === "global") continue;
    checkRef(host, refs, "layer", target, commandId, "targets", issues);
  }
}

function validateEffectParams(
  type: string,
  params: Record<string, unknown> | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  const definition = definitionsFor(type);
  if (!definition || !definition.implemented) {
    issue(
      issues,
      "error",
      "EFFECT_NOT_IMPLEMENTED",
      `Effect "${type}" is not implemented.`,
      { commandId, path: "type" },
    );
    return;
  }
  if (!params) return;
  for (const [key, value] of Object.entries(params)) {
    const spec = definition.params.find((entry) => entry.key === key);
    if (!spec) {
      issue(
        issues,
        "error",
        "EFFECT_PARAM_UNKNOWN",
        `Effect "${type}" has no parameter "${key}".`,
        { commandId, path: key },
      );
      continue;
    }
    const kind = spec.kind ?? "number";
    if (kind === "number" && (!isFiniteNumber(value) || value < spec.min || value > spec.max)) {
      issue(
        issues,
        "error",
        "EFFECT_PARAM_RANGE",
        `Effect parameter "${key}" must be between ${spec.min} and ${spec.max}.`,
        { commandId, path: key },
      );
    } else if (kind === "boolean" && typeof value !== "boolean") {
      issue(issues, "error", "EFFECT_PARAM_INVALID", `"${key}" must be boolean.`, {
        commandId,
        path: key,
      });
    } else if (kind === "select" && (typeof value !== "string" || (spec.options && !spec.options.includes(value)))) {
      issue(issues, "error", "EFFECT_PARAM_INVALID", `"${key}" is not a valid option.`, {
        commandId,
        path: key,
      });
    } else if (!["number", "boolean", "select"].includes(kind) && typeof value !== "string") {
      issue(issues, "error", "EFFECT_PARAM_INVALID", `"${key}" must be a string.`, {
        commandId,
        path: key,
      });
    }
  }
}

function validateEffectTime(
  value: [number, number] | null | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!value) return;
  if (
    !Array.isArray(value) ||
    value.length !== 2 ||
    !isFiniteNumber(value[0]) ||
    !isFiniteNumber(value[1]) ||
    value[1] < value[0]
  ) {
    issue(issues, "error", "EFFECT_TIME_INVALID", "Effect time must be [start, end].", {
      commandId,
      path: "time",
    });
  }
}

function validateAutomationTarget(
  host: CommandHost,
  refs: Map<string, RefKind>,
  target: AutomationTarget | undefined,
  variant: "number" | "color" | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!target) {
    issue(issues, "error", "AUTOMATION_TARGET_REQUIRED", "An automation needs a target.", {
      commandId,
      path: "target",
    });
    return;
  }
  if (target.kind === "node") {
    checkRef(host, refs, "node", target.nodeId, commandId, "target.nodeId", issues);
    if (!target.propertyId) {
      issue(issues, "error", "AUTOMATION_PROPERTY_REQUIRED", "target.propertyId is required.", {
        commandId,
        path: "target.propertyId",
      });
    }
  } else if (target.kind === "effect") {
    checkRef(host, refs, "effect", target.effectId, commandId, "target.effectId", issues);
    if (!target.parameterId) {
      issue(issues, "error", "AUTOMATION_PARAM_REQUIRED", "target.parameterId is required.", {
        commandId,
        path: "target.parameterId",
      });
    }
  } else {
    checkRef(host, refs, "automation", target.automationId, commandId, "target.automationId", issues);
    if (!target.input) {
      issue(issues, "error", "AUTOMATION_INPUT_REQUIRED", "target.input is required.", {
        commandId,
        path: "target.input",
      });
    }
  }
  void variant;
}

function validateKeyframes(
  keyframes: readonly { t: number; value: number; easing: string }[] | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!keyframes) return;
  for (const keyframe of keyframes) {
    if (!isFiniteNumber(keyframe.t) || keyframe.t < 0 || !isFiniteNumber(keyframe.value)) {
      issue(issues, "error", "KEYFRAME_INVALID", "Keyframes need time >= 0 and a finite value.", {
        commandId,
        path: "keyframes",
      });
    }
    if (!EASINGS.has(keyframe.easing)) {
      issue(issues, "error", "EASING_INVALID", `Unknown easing "${keyframe.easing}".`, {
        commandId,
        path: "easing",
      });
    }
  }
}

function validateImpactSettings(
  impact: Record<string, unknown> | undefined,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!impact) {
    issue(issues, "error", "IMPACT_REQUIRED", "Audio-impact automations need impact settings.", {
      commandId,
      path: "impact",
    });
    return;
  }
  for (const key of ["min", "max", "sensitivity", "smoothing", "floor", "ceiling"]) {
    if (!isFiniteNumber(impact[key])) {
      issue(issues, "error", "IMPACT_INVALID", `impact.${key} must be finite.`, {
        commandId,
        path: `impact.${key}`,
      });
    }
  }
}

function validateAssetUrl(
  kind: MediaAsset["kind"],
  url: string,
  commandId: string,
  issues: ValidationIssue[],
): void {
  if (!url) {
    issue(issues, "error", "ASSET_URL_INVALID", "Asset URL is required.", {
      commandId,
      path: "url",
    });
    return;
  }
  if (url.startsWith("data:")) {
    if (!url.startsWith(kind === "image" ? "data:image/" : "data:video/")) {
      issue(issues, "error", "ASSET_URL_INVALID", "Data URL kind does not match the asset.", {
        commandId,
        path: "url",
      });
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
  issue(
    issues,
    "error",
    "ASSET_URL_UNSTABLE",
    "Asset URL must be a data URL, /ai-assets/, /media/, /creations/ or http(s).",
    { commandId, path: "url" },
  );
}

function validateOne(
  host: CommandHost,
  refs: Map<string, RefKind>,
  command: EditorMutationCommand,
  index: number,
  issues: ValidationIssue[],
): void {
  const commandId = commandIdOf(command, index);
  switch (command.op) {
    case "project.update": {
      const patch = (command as ProjectUpdateCommand).patch;
      if (patch.width !== undefined && (!isFiniteNumber(patch.width) || patch.width < 16)) {
        issue(issues, "error", "INVALID_WIDTH", "Project width must be at least 16.", { commandId, path: "width" });
      }
      if (patch.height !== undefined && (!isFiniteNumber(patch.height) || patch.height < 16)) {
        issue(issues, "error", "INVALID_HEIGHT", "Project height must be at least 16.", { commandId, path: "height" });
      }
      if (patch.fps !== undefined && (!isFiniteNumber(patch.fps) || patch.fps < 1)) {
        issue(issues, "error", "INVALID_FPS", "Project fps must be positive.", { commandId, path: "fps" });
      }
      if (patch.duration !== undefined && (!isFiniteNumber(patch.duration) || patch.duration <= 0)) {
        issue(issues, "error", "INVALID_DURATION", "Project duration must be positive.", { commandId, path: "duration" });
      }
      if (patch.globals && patch.globals.length !== host.project.globals.length) {
        issue(issues, "error", "INVALID_GLOBALS", `Project needs ${host.project.globals.length} globals.`, {
          commandId,
          path: "globals",
        });
      }
      return;
    }
    case "layer.create": {
      const create = command as LayerCreateCommand;
      if (!create.name.trim()) {
        issue(issues, "error", "LAYER_NAME_REQUIRED", "A layer needs a name.", { commandId, path: "name" });
      }
      if (create.camera && !validateCamera(create.camera)) {
        issue(issues, "error", "LAYER_CAMERA_INVALID", "Layer camera is invalid.", { commandId, path: "camera" });
      }
      if (create.transform && !validateTransform(create.transform)) {
        issue(issues, "error", "LAYER_TRANSFORM_INVALID", "Layer transform is invalid.", { commandId, path: "transform" });
      }
      recordRef(refs, "layer", create.ref, commandId, issues);
      return;
    }
    case "layer.update": {
      const update = command as LayerUpdateCommand;
      checkRef(host, refs, "layer", update.layerId, commandId, "layerId", issues);
      if (update.patch.name !== undefined && !update.patch.name.trim()) {
        issue(issues, "error", "LAYER_NAME_REQUIRED", "Layer name cannot be empty.", { commandId, path: "name" });
      }
      if (update.patch.camera && !validateCamera(update.patch.camera)) {
        issue(issues, "error", "LAYER_CAMERA_INVALID", "Layer camera is invalid.", { commandId, path: "camera" });
      }
      if (update.patch.transform && !validateTransform(update.patch.transform)) {
        issue(issues, "error", "LAYER_TRANSFORM_INVALID", "Layer transform is invalid.", { commandId, path: "transform" });
      }
      return;
    }
    case "layer.delete": {
      const remove = command as LayerDeleteCommand;
      checkRef(host, refs, "layer", remove.layerId, commandId, "layerId", issues);
      const layer = host.findLayer(remove.layerId);
      if (layer && layer.nodeIds.length > 0 && !remove.deleteItems) {
        issue(issues, "error", "LAYER_NOT_EMPTY", "Layer has items; pass deleteItems:true.", {
          commandId,
          path: "deleteItems",
        });
      }
      return;
    }
    case "layer.reorder": {
      const reorder = command as LayerReorderCommand;
      checkRef(host, refs, "layer", reorder.layerId, commandId, "layerId", issues);
      const target = reorder.beforeId ?? reorder.afterId;
      if (reorder.index === undefined && !target) {
        issue(issues, "error", "REORDER_TARGET_REQUIRED", "layer.reorder needs a target or index.", { commandId });
      }
      if (target) checkRef(host, refs, "layer", target, commandId, "target", issues);
      return;
    }
    case "layer.moveNode": {
      const move = command as LayerMoveNodeCommand;
      checkRef(host, refs, "node", move.nodeId, commandId, "nodeId", issues);
      checkRef(host, refs, "layer", move.layerId, commandId, "layerId", issues);
      return;
    }
    case "node.create": {
      const create = command as NodeCreateCommand;
      if (!NODE_KINDS.has(create.kind)) {
        issue(issues, "error", "NODE_KIND_UNKNOWN", `Unknown node kind "${create.kind}".`, { commandId, path: "kind" });
      }
      if (!create.name.trim()) {
        issue(issues, "error", "NODE_NAME_REQUIRED", "A node needs a name.", { commandId, path: "name" });
      }
      if (create.layerId) checkRef(host, refs, "layer", create.layerId, commandId, "layerId", issues);
      if (create.analyzerId) checkRef(host, refs, "analyzer", create.analyzerId, commandId, "analyzerId", issues);
      if (create.assetId) {
        checkRef(host, refs, "asset", create.assetId, commandId, "assetId", issues);
        if (![NodeKind.Media, NodeKind.Video, NodeKind.WasmVideo, NodeKind.Video2].includes(create.kind)) {
          issue(issues, "error", "ASSET_NODE_UNSUPPORTED", "This node kind does not consume a media asset.", {
            commandId,
            path: "assetId",
          });
        }
        if (VIDEO_KINDS.has(create.kind) && create.kind !== NodeKind.Media) {
          // Kind compatibility is checked after the asset import command's kind.
        }
      }
      recordRef(refs, "node", create.ref, commandId, issues);
      return;
    }
    case "node.update": {
      const update = command as NodeUpdateCommand;
      checkRef(host, refs, "node", update.nodeId, commandId, "nodeId", issues);
      const node = host.findNode(update.nodeId);
      if (node && update.patch.props) {
        for (const id of Object.keys(update.patch.props)) {
          const controller = node.createControllerSetups().controllers.find((entry) => entry.id === id);
          if (!controller) {
            issue(issues, "error", "PROPERTY_NOT_FOUND", `Node has no controller "${id}".`, { commandId, path: id });
          } else if (controller.disabled) {
            issue(issues, "error", "PROPERTY_DISABLED", `Controller "${id}" cannot be set.`, { commandId, path: id });
          }
        }
      }
      if (node && update.patch.mapping) {
        const paths = new Set(node.animatablePaths());
        for (const path of Object.keys(update.patch.mapping)) {
          if (!paths.has(path)) {
            issue(issues, "error", "PATH_NOT_ANIMATABLE", `Node has no animatable path "${path}".`, {
              commandId,
              path,
            });
          }
        }
      }
      if (update.patch.analyzerId) {
        checkRef(host, refs, "analyzer", update.patch.analyzerId, commandId, "analyzerId", issues);
      }
      return;
    }
    case "node.setProps": {
      const set = command as NodeSetPropsCommand;
      checkRef(host, refs, "node", set.nodeId, commandId, "nodeId", issues);
      const node = host.findNode(set.nodeId);
      if (node) {
        for (const id of Object.keys(set.props)) {
          const controller = node.createControllerSetups().controllers.find((entry) => entry.id === id);
          if (!controller) {
            issue(issues, "error", "PROPERTY_NOT_FOUND", `Node has no controller "${id}".`, { commandId, path: id });
          } else if (controller.disabled) {
            issue(issues, "error", "PROPERTY_DISABLED", `Controller "${id}" cannot be set.`, { commandId, path: id });
          }
        }
        if (set.mapping) {
          const paths = new Set(node.animatablePaths());
          for (const path of Object.keys(set.mapping)) {
            if (!paths.has(path)) {
              issue(issues, "error", "PATH_NOT_ANIMATABLE", `Node has no animatable path "${path}".`, {
                commandId,
                path,
              });
            }
          }
        }
      }
      return;
    }
    case "node.delete": {
      const remove = command as NodeDeleteCommand;
      checkRef(host, refs, "node", remove.nodeId, commandId, "nodeId", issues);
      return;
    }
    case "node.duplicate": {
      const duplicate = command as NodeDuplicateCommand;
      checkRef(host, refs, "node", duplicate.nodeId, commandId, "nodeId", issues);
      if (duplicate.layerId) checkRef(host, refs, "layer", duplicate.layerId, commandId, "layerId", issues);
      recordRef(refs, "node", duplicate.ref, commandId, issues);
      return;
    }
    case "node.reorder": {
      const reorder = command as NodeReorderCommand;
      checkRef(host, refs, "node", reorder.nodeId, commandId, "nodeId", issues);
      const target = reorder.beforeId ?? reorder.afterId;
      if (reorder.index === undefined && !target) {
        issue(issues, "error", "REORDER_TARGET_REQUIRED", "node.reorder needs a target or index.", { commandId });
      }
      if (target) checkRef(host, refs, "node", target, commandId, "target", issues);
      return;
    }
    case "effect.create": {
      const create = command as EffectCreateCommand;
      validateEffectTargets(host, refs, create.targets, commandId, issues);
      validateEffectParams(create.type, create.params, commandId, issues);
      validateEffectTime(create.time, commandId, issues);
      recordRef(refs, "effect", create.ref, commandId, issues);
      return;
    }
    case "effect.update": {
      const update = command as EffectUpdateCommand;
      checkRef(host, refs, "effect", update.effectId, commandId, "effectId", issues);
      const effect = host.project.effects.find((entry) => entry.id === update.effectId);
      if (effect && update.patch.params) validateEffectParams(effect.type, update.patch.params, commandId, issues);
      if (update.patch.targets) validateEffectTargets(host, refs, update.patch.targets, commandId, issues);
      validateEffectTime(update.patch.time, commandId, issues);
      return;
    }
    case "effect.delete": {
      const remove = command as EffectDeleteCommand;
      checkRef(host, refs, "effect", remove.effectId, commandId, "effectId", issues);
      const effect = host.project.effects.find((entry) => entry.id === remove.effectId);
      if (
        effect &&
        host.project.automations.some(
          (automation) => (automation.connections[effect.id]?.length ?? 0) > 0,
        )
      ) {
        issue(issues, "error", "EFFECT_IN_USE", "Effect is referenced by an automation.", {
          commandId,
          path: "effectId",
        });
      }
      return;
    }
    case "effect.reorder": {
      const reorder = command as EffectReorderCommand;
      checkRef(host, refs, "effect", reorder.effectId, commandId, "effectId", issues);
      if (reorder.target !== "global") {
        checkRef(host, refs, "layer", reorder.target, commandId, "target", issues);
      }
      const target = reorder.beforeEffectId ?? reorder.afterEffectId;
      if (reorder.index === undefined && !target) {
        issue(issues, "error", "REORDER_TARGET_REQUIRED", "effect.reorder needs a target or index.", { commandId });
      }
      if (target) checkRef(host, refs, "effect", target, commandId, "target", issues);
      return;
    }
    case "analyzer.create": {
      const create = command as AnalyzerCreateCommand;
      if (!create.name.trim()) {
        issue(issues, "error", "ANALYZER_NAME_REQUIRED", "An analyzer needs a name.", { commandId, path: "name" });
      }
      if (create.bind) {
        for (const nodeId of create.bind) {
          checkRef(host, refs, "node", nodeId, commandId, "bind", issues);
        }
      }
      recordRef(refs, "analyzer", create.ref, commandId, issues);
      return;
    }
    case "analyzer.update": {
      const update = command as AnalyzerUpdateCommand;
      checkRef(host, refs, "analyzer", update.analyzerId, commandId, "analyzerId", issues);
      return;
    }
    case "analyzer.delete": {
      const remove = command as AnalyzerDeleteCommand;
      checkRef(host, refs, "analyzer", remove.analyzerId, commandId, "analyzerId", issues);
      const analyzer = host.project.analyzers.find((entry) => entry.id === remove.analyzerId);
      if (analyzer && (analyzer.name === "Default" || analyzer.id === "analyzer:default")) {
        issue(issues, "error", "DEFAULT_ANALYZER", "The Default analyzer is permanent.", {
          commandId,
          path: "analyzerId",
        });
      }
      if (analyzer && (analyzer.users.length > 0 || host.project.layers.some((layer) => layer.audioAnalyzer === analyzer.id))) {
        issue(issues, "error", "ANALYZER_IN_USE", "Analyzer still owns items or layers.", {
          commandId,
          path: "analyzerId",
        });
      }
      return;
    }
    case "analyzer.bind": {
      const bind = command as AnalyzerBindCommand;
      checkRef(host, refs, "analyzer", bind.analyzerId, commandId, "analyzerId", issues);
      for (const nodeId of bind.nodeIds) {
        checkRef(host, refs, "node", nodeId, commandId, "nodeIds", issues);
      }
      return;
    }
    case "automation.create": {
      const create = command as AutomationCreateCommand;
      validateAutomationTarget(host, refs, create.target, create.variant, commandId, issues);
      validateKeyframes(create.keyframes, commandId, issues);
      if (create.type === "audioImpact") {
        validateImpactSettings(
          create.impact as unknown as Record<string, unknown>,
          commandId,
          issues,
        );
      }
      if (create.type === "math" && !create.formula) {
        issue(issues, "error", "FORMULA_REQUIRED", "Math automation needs a formula.", { commandId, path: "formula" });
      }
      if (create.variant === "color" && !create.colors) {
        issue(issues, "error", "COLORS_REQUIRED", "Color automation needs from/to colors.", { commandId, path: "colors" });
      }
      if (create.audioAnalyzer) checkRef(host, refs, "analyzer", create.audioAnalyzer, commandId, "audioAnalyzer", issues);
      if (create.units && (create.units.length !== 5 || !create.units.every(isFiniteNumber))) {
        issue(issues, "error", "UNITS_INVALID", "Math units must be five finite numbers.", { commandId, path: "units" });
      }
      recordRef(refs, "automation", create.ref, commandId, issues);
      return;
    }
    case "automation.update": {
      const update = command as AutomationUpdateCommand;
      checkRef(host, refs, "automation", update.automationId, commandId, "automationId", issues);
      if (update.patch.target) {
        validateAutomationTarget(host, refs, update.patch.target, update.patch.variant, commandId, issues);
      }
      validateKeyframes(update.patch.keyframes, commandId, issues);
      if (update.patch.impact) {
        validateImpactSettings(
          update.patch.impact as unknown as Record<string, unknown>,
          commandId,
          issues,
        );
      }
      if (update.patch.audioAnalyzer) {
        checkRef(host, refs, "analyzer", update.patch.audioAnalyzer, commandId, "audioAnalyzer", issues);
      }
      if (update.patch.units && (update.patch.units.length !== 5 || !update.patch.units.every(isFiniteNumber))) {
        issue(issues, "error", "UNITS_INVALID", "Math units must be five finite numbers.", { commandId, path: "units" });
      }
      return;
    }
    case "automation.delete": {
      const remove = command as AutomationDeleteCommand;
      checkRef(host, refs, "automation", remove.automationId, commandId, "automationId", issues);
      return;
    }
    case "asset.import": {
      const create = command as AssetImportCommand;
      if (!create.name.trim()) {
        issue(issues, "error", "ASSET_NAME_REQUIRED", "An asset needs a name.", { commandId, path: "name" });
      }
      if (create.kind !== "image" && create.kind !== "video") {
        issue(issues, "error", "ASSET_KIND_INVALID", "Asset kind must be image or video.", {
          commandId,
          path: "kind",
        });
      } else {
        validateAssetUrl(create.kind, create.url, commandId, issues);
      }
      if (create.width !== undefined && (!isFiniteNumber(create.width) || create.width < 0)) {
        issue(issues, "error", "ASSET_SIZE_INVALID", "Asset width must be non-negative.", { commandId, path: "width" });
      }
      if (create.height !== undefined && (!isFiniteNumber(create.height) || create.height < 0)) {
        issue(issues, "error", "ASSET_SIZE_INVALID", "Asset height must be non-negative.", { commandId, path: "height" });
      }
      recordRef(refs, "asset", create.ref, commandId, issues);
      return;
    }
    case "asset.remove": {
      const remove = command as AssetRemoveCommand;
      checkRef(host, refs, "asset", remove.assetId, commandId, "assetId", issues);
      return;
    }
    default: {
      const unknown = command as { op?: string };
      issue(issues, "error", "COMMAND_UNKNOWN", `Unknown command "${unknown.op ?? "?"}".`, { commandId });
    }
  }
}

export function validateCommandBatch(
  batch: CommandBatch,
  host: CommandHost,
  knownRefs?: Map<string, RefKind>,
): ValidationReport {
  const issues: ValidationIssue[] = [];
  const refs = knownRefs ?? new Map<string, RefKind>();
  const checked = ["batch.schema", "batch.revision", "batch.refs"];
  if (batch.expectedRevision !== undefined) {
    const current = host.revision();
    if (String(current) !== String(batch.expectedRevision)) {
      issue(
        issues,
        "error",
        "STALE_COMPOSITION",
        "The composition changed after the plan was generated.",
        { path: "expectedRevision" },
      );
    }
  }
  if (host.registryVersion && batch.registryVersion) {
    const current = host.registryVersion();
    if (current && current !== batch.registryVersion) {
      issue(
        issues,
        "error",
        "REGISTRY_VERSION_MISMATCH",
        `Plan targets registry ${batch.registryVersion}; editor has ${current}.`,
        { path: "registryVersion" },
      );
    }
  }
  batch.commands.forEach((command, index) => {
    validateOne(host, refs, command, index, issues);
  });
  return { ok: errorCount(issues) === 0, issues, checked };
}

function addDuplicateIssues(
  issues: ValidationIssue[],
  kind: string,
  entries: readonly { id: string }[],
): void {
  const seen = new Set<string>();
  for (const entry of entries) {
    if (!entry.id) {
      issue(issues, "error", "ID_MISSING", `${kind} has a missing id.`);
      continue;
    }
    if (seen.has(entry.id)) {
      issue(issues, "error", "DUPLICATE_ID", `${kind} id "${entry.id}" is duplicated.`, {
        path: entry.id,
      });
    }
    seen.add(entry.id);
  }
}

function validateStableAssetUrl(url: string, assetId: string, issues: ValidationIssue[]): void {
  if (
    url.startsWith("data:image/") ||
    url.startsWith("data:video/") ||
    url.startsWith("/ai-assets/") ||
    url.startsWith("/media/") ||
    url.startsWith("/creations/") ||
    /^https?:\/\//i.test(url)
  ) {
    return;
  }
  issue(
    issues,
    "error",
    "ASSET_URL_UNSTABLE",
    `Asset "${assetId}" uses a session-only or unsupported URL.`,
    { assetId, path: "assets" },
  );
}

export function compositionIssueKey(issue: ValidationIssue): string {
  return [
    issue.code,
    issue.path ?? "",
    issue.nodeId ?? "",
    issue.layerId ?? "",
    issue.effectId ?? "",
    issue.analyzerId ?? "",
    issue.automationId ?? "",
    issue.assetId ?? "",
  ].join("|");
}

export function validateComposition(host: CommandHost): ValidationReport {
  const project: Project = host.project;
  const issues: ValidationIssue[] = [];
  const checked = [
    "ids",
    "layers",
    "nodes",
    "assets",
    "effects",
    "analyzers",
    "automations",
    "groups",
  ];
  addDuplicateIssues(issues, "layer", project.layers);
  addDuplicateIssues(issues, "node", project.nodes);
  addDuplicateIssues(issues, "asset", project.assets);
  addDuplicateIssues(issues, "effect", project.effects);
  addDuplicateIssues(issues, "analyzer", project.analyzers);
  addDuplicateIssues(issues, "automation", project.automations);

  const nodeIds = new Set(project.nodes.map((node) => node.id));
  const layerIds = new Set(project.layers.map((layer) => layer.id));
  const assetIds = new Set(project.assets.map((asset) => asset.id));
  const analyzerIds = new Set(project.analyzers.map((analyzer) => analyzer.id));
  const effectIds = new Set(project.effects.map((effect) => effect.id));
  const automationIds = new Set(project.automations.map((automation) => automation.id));
  const nodeLayer = new Map<string, number>();

  for (const asset of project.assets) {
    validateStableAssetUrl(asset.url, asset.id, issues);
  }

  for (const layer of project.layers) {
    for (const nodeId of layer.nodeIds) {
      if (!nodeIds.has(nodeId)) {
        issue(issues, "error", "LAYER_NODE_MISSING", `Layer "${layer.name}" references a missing node.`, {
          layerId: layer.id,
          nodeId,
        });
      }
      const count = (nodeLayer.get(nodeId) ?? 0) + 1;
      nodeLayer.set(nodeId, count);
      if (count > 1) {
        issue(issues, "error", "NODE_MULTI_LAYER", `Node "${nodeId}" belongs to more than one layer.`, {
          layerId: layer.id,
          nodeId,
        });
      }
    }
    if (layer.audioAnalyzer && !analyzerIds.has(layer.audioAnalyzer)) {
      issue(issues, "error", "LAYER_ANALYZER_MISSING", `Layer "${layer.name}" points at a missing analyzer.`, {
        layerId: layer.id,
      });
    }
    if (layer.camera && !validateCamera(layer.camera)) {
      issue(issues, "error", "LAYER_CAMERA_INVALID", `Layer "${layer.name}" has an invalid camera.`, {
        layerId: layer.id,
      });
    }
    if (layer.transform && !validateTransform(layer.transform)) {
      issue(issues, "error", "LAYER_TRANSFORM_INVALID", `Layer "${layer.name}" has an invalid transform.`, {
        layerId: layer.id,
      });
    }
  }

  for (const node of project.nodes) {
    if (node.analyzerId && !analyzerIds.has(node.analyzerId)) {
      issue(issues, "error", "NODE_ANALYZER_MISSING", `Node "${node.name}" points at a missing analyzer.`, {
        nodeId: node.id,
      });
    }
    if (!nodeLayer.has(node.id)) {
      issue(issues, "warning", "NODE_UNLAYERED", `Node "${node.name}" is not assigned to a composition layer.`, {
        nodeId: node.id,
      });
    }
    for (const [path, value] of node.objectMapping) {
      if (!Number.isFinite(value)) {
        issue(issues, "error", "NODE_MAPPING_INVALID", `Node "${node.name}" has a non-finite "${path}".`, {
          nodeId: node.id,
          path,
        });
      }
    }
    const assetId = (node as unknown as { assetId?: string | null }).assetId;
    if (assetId && !assetIds.has(assetId)) {
      issue(issues, "error", "NODE_ASSET_MISSING", `Node "${node.name}" references a missing asset.`, {
        nodeId: node.id,
        assetId,
      });
    }
  }

  for (const effect of project.effects) {
    if (effect.targets.length === 0) {
      issue(issues, "error", "EFFECT_TARGET_REQUIRED", `Effect "${effect.name}" has no target.`, {
        effectId: effect.id,
      });
    }
    for (const target of effect.targets) {
      if (target !== GLOBAL_TARGET && !layerIds.has(target)) {
        issue(issues, "error", "EFFECT_TARGET_MISSING", `Effect "${effect.name}" targets a missing layer.`, {
          effectId: effect.id,
          path: target,
        });
      }
    }
    const definition = definitionsFor(effect.type);
    if (!definition) {
      issue(issues, "warning", "EFFECT_UNKNOWN", `Effect type "${effect.type}" is not in the catalogue.`, {
        effectId: effect.id,
      });
    } else {
      for (const [key, value] of Object.entries(effect.params)) {
        const spec = definition.params.find((entry) => entry.key === key);
        if (!spec) {
          issue(issues, "warning", "EFFECT_PARAM_UNKNOWN", `Effect "${effect.name}" has unknown param "${key}".`, {
            effectId: effect.id,
            path: key,
          });
        } else if (typeof value === "number" && !Number.isFinite(value)) {
          issue(issues, "error", "EFFECT_PARAM_INVALID", `Effect "${effect.name}" has a non-finite "${key}".`, {
            effectId: effect.id,
            path: key,
          });
        }
      }
    }
    if (effect.time && (effect.time[1] < effect.time[0] || !effect.time.every(Number.isFinite))) {
      issue(issues, "error", "EFFECT_TIME_INVALID", `Effect "${effect.name}" has an invalid time range.`, {
        effectId: effect.id,
      });
    }
  }

  for (const analyzer of project.analyzers) {
    const [low, high] = analyzer.frequencyRange;
    if (!Number.isFinite(low) || !Number.isFinite(high) || low < 0 || high <= low) {
      issue(issues, "error", "ANALYZER_RANGE_INVALID", `Analyzer "${analyzer.name}" has an invalid frequency range.`, {
        analyzerId: analyzer.id,
      });
    }
    if (!Number.isFinite(analyzer.sampleOutCount) || analyzer.sampleOutCount <= 0) {
      issue(issues, "error", "ANALYZER_COUNT_INVALID", `Analyzer "${analyzer.name}" has an invalid band count.`, {
        analyzerId: analyzer.id,
      });
    }
    for (const userId of analyzer.users) {
      if (!nodeIds.has(userId)) {
        issue(issues, "warning", "ANALYZER_USER_MISSING", `Analyzer "${analyzer.name}" owns a missing node.`, {
          analyzerId: analyzer.id,
          nodeId: userId,
        });
      }
    }
  }

  for (const automation of project.automations) {
    if (automation.nodeId) {
      if (!nodeIds.has(automation.nodeId)) {
        issue(issues, "error", "AUTOMATION_NODE_MISSING", "Automation points at a missing node.", {
          automationId: automation.id,
          nodeId: automation.nodeId,
        });
      } else if (automation.propertyId) {
        const node = host.findNode(automation.nodeId);
        const controller = node
          ?.createControllerSetups()
          .controllers.find((entry) => entry.id === automation.propertyId);
        if (!controller) {
          issue(issues, "error", "AUTOMATION_TARGET_INVALID", "Automation points at a missing controller.", {
            automationId: automation.id,
            nodeId: automation.nodeId,
            path: automation.propertyId,
          });
        }
      }
    }
    for (const [effectId, params] of Object.entries(automation.connections)) {
      if (!effectIds.has(effectId)) {
        issue(issues, "error", "AUTOMATION_EFFECT_MISSING", "Automation points at a missing effect.", {
          automationId: automation.id,
          effectId,
        });
        continue;
      }
      const effect = project.effects.find((entry) => entry.id === effectId);
      const definition = effect ? definitionsFor(effect.type) : undefined;
      for (const param of params) {
        if (!definition?.params.some((entry) => entry.key === param)) {
          issue(issues, "error", "AUTOMATION_EFFECT_PARAM_MISSING", "Automation points at a missing effect parameter.", {
            automationId: automation.id,
            effectId,
            path: param,
          });
        }
      }
    }
    for (const targetId of Object.keys(automation.automationConnections ?? {})) {
      if (!automationIds.has(targetId)) {
        issue(issues, "error", "AUTOMATION_LINK_MISSING", "Automation points at a missing automation.", {
          automationId: automation.id,
          path: targetId,
        });
      }
    }
    if (automation.audioAnalyzer && !analyzerIds.has(automation.audioAnalyzer)) {
      issue(issues, "error", "AUTOMATION_ANALYZER_MISSING", "Automation points at a missing analyzer.", {
        automationId: automation.id,
        analyzerId: automation.audioAnalyzer,
      });
    }
    if (automation.type === "audioImpact") {
      if (!automation.impact) {
        issue(issues, "error", "IMPACT_REQUIRED", "Audio-impact automation has no settings.", {
          automationId: automation.id,
        });
      }
      if (!(project.audioImpactMax > 0)) {
        issue(issues, "warning", "IMPACT_NO_AUDIO", "Audio-impact automation has no normaliser until a track is loaded.", {
          automationId: automation.id,
        });
      }
    }
    if (automation.type === "math" && !automation.formula) {
      issue(issues, "error", "FORMULA_REQUIRED", "Math automation has no formula.", {
        automationId: automation.id,
      });
    }
    for (const keyframe of automation.keyframes) {
      if (!Number.isFinite(keyframe.t) || keyframe.t < 0 || !Number.isFinite(keyframe.value) || !EASINGS.has(keyframe.easing)) {
        issue(issues, "error", "KEYFRAME_INVALID", "Automation has an invalid keyframe.", {
          automationId: automation.id,
        });
      }
    }
    if (automation.variant === "color" && !automation.colors) {
      issue(issues, "error", "COLORS_REQUIRED", "Color automation has no endpoints.", {
        automationId: automation.id,
      });
    }
    if (automation.groupId && !project.automationGroups.some((group) => group.id === automation.groupId)) {
      issue(issues, "error", "AUTOMATION_GROUP_MISSING", "Automation points at a missing group.", {
        automationId: automation.id,
      });
    }
  }

  for (const group of project.automationGroups) {
    for (const childId of group.children) {
      if (!automationIds.has(childId)) {
        issue(issues, "warning", "AUTOMATION_GROUP_CHILD_MISSING", "Automation group contains a missing row.", {
          path: childId,
        });
      }
    }
  }

  const stats = {
    nodes: project.nodes.length,
    layers: project.layers.length,
    effects: project.effects.length,
    analyzers: project.analyzers.length,
    automations: project.automations.length,
    assets: project.assets.length,
  };
  const heavyNodes = new Set<string>([
    NodeKind.Butterchurn,
    NodeKind.ShaderItem,
    NodeKind.Model,
    NodeKind.SphericalField,
    NodeKind.InstancedParticleSystem,
    NodeKind.ParticleSystem,
    NodeKind.ParticleLines,
    NodeKind.Confetti,
  ]);
  const heavyCount = project.nodes.filter((node) => heavyNodes.has(node.kind)).length;
  if (heavyCount > 8) {
    issue(issues, "warning", "PERFORMANCE_HEAVY_NODES", `${heavyCount} heavy nodes are active; check frame time.`, {
      path: "performance",
    });
  }
  return {
    ok: errorCount(issues) === 0,
    issues,
    checked,
    stats,
  };
}


