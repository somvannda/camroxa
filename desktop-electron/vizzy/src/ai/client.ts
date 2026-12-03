/**
 * Editor-side AI Studio client.
 *
 * The host owns auth and the backend SSE stream. This module turns the panel's
 * composer payload into a host `aiStart` request and maps streamed events onto
 * the panel's transcript/stage view. It never sees provider keys or raw URLs.
 */
import type { VizzyAiStudioEventPayload, VizzyHostBridge } from "../host/bridge";
import { AiBuildSession, readStageCommands } from "./apply";
import { readAudioStatus } from "./audio";
import { buildCapabilityRegistry } from "./capabilities";
import { getCommandHost } from "./commands";
import type { EditorMutationCommand } from "./command-types";
import { buildCapabilityDigest } from "./digest";
import { buildSemanticSnapshot, readSelection } from "./semantic";
import {
  getAiPanel,
  type AiPromptPayload,
  type AiStage,
} from "./ui/panel";

const bridge = (
  window as unknown as { camxoraVizzy?: VizzyHostBridge }
).camxoraVizzy;

const MAX_REFERENCE_BYTES = 12 * 1024 * 1024;

let capabilityPayload:
  | { digest: Record<string, unknown>; registryVersion: string }
  | null = null;

function editorCapabilities(): {
  digest: Record<string, unknown>;
  registryVersion: string;
} {
  if (!capabilityPayload) {
    const version = (globalThis as { __CAMXORA_EDITOR_VERSION__?: unknown })
      .__CAMXORA_EDITOR_VERSION__;
    const registry = buildCapabilityRegistry({
      editorVersion:
        typeof version === "string" && version.length > 0 ? version : "unknown",
    });
    const digest = buildCapabilityDigest(registry);
    capabilityPayload = {
      digest: digest as unknown as Record<string, unknown>,
      registryVersion: digest.registryVersion,
    };
  }
  return capabilityPayload;
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    if (file.size > MAX_REFERENCE_BYTES) {
      reject(new Error("Reference images must be 12 MB or smaller."));
      return;
    }
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(String(reader.result ?? "")));
    reader.addEventListener("error", () => reject(reader.error));
    reader.readAsDataURL(file);
  });
}

function install(): void {
  const panel = getAiPanel();
  if (!panel || !bridge?.aiStart || !bridge.onAiEvent) return;

  let activeTaskId: string | null = null;
  let stages: AiStage[] = [];
  let build: AiBuildSession | null = null;
  let buildTaskId: string | null = null;
  let buildFailed = false;
  let lastPrompt = "";
  let lastBuildOptions: Record<string, unknown> = {};
  let lastResolvedRefs: Record<string, string> = {};
  let lastQuality: Record<string, unknown> | null = null;
  let reportNoticeShown = false;
  let buildStages: Array<{ stageId: string; title: string; commands: unknown[] }> = [];
  let buildAssets: Array<Record<string, unknown>> = [];
  let pendingRepairs: Array<{
    kind: string;
    target: string;
    property?: string;
    param?: string;
    value?: number | string | boolean;
    reason?: string;
  }> = [];

  const captureStageFrame = (): string | null => {
    const canvas = document.querySelector<HTMLCanvasElement>("#stage");
    if (!canvas || !canvas.width || !canvas.height) return null;
    try {
      return canvas.toDataURL("image/jpeg", 0.82);
    } catch {
      return null;
    }
  };

  const persistBuildReport = async (
    taskId: string,
    summary: string,
  ): Promise<void> => {
    if (!bridge?.saveBuildReport) return;
    const host = getCommandHost();
    let composition: unknown = null;
    try {
      const capabilities = editorCapabilities();
      composition = buildSemanticSnapshot(host, {
        selection: readSelection(),
        audio: readAudioStatus(),
        registryVersion: capabilities.registryVersion,
      });
    } catch {
      composition = null;
    }
    const report = {
      taskId,
      prompt: lastPrompt,
      summary,
      mode: lastBuildOptions.mode ?? null,
      options: lastBuildOptions,
      createdAt: new Date().toISOString(),
      stages: buildStages,
      assets: buildAssets,
      resolvedRefs: lastResolvedRefs,
      quality: lastQuality,
      composition,
    };
    try {
      const saved = await bridge.saveBuildReport(report);
      if (!reportNoticeShown) {
        reportNoticeShown = true;
        panel.addMessage("system", `Build JSON saved: ${saved.path}`);
      }
      panel.setResultActions(true, {
        report: () => {
          void bridge.openBuildReport?.(saved.path);
        },
      });
    } catch (error) {
      console.warn("AI build report could not be saved", error);
    }
  };

  const applyQualityRepairs = (): void => {
    if (pendingRepairs.length === 0) return;
    const host = getCommandHost();
    const commands: EditorMutationCommand[] = [];
    pendingRepairs.forEach((repair, index) => {
      const target = repair.target.trim().toLowerCase();
      if (repair.kind === "node.property") {
        const node =
          host.project.nodes.find(
            (entry) => entry.name.trim().toLowerCase() === target,
          ) ?? host.project.nodes.find((entry) => entry.id === repair.target);
        if (!node || !repair.property || typeof repair.value !== "number") return;
        const paths = new Set(node.animatablePaths());
        if (!paths.has(repair.property)) return;
        commands.push({
          id: `quality-node-${index}`,
          op: "node.setProps",
          nodeId: node.id,
          mapping: { [repair.property]: repair.value },
        });
        return;
      }
      if (repair.kind === "effect.param") {
        const effect = host.project.effects.find(
          (entry) =>
            entry.name.trim().toLowerCase() === target ||
            entry.type.trim().toLowerCase() === target,
        );
        if (!effect || !repair.param || typeof repair.value !== "number") return;
        const params = (effect as { params?: Record<string, unknown> }).params;
        if (!params || !(repair.param in params)) return;
        commands.push({
          id: `quality-effect-${index}`,
          op: "effect.update",
          effectId: effect.id,
          patch: { params: { [repair.param]: repair.value } },
        });
      }
    });
    if (commands.length === 0) {
      console.warn("AI quality repairs were not applicable", pendingRepairs);
      pendingRepairs = [];
      panel.addMessage("system", "The quality report had no applicable fixes.");
      return;
    }
    const repairBuild = new AiBuildSession({ label: "AI quality pass" });
    const result = repairBuild.applyStage("quality", commands);
    if (!result.ok) {
      repairBuild.abort();
      panel.setStatus("error");
      panel.addMessage(
        "system",
        result.message ?? "The quality fixes could not be applied.",
      );
      return;
    }
    repairBuild.complete();
    pendingRepairs = [];
    panel.setResultActions(false);
    panel.setResultActions(true, {
      undo: () => {
        const editor = globalThis as { editHistory?: { undo(): void } };
        editor.editHistory?.undo();
      },
    });
    panel.setStatus("ready", "Refined");
    panel.addMessage(
      "system",
      "Applied the AI quality fixes. Undo if you prefer the previous frame.",
    );
  };

  const critiqueBuild = async (taskId: string, summary: string): Promise<void> => {
    if (!taskId || !lastPrompt || !bridge?.aiCritique) return;
    // Review a representative frame: past the intro fade, then restore the
    // playhead so the quality pass does not move the user's timeline.
    const editor = globalThis as {
      editorSeek?: (seconds: number) => void;
      editorTime?: () => number;
    };
    const previousTime = editor.editorTime?.() ?? 0;
    editor.editorSeek?.(Math.max(previousTime, 2));
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
    });
    const image = captureStageFrame();
    editor.editorSeek?.(previousTime);
    if (!image) return;
    const host = getCommandHost();
    const nodes = host.project.nodes.slice(0, 200).map((node) => ({
      id: node.id,
      name: node.name,
      kind: node.kind,
      paths: node.animatablePaths(),
    }));
    const effects = host.project.effects.slice(0, 100).map((effect) => ({
      id: effect.id,
      name: effect.name,
      type: effect.type,
    }));
    try {
      const raw = await bridge.aiCritique({
        taskId,
        prompt: lastPrompt,
        summary,
        image,
        nodes,
        effects,
      });
      const report = objectValue(raw);
      if (!report || typeof report.score !== "number") return;
      const verdict =
        typeof report.verdict === "string" ? report.verdict : "Review complete";
      panel.addMessage(
        "system",
        `Quality ${report.score.toFixed(1)}/10 — ${verdict}`,
      );
      const issues = Array.isArray(report.issues) ? report.issues : [];
      for (const entry of issues.slice(0, 3)) {
        const issue = objectValue(entry);
        if (!issue || typeof issue.message !== "string") continue;
        panel.addMessage("system", issue.message);
      }
      const repairs = Array.isArray(report.repairs) ? report.repairs : [];
      pendingRepairs = repairs
        .map((entry) => objectValue(entry))
        .filter((entry): entry is Record<string, unknown> => Boolean(entry))
        .map((entry) => ({
          kind: typeof entry.kind === "string" ? entry.kind : "",
          target: typeof entry.target === "string" ? entry.target : "",
          property:
            typeof entry.property === "string" ? entry.property : undefined,
          param: typeof entry.param === "string" ? entry.param : undefined,
          value:
            typeof entry.value === "number" ||
            typeof entry.value === "string" ||
            typeof entry.value === "boolean"
              ? entry.value
              : undefined,
          reason: typeof entry.reason === "string" ? entry.reason : undefined,
        }))
        .filter((entry) => entry.kind && entry.target);
      lastQuality = {
        score: report.score,
        verdict,
        issues,
        repairs: pendingRepairs,
      };
      void persistBuildReport(taskId, summary);
      if (pendingRepairs.length > 0) {
        panel.setResultActions(true, { repair: applyQualityRepairs });
      }
    } catch (error) {
      console.warn("AI quality review unavailable", error);
    }
  };

  const beginBuild = (taskId: string): void => {
    build?.abort();
    build = new AiBuildSession();
    if (buildTaskId !== taskId) {
      buildStages = [];
      buildAssets = [];
      lastQuality = null;
      lastResolvedRefs = {};
      reportNoticeShown = false;
    }
    buildTaskId = taskId;
    buildFailed = false;
  };

  const abortBuild = (): void => {
    build?.abort();
    build = null;
    buildTaskId = null;
  };

  const setStages = (next: AiStage[]): void => {
    stages = next;
    panel.setStages(stages);
  };

  const findStage = (id: string): AiStage | undefined =>
    stages.find((stage) => stage.id === id);

  const upsertStage = (
    id: string,
    label: string,
    status: AiStage["status"],
    detail?: string,
  ): void => {
    const existing = findStage(id);
    if (existing) {
      existing.label = label || existing.label;
      existing.status = status;
      if (detail !== undefined) existing.detail = detail;
    } else {
      stages.push({ id, label: label || id, status, detail });
    }
    panel.setStages(stages);
  };

  const completeActiveTask = (): void => {
    activeTaskId = null;
    panel.setBusy(false);
  };

  const handleEvent = (payload: VizzyAiStudioEventPayload): void => {
    if (!payload || typeof payload.taskId !== "string") return;
    if (activeTaskId && payload.taskId !== activeTaskId) return;
    if (!activeTaskId) activeTaskId = payload.taskId;
    const event = payload.event;
    const data = objectValue(event.data) ?? {};

    if (event.event === "task.started" || event.event === "task.queued") {
      panel.setStatus("working", event.event === "task.queued" ? "Queued" : "Planning");
      return;
    }

    if (event.event === "plan.created") {
      const planned = Array.isArray(data.stages) ? data.stages : [];
      const next: AiStage[] = [];
      for (const entry of planned) {
        const stage = objectValue(entry);
        if (!stage) continue;
        const id =
          typeof stage.id === "string"
            ? stage.id
            : typeof stage.title === "string"
              ? stage.title
              : `stage-${next.length + 1}`;
        const label =
          typeof stage.title === "string"
            ? stage.title
            : typeof stage.label === "string"
              ? stage.label
              : id;
        next.push({ id, label, status: "pending" });
      }
      if (next.length > 0) setStages(next);
      const recreation = objectValue(data.recreation);
      if (recreation?.approximate === true) {
        const notes = Array.isArray(recreation.notes)
          ? recreation.notes.filter((note): note is string => typeof note === "string")
          : [];
        panel.setNotice(
          ["Reference reconstruction is an approximation.", ...notes].join(" "),
        );
      } else {
        panel.setNotice(null);
      }
      const validation = objectValue(data.validation);
      const issues = Array.isArray(validation?.issues) ? validation.issues : [];
      for (const entry of issues) {
        const issue = objectValue(entry);
        if (!issue) continue;
        if (issue.severity !== "warning" && issue.severity !== "error") {
          continue;
        }
        const message = typeof issue.message === "string" ? issue.message : "";
        if (message) panel.addMessage("system", message);
      }
      beginBuild(payload.taskId);
      return;
    }

    if (event.event === "asset.reused") {
      const name =
        typeof data.name === "string" && data.name ? data.name : "An asset";
      panel.addMessage("system", `Reused existing asset: ${name}`);
      return;
    }

    if (event.event === "asset.local") {
      if (buildFailed) return;
      if (buildTaskId && payload.taskId !== buildTaskId) return;
      if (!build || !build.active) beginBuild(payload.taskId);
      const planAssetId =
        typeof data.planAssetId === "string" ? data.planAssetId : "";
      const url = typeof data.url === "string" ? data.url : "";
      const name =
        typeof data.name === "string" && data.name ? data.name : "Generated asset";
      if (!planAssetId || !url) {
        buildFailed = true;
        panel.setStatus("error", "Asset failed");
        panel.addMessage("system", "A generated asset could not be imported.");
        return;
      }
      const width = typeof data.width === "number" ? data.width : undefined;
      const height = typeof data.height === "number" ? data.height : undefined;
      const applied = build.applyStage("assets", [
        {
          id: `asset-import-${planAssetId}`,
          op: "asset.import",
          ref: planAssetId,
          name,
          kind: "image",
          url,
          width,
          height,
          source: "generated",
        },
      ]);
      if (!applied.ok) {
        buildFailed = true;
        build = null;
        buildTaskId = null;
        const message =
          applied.message ?? "A generated asset could not be imported.";
        panel.setStatus("error", "Asset failed");
        panel.addMessage("system", message);
      } else {
        buildAssets.push({
          planAssetId,
          assetId: build?.resolvedRefs[planAssetId] ?? null,
          name,
          url,
          width,
          height,
        });
        if (data.transparent === false && data.transparency === "unsupported") {
          panel.addMessage(
            "system",
            `"${name}" is opaque: this image model cannot output transparency.`,
          );
        }
      }
      return;
    }

    if (event.event === "asset.failed") {
      buildFailed = true;
      build?.abort();
      build = null;
      buildTaskId = null;
      const message =
        typeof data.message === "string"
          ? data.message
          : "A generated asset could not be created.";
      panel.setStatus("error", "Asset failed");
      panel.addMessage("system", message);
      return;
    }

    if (event.event === "stage.commands") {
      if (buildFailed) return;
      if (buildTaskId && payload.taskId !== buildTaskId) return;
      const parsed = readStageCommands(data.stageId, data.commands);
      if (!parsed || parsed.commands.length === 0) return;
      if (!build || !build.active) beginBuild(payload.taskId);
      const applied = build.applyStage(parsed.stageId, parsed.commands);
      if (!applied.ok) {
        buildFailed = true;
        const message = applied.message ?? "The AI stage could not be applied.";
        upsertStage(
          parsed.stageId,
          findStage(parsed.stageId)?.label ?? parsed.stageId,
          "error",
          message,
        );
        panel.setStatus("error", "Stage failed");
        panel.addMessage("system", message);
      } else {
        const title = findStage(parsed.stageId)?.label ?? parsed.stageId;
        const entry = {
          stageId: parsed.stageId,
          title,
          commands: parsed.commands as unknown[],
        };
        const index = buildStages.findIndex(
          (stage) => stage.stageId === parsed.stageId,
        );
        if (index >= 0) buildStages[index] = entry;
        else buildStages.push(entry);
      }
      return;
    }

    if (event.event === "stage.started" || event.event === "stage.progress") {
      const id =
        typeof data.stageId === "string"
          ? data.stageId
          : typeof data.id === "string"
            ? data.id
            : typeof data.stage === "string"
              ? data.stage
              : `stage-${stages.length + 1}`;
      const label =
        typeof data.title === "string"
          ? data.title
          : typeof data.label === "string"
            ? data.label
            : id;
      const detail =
        typeof data.detail === "string"
          ? data.detail
          : typeof data.message === "string"
            ? data.message
            : undefined;
      upsertStage(
        id,
        label,
        event.event === "stage.started" ? "active" : findStage(id)?.status ?? "active",
        detail,
      );
      panel.setStatus("working", label);
      return;
    }

    if (event.event === "stage.completed") {
      const id =
        typeof data.stageId === "string"
          ? data.stageId
          : typeof data.id === "string"
            ? data.id
            : typeof data.stage === "string"
              ? data.stage
              : `stage-${stages.length}`;
      upsertStage(
        id,
        typeof data.title === "string" ? data.title : findStage(id)?.label ?? id,
        "done",
        typeof data.detail === "string" ? data.detail : undefined,
      );
      return;
    }

    if (event.event === "asset.ready") {
      const name =
        typeof data.name === "string"
          ? data.name
          : typeof data.assetId === "string"
            ? data.assetId
            : "asset";
      panel.addMessage("system", `Asset ready: ${name}`);
      return;
    }

    if (event.event === "stage.failed" || event.event === "task.failed") {
      const id =
        typeof data.stageId === "string"
          ? data.stageId
          : typeof data.stage === "string"
            ? data.stage
            : "task";
      const message =
        typeof data.message === "string" ? data.message : "The AI build failed.";
      abortBuild();
      buildFailed = true;
      upsertStage(
        id,
        typeof data.title === "string" ? data.title : findStage(id)?.label ?? "AI build",
        "error",
        message,
      );
      completeActiveTask();
      panel.setStatus("error");
      panel.addMessage("system", message);
      return;
    }

    if (event.event === "task.cancelled") {
      abortBuild();
      completeActiveTask();
      panel.setStatus("stopped", "Cancelled");
      panel.addMessage("system", "The AI build was cancelled. No partial build was committed.");
      return;
    }

    if (event.event === "task.completed") {
      const finished = build?.complete();
      lastResolvedRefs = build?.resolvedRefs ?? {};
      build = null;
      buildTaskId = null;
      const canUndo = finished?.canUndo ?? false;
      completeActiveTask();
      if (buildFailed) {
        buildFailed = false;
        panel.setStatus("error");
        panel.addMessage(
          "system",
          "The AI build was rolled back because a stage could not be applied.",
        );
        return;
      }
      const summary =
        typeof data.summary === "string"
          ? data.summary
          : "The AI build finished. Review the composition and keep editing.";
      panel.setStatus("ready", "Complete");
      panel.addMessage("assistant", summary);
      const usage = objectValue(data.usage);
      const calls = typeof usage?.calls === "number" ? usage.calls : 0;
      const cost = typeof usage?.cost === "number" ? usage.cost : 0;
      if (calls > 0) {
        panel.addMessage(
          "system",
          `Estimated model cost: $${cost.toFixed(4)} across ${calls} call${calls === 1 ? "" : "s"}.`,
        );
      }
      const credits = objectValue(data.credits);
      const displayCredits =
        typeof credits?.displayTotal === "number" ? credits.displayTotal : 0;
      if (displayCredits > 0) {
        panel.addMessage(
          "system",
          `Credits used: ${displayCredits.toFixed(4).replace(/0+$/, "").replace(/\.$/, "")}.`,
        );
      }
      if (canUndo) {
        panel.setResultActions(true, {
          undo: () => {
            const editor = globalThis as { editHistory?: { undo(): void } };
            editor.editHistory?.undo();
          },
        });
      }
      const completedTaskId =
        typeof payload.taskId === "string" ? payload.taskId : "";
      if (completedTaskId) {
        void persistBuildReport(completedTaskId, summary);
        void critiqueBuild(completedTaskId, summary);
      }
      return;
    }

    if (event.event === "stream.failed") {
      build?.abort();
      build = null;
      buildTaskId = null;
      completeActiveTask();
      panel.setStatus("error");
      panel.addMessage(
        "system",
        typeof data.message === "string"
          ? data.message
          : "The AI event stream ended unexpectedly.",
      );
    }
  };

  bridge.onAiEvent(handleEvent);

  let lastScopeLabel: string | null | undefined;
  const syncScope = (): void => {
    const selection = readSelection();
    const label = selection.nodeId
      ? selection.nodeName || "Selected item"
      : selection.layerId
        ? selection.layerName || "Selected layer"
        : null;
    if (label === lastScopeLabel) return;
    lastScopeLabel = label;
    panel.setScope(label);
  };
  syncScope();
  window.setInterval(syncScope, 400);

  panel.onSubmit(async (payload: AiPromptPayload) => {
    if (activeTaskId) return;
    lastPrompt = payload.prompt;
    lastBuildOptions = {
      style: payload.style,
      aspect: payload.aspect,
      resolution: payload.resolution,
      mode: payload.mode,
      scope: payload.scope ? "selection" : null,
    };
    build?.abort();
    build = null;
    buildTaskId = null;
    buildFailed = false;
    panel.setNotice(null);
    panel.setBusy(true);
    panel.setStatus("working", "Starting");
    setStages([]);
    panel.setResultActions(false);
    try {
      const referenceImage = payload.referenceFile
        ? await readFileAsDataUrl(payload.referenceFile)
        : undefined;
      const capabilities = editorCapabilities();
      let composition: Record<string, unknown> | undefined;
      let revision: string | undefined;
      try {
        const host = getCommandHost();
        composition = buildSemanticSnapshot(host, {
          selection: readSelection(),
          audio: readAudioStatus(),
          registryVersion: capabilities.registryVersion,
        });
        revision = host.revision();
      } catch {
        composition = undefined;
        revision = undefined;
      }
      const result = await bridge.aiStart?.({
        mode: payload.mode,
        prompt: payload.prompt,
        referenceImage,
        composition,
        revision,
        registryVersion: capabilities.registryVersion,
        capabilities: capabilities.digest,
        options: {
          style: payload.style,
          aspect: payload.aspect,
          resolution: payload.resolution,
          scope: payload.scope ? "selection" : null,
        },
      });
      if (!result?.taskId) throw new Error("The AI Studio did not return a task.");
      activeTaskId = result.taskId;
      panel.setStatus("working", "Planning");
    } catch (error) {
      completeActiveTask();
      panel.setStatus("error");
      panel.addMessage(
        "system",
        error instanceof Error ? error.message : "The AI request could not start.",
      );
    }
  });

  panel.onStop(() => {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    panel.setStatus("stopped", "Cancelling");
    void bridge
      .aiCancel?.(taskId)
      .then(() => {
        build?.abort();
        build = null;
        buildTaskId = null;
      })
      .catch((error: unknown) => {
        panel.setStatus("error");
        panel.addMessage(
          "system",
          error instanceof Error ? error.message : "The AI task could not be cancelled.",
        );
      });
  });

  panel.onNewChat(() => {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    activeTaskId = null;
    panel.setNotice(null);
    build?.abort();
    build = null;
    buildTaskId = null;
    void bridge.aiCancel?.(taskId).catch(() => undefined);
  });
}

install();
