/**
 * Production host for the Vizzy `WebContentsView`.
 *
 * One instance lives in the main process. The renderer attaches it to the
 * rectangle it reserves for the editor, sends new bounds on resize, and detaches
 * it when the route unmounts. The view is sandboxed, has its own preload and can
 * only reach the native project store through the `vizzy:bridge` messages and
 * the two project IPC channels validated here.
 *
 * Crash policy: a renderer crash marks the state, tells the shell and reloads
 * once with a small budget, so a broken project cannot kill the app.
 */
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { BrowserWindow, dialog, shell, type WebContents, WebContentsView } from "electron";
import type {
  VizzyBounds,
  VizzyExportOutcome,
  VizzyExportProgress,
  VizzyExportSettingsInput,
  VizzyOpenResult,
  VizzyProbe,
  VizzyRenderSummary,
  VizzySaveResult,
  VizzyState,
} from "../shared/types";
import { logger } from "../services/logger";
import { allowPickedFile, createMediaUrl } from "../services/media";
import { VIZZY_INDEX_URL } from "./assets";
import {
  createVizzyBridge,
  type VizzyAiCommandKind,
  type VizzyAiReply,
  type VizzyBridge,
} from "./bridge";
import {
  cancelAiStudioTask,
  critiqueAiStudioFrame,
  fetchAiStudioAsset,
  startAiStudioTask,
  subscribeAiStudioEvents,
  type AiStudioCritiqueEffect,
  type AiStudioCritiqueNode,
  type AiStudioCritiqueResult,
  type AiStudioEvent,
  type AiStudioStartResult,
  type AiStudioTaskRequest,
} from "./ai-studio-client";
import {
  extensionForMime,
  writeAiAssetToRoot,
} from "../services/ai-assets";
import { VizzyExportSession } from "./export-session";
import {
  atomicWriteText,
  ensureProjectsDir,
  isInsidePath,
  parseProjectText,
  readProjectFile,
  serialiseProjectFile,
  projectFilePath,
} from "./project-store";
import { OffscreenVizzyRenderer } from "./render-window";
import {
  deleteRenderFile,
  ensureRendersDir,
  listRenderFiles,
  managedRenderPath,
  type VizzyProjectInfo,
} from "./renders";

const CRASH_RELOAD_WINDOW_MS = 60_000;
const CRASH_RELOAD_BUDGET = 3;
const ACK_TIMEOUT_MS = 8_000;
const AI_REQUEST_TIMEOUT_MS = 90_000;
/** Decoding and analysing a run track may take a little while on a long song. */
const AUDIO_LOAD_TIMEOUT_MS = 180_000;
/** How long a re-shown view gets to paint before `capturePage()`. */
const THUMBNAIL_PAINT_TIMEOUT_MS = 2_000;
/** `camxora-vizzy://vizzy` — the only origin the editor may navigate to. */
const VIZZY_ORIGIN = new URL(VIZZY_INDEX_URL).origin;

/**
 * The editor's own chrome (topbar + status line) is hidden when embedded in
 * Camxora: the shell strip already owns project actions and the app frame.
 * `--topbar` is set to 0 so the grid loses the row instead of leaving a gap.
 */
const EMBEDDED_EDITOR_CSS = `
  :root { --topbar: 42px !important; --rail: 0px !important; }
  #topbar, #status { display: none !important; }
  #app { grid-template-rows: var(--topbar) minmax(0, 1fr) var(--track-size, 30%) 0 !important; }
  #app[data-layout="3"] {
    grid-template-rows:
      var(--topbar) minmax(150px, 1.1fr) minmax(140px, 1fr)
      minmax(150px, 1fr) minmax(100px, 0.8fr) 0 !important;
  }
  #app[data-layout="4"] {
    grid-template-rows: var(--topbar) minmax(0, 3fr) minmax(0, 1fr) 0 !important;
  }
`;

export interface VizzyHostDeps {
  /** The shell window the view is attached to. */
  getWindow: () => BrowserWindow | null;
  /** `dist-electron/vizzy-preload.cjs`. */
  preloadPath: string;
  /** `vizzy-dist/`. */
  root: string;
  /** Managed `projects/` directory. */
  projectsDir: string;
  /** Managed `renders/` directory; the only place an export may write. */
  rendersDir: string;
  /** Managed `ai-assets/` directory for generated AI images. */
  aiAssetsDir: string;
  /** Shell strip updates. */
  onState: (state: VizzyState) => void;
  /** Export progress, forwarded to the shell as `vizzy:export:progress`. */
  onExportProgress?: (progress: VizzyExportProgress) => void;
  /** The full-page AI Studio closed itself; the shell returns to Vizzy. */
  onAiStudioClosed?: () => void;
}

interface PendingAck {
  resolve: (result: { ok: boolean; error?: string }) => void;
  timer: NodeJS.Timeout;
}

interface PendingAi {
  resolve: (data: unknown) => void;
  reject: (error: Error) => void;
  timer: NodeJS.Timeout;
}

function clampBounds(bounds: VizzyBounds, window: BrowserWindow | null): VizzyBounds {
  const content = window?.getContentBounds();
  const maxWidth = Math.max(0, content?.width ?? 0);
  const maxHeight = Math.max(0, content?.height ?? 0);
  const x = Math.max(0, Math.round(bounds.x));
  const y = Math.max(0, Math.round(bounds.y));
  const width = Math.max(1, Math.min(Math.round(bounds.width), maxWidth - x));
  const height = Math.max(1, Math.min(Math.round(bounds.height), maxHeight - y));
  return { x, y, width: Math.max(1, width), height: Math.max(1, height) };
}

export class VizzyHost {
  private view: WebContentsView | null = null;
  private bridge: VizzyBridge | null = null;
  private pendingAcks = new Map<string, PendingAck>();
  private pendingAi = new Map<string, PendingAi>();
  private aiTasks = new Map<string, { controller: AbortController; sessionId: string }>();
  private crashTimes: number[] = [];
  private lastPath: string | null = null;
  private lastBounds: VizzyBounds | null = null;
  private attached = false;
  /** Shell modals hide the native view, which always paints above DOM. */
  private viewVisible = true;
  private readonly session: VizzyExportSession;
  /** Hidden renderer used by the pipeline when `/vizzy` is not open. */
  private renderer: OffscreenVizzyRenderer | null = null;
  private state: VizzyState = {
    attached: false,
    visible: false,
    ready: false,
    crashed: false,
    projectName: "",
    dirty: false,
    nodeCount: 0,
    projectWidth: 0,
    projectHeight: 0,
    projectFps: 0,
    projectDuration: 0,
    projectRevision: 0,
    fftTier: "unknown",
    crossOriginIsolated: false,
    path: null,
    error: null,
  };

  constructor(private readonly deps: VizzyHostDeps) {
    this.session = new VizzyExportSession({
      rendersDir: deps.rendersDir,
      getContents: () => this.viewContents(),
      getBridge: () => this.bridge,
      isReady: () => this.state.ready,
      defaultName: () => this.state.projectName || "untitled-project",
      getProjectInfo: () => this.readProjectInfo(),
      onProgress: (progress) => this.deps.onExportProgress?.(progress),
    });
  }

  getState(): VizzyState {
    return { ...this.state };
  }

  /** True for the hosted editor's webContents or the batch render window's. */
  isViewSender(sender: WebContents): boolean {
    const contents = this.view?.webContents;
    if (contents && !contents.isDestroyed() && contents.id === sender.id) return true;
    return this.renderer?.isSender(sender) === true;
  }

  /** True only for the shell window's webContents (channel guard). */
  isShellSender(sender: WebContents): boolean {
    const contents = this.deps.getWindow()?.webContents;
    return Boolean(contents && !contents.isDestroyed() && contents.id === sender.id);
  }

  /** Route a `vizzy:bridge` message from whichever editor surface sent it. */
  async handleViewMessage(message: unknown, sender?: WebContents): Promise<void> {
    if (sender && this.renderer?.isSender(sender)) {
      await this.renderer.handleViewMessage(message);
      return;
    }
    await this.bridge?.handleViewMessage(message);
  }

  hasView(): boolean {
    return Boolean(this.view && !this.view.webContents.isDestroyed());
  }

  private viewContents(): WebContents | null {
    const contents = this.view?.webContents;
    return contents && !contents.isDestroyed() ? contents : null;
  }

  private ensureRenderer(): OffscreenVizzyRenderer {
    if (!this.renderer) {
      this.renderer = new OffscreenVizzyRenderer({
        preloadPath: this.deps.preloadPath,
        rendersDir: this.deps.rendersDir,
        onExportProgress: this.deps.onExportProgress,
      });
    }
    return this.renderer;
  }

  /**
   * Create or re-place the view. The first call creates the `WebContentsView`,
   * attaches it to the window content view and loads the editor.
   */
  attach(bounds: VizzyBounds): VizzyState {
    const window = this.deps.getWindow();
    if (!window) {
      this.update({ attached: false, error: "The Camxora window is not available." });
      return this.getState();
    }

    if (!this.view || this.view.webContents.isDestroyed()) {
      this.createView();
    }

    const clamped = clampBounds(bounds, window);
    this.lastBounds = clamped;
    this.view!.setBounds(clamped);
    if (!this.attached) {
      window.contentView.addChildView(this.view!);
      this.attached = true;
    }
    // Returning to /vizzy reuses the live editor, so make it visible again.
    this.viewVisible = true;
    this.view!.setVisible(true);
    window.focus();
    this.update({ attached: true, visible: true, error: null });
    return this.getState();
  }

  /**
   * Show or hide the native editor view.
   *
   * A `WebContentsView` always paints above the shell DOM, so a shell dialog or
   * modal would be hidden behind it. Hiding the view keeps the editor process
   * (and its project) alive while the modal is open; the next shell layout
   * change re-applies the bounds and the visibility is restored explicitly.
   */
  setVisible(visible: boolean): void {
    this.viewVisible = visible;
    this.update({ visible });
    const view = this.view;
    if (!view || view.webContents.isDestroyed()) return;
    view.setVisible(visible);
    // A hidden editor should not keep rendering or playing preview audio behind
    // another page; a visible one must keep the live preview smooth.
    try {
      view.webContents.setBackgroundThrottling(!visible);
    } catch {
      // Older Electron builds may not expose this; visibility still works.
    }
    if (!visible) {
      void view.webContents
        .executeJavaScript("window.editorAudio?.stop?.()", true)
        .catch(() => {});
    }
  }

  setObscured(obscured: boolean): void {
    const view = this.view;
    if (!view || view.webContents.isDestroyed()) return;
    // A transient shell overlay covers part of the view. Hide the native layer
    // while it is up, then restore only if the view was logically visible.
    view.setVisible(obscured ? false : this.viewVisible);
  }

  /** Open the editor's full-page AI Studio workspace (top-level shell route). */
  async openAiStudio(): Promise<boolean> {
    return this.runInEditor("window.openAiStudio?.(); true");
  }

  /** Restore the editor layout when leaving the AI Studio route. */
  async closeAiStudio(): Promise<boolean> {
    return this.runInEditor("window.closeAiStudio?.(); true");
  }

  private async runInEditor(script: string): Promise<boolean> {
    const contents = this.viewContents();
    if (!contents) return false;
    try {
      return (await contents.executeJavaScript(script, true)) === true;
    } catch {
      return false;
    }
  }

  /**
   * PNG/JPEG data URL of the live editor, for a transient shell overlay.
   *
   * The notifications dropdown hides the native view so it can paint above the
   * shell; capturing first lets the shell show a frozen frame of the editor
   * instead of its "Starting the Vizzy editor" placeholder.
   */
  async captureSnapshotDataUrl(): Promise<string | null> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed() || !this.viewVisible) return null;
    try {
      const image = await contents.capturePage();
      if (image.isEmpty()) return null;
      return `data:image/jpeg;base64,${image.toJPEG(80).toString("base64")}`;
    } catch {
      return null;
    }
  }

  setBounds(bounds: VizzyBounds): void {
    if (!this.view || !this.attached) return;
    const clamped = clampBounds(bounds, this.deps.getWindow());
    this.lastBounds = clamped;
    this.view.setBounds(clamped);
  }

  /**
   * Remove the view from the window and stop the editor. Called on route leave
   * and on window close, so no editor process survives the page.
   */
  detach(): void {
    this.clearPendingAcks("The Vizzy view was closed.");
    this.clearPendingAi("The Vizzy view was closed.");
    this.clearAiTasks();
    this.session.abort("The Vizzy editor was closed.");
    this.destroyView();
    this.update({ attached: false, visible: false, ready: false });
  }

  /**
   * Start a fresh project in the live editor. The shell asks for confirmation
   * first; `force` skips the editor's own `window.confirm`.
   */
  newProject(): boolean {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed() || !this.state.ready) return false;
    void contents
      .executeJavaScript(
        "typeof window.editorNewProject === 'function' ? (window.editorNewProject(true), true) : false",
        true,
      )
      .then((ok: unknown) => {
        if (ok !== true) logger.warn("vizzy new project is not available in this bundle");
      })
      .catch((error: unknown) => {
        logger.warn("vizzy new project failed", { error: String(error) });
      });
    this.update({ projectRevision: this.state.projectRevision + 1 });
    return true;
  }

  /** Reload the editor; used by the crash notice and the shell strip. */
  reload(): void {    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) {
      const window = this.deps.getWindow();
      if (!window) return;
      this.createView();
      const view = this.view;
      if (view) {
        view.setBounds(clampBounds(this.lastBounds ?? { x: 0, y: 0, width: 1, height: 1 }, window));
        if (!this.attached) {
          window.contentView.addChildView(view);
          this.attached = true;
        }
      }
      this.update({
        attached: true,
        crashed: false,
        error: null,
        ready: false,
        projectRevision: this.state.projectRevision + 1,
      });
      return;
    }
    this.update({
      crashed: false,
      error: null,
      ready: false,
      projectRevision: this.state.projectRevision + 1,
    });
    contents.reload();
  }

  /** Live diagnostics for the shell and the E2E harness. */
  async probe(timeoutMs = 5_000): Promise<VizzyProbe | null> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) return null;
    const script = `(() => {
      const test = window.__vizzyTest;
      let webgl2 = false;
      try {
        const canvas = document.createElement("canvas");
        webgl2 = Boolean(canvas.getContext("webgl2"));
      } catch {
        webgl2 = false;
      }
      if (!test) {
        return { ready: false, projectName: "", dirty: false, nodeCount: 0,
          crossOriginIsolated: false, fftTier: "unknown", webgl2 };
      }
      return {
        ready: test.ready === true,
        projectName: String(test.projectName ?? ""),
        dirty: test.dirty === true,
        nodeCount: Number(test.nodeCount ?? 0),
        crossOriginIsolated: test.crossOriginIsolated === true,
        fftTier: String(test.fftTier ?? "unknown"),
        webgl2,
      };
    })()`;
    const value: unknown = await Promise.race([
      contents.executeJavaScript(script, true),
      new Promise((resolve) => setTimeout(() => resolve(null), timeoutMs)),
    ]);
    if (!value || typeof value !== "object") return null;
    const probe = value as Omit<VizzyProbe, "url">;
    const info = await this.readProjectInfo();
    const state = this.update({
      ready: probe.ready === true,
      projectName: probe.projectName,
      dirty: probe.dirty,
      nodeCount: probe.nodeCount,
      projectWidth: info?.width ?? this.state.projectWidth,
      projectHeight: info?.height ?? this.state.projectHeight,
      projectFps: info?.fps ?? this.state.projectFps,
      projectDuration: info?.duration ?? this.state.projectDuration,
      crossOriginIsolated: probe.crossOriginIsolated,
      fftTier: probe.fftTier,
    });
    let url = VIZZY_INDEX_URL;
    try {
      url = contents.getURL() || VIZZY_INDEX_URL;
    } catch {
      /* the renderer died between the probe and the read */
    }
    return { url, ...probe, ready: state.ready };
  }

  /** Current project snapshot as the editor serialises it. */
  async readProjectJson(): Promise<string> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) {
      throw new Error("The Vizzy editor is not attached.");
    }
    const value: unknown = await contents.executeJavaScript(
      "window.__vizzyTest ? window.__vizzyTest.readProjectJson() : null",
      true,
    );
    if (typeof value !== "string" || value.length === 0) {
      throw new Error("The Vizzy editor is not ready to save yet.");
    }
    return value;
  }

  /** Editor capability registry + compact prompt digest. */
  async aiCapabilities(): Promise<unknown> {
    return this.requestAi("capabilities", undefined, AI_REQUEST_TIMEOUT_MS);
  }

  /** Current native snapshot and the revision a plan must target. */
  async aiSnapshot(): Promise<unknown> {
    return this.requestAi("snapshot", undefined, AI_REQUEST_TIMEOUT_MS);
  }

  /** Apply one command batch inside the editor's transaction. */
  async aiApply(batch: unknown): Promise<unknown> {
    return this.requestAi("apply", { batch }, AI_REQUEST_TIMEOUT_MS);
  }

  /** Validate the live composition without mutating it. */
  async aiValidate(): Promise<unknown> {
    return this.requestAi("validate", undefined, AI_REQUEST_TIMEOUT_MS);
  }

  /** Live audio state used to gate analysers and audio automations. */
  async aiAudioStatus(): Promise<unknown> {
    return this.requestAi("audio.status", undefined, AI_REQUEST_TIMEOUT_MS);
  }

  /** Optional frame-pacing probe for AI performance budgets. */
  async aiRenderProbe(): Promise<unknown> {
    return this.requestAi("render.probe", undefined, AI_REQUEST_TIMEOUT_MS);
  }

  /**
   * Start a backend AI task with the live composition context. The editor only
   * sends the prompt/options; this process owns auth, context and the SSE
   * connection, then forwards sanitized events to the view.
   */
  async startAiStudio(input: unknown): Promise<AiStudioStartResult> {
    const record =
      input && typeof input === "object"
        ? (input as Record<string, unknown>)
        : {};
    const mode: AiStudioTaskRequest["mode"] =
      record.mode === "generate" || record.mode === "recreate"
        ? record.mode
        : "modify";
    const prompt =
      typeof record.prompt === "string" ? record.prompt.trim() : "";
    if (!prompt) throw new Error("An AI Studio prompt is required.");
    const options =
      record.options && typeof record.options === "object"
        ? (record.options as Record<string, unknown>)
        : undefined;
    const referenceImage =
      typeof record.referenceImage === "string" &&
      record.referenceImage.startsWith("data:image/")
        ? record.referenceImage
        : undefined;
    const providedComposition =
      record.composition &&
      typeof record.composition === "object" &&
      !Array.isArray(record.composition)
        ? (record.composition as Record<string, unknown>)
        : undefined;
    const providedRevision =
      typeof record.revision === "string" ? record.revision : undefined;

    const context = (await this.aiSnapshot()) as {
      snapshot?: unknown;
      revision?: string;
    } | null;
    const capabilities = (await this.aiCapabilities()) as {
      registry?: { registryVersion?: unknown };
      digest?: unknown;
    } | null;
    const registryVersion =
      typeof capabilities?.registry?.registryVersion === "string"
        ? capabilities.registry.registryVersion
        : undefined;
    let audio: unknown = null;
    try {
      audio = await this.aiAudioStatus();
    } catch {
      audio = null;
    }
    let performance: unknown = null;
    try {
      performance = await this.aiRenderProbe();
    } catch {
      performance = null;
    }

    const result = await startAiStudioTask({
      mode,
      prompt,
      options,
      referenceImage,
      composition: providedComposition ?? context?.snapshot,
      revision: providedRevision ?? context?.revision,
      registryVersion,
      capabilities: capabilities?.digest,
      audio,
      performance,
    });
    const controller = new AbortController();
    this.aiTasks.set(result.taskId, { controller, sessionId: result.sessionId });
    void this.runAiStudioStream(result, controller);
    return result;
  }

  /** Cancel a backend task and abort its local SSE reader. */
  async cancelAiStudio(taskId: string): Promise<{ cancelled: boolean }> {
    const task = this.aiTasks.get(taskId);
    task?.controller.abort();
    let cancelled = Boolean(task);
    try {
      await cancelAiStudioTask(taskId);
      cancelled = true;
    } catch (error) {
      if (!task) throw error;
      logger.warn("ai studio cancel failed; local stream aborted", {
        taskId,
        error: String(error),
      });
    }
    this.aiTasks.delete(taskId);
    if (task) {
      this.emitAiStudioEvent(
        { taskId, sessionId: task.sessionId },
        { event: "task.cancelled", data: {} },
      );
    }
    return { cancelled };
  }

  /** Review the rendered frame through the backend vision model. */
  async critiqueAiStudio(input: unknown): Promise<AiStudioCritiqueResult> {
    const record =
      input && typeof input === "object"
        ? (input as Record<string, unknown>)
        : {};
    const taskId =
      typeof record.taskId === "string" ? record.taskId.trim() : "";
    const prompt =
      typeof record.prompt === "string" ? record.prompt.trim() : "";
    const image = typeof record.image === "string" ? record.image : "";
    if (!taskId) throw new Error("An AI Studio task is required.");
    if (!prompt) throw new Error("An AI Studio prompt is required.");
    if (!image.startsWith("data:image/")) {
      throw new Error("The quality review needs a rendered frame.");
    }
    const nodes: AiStudioCritiqueNode[] = Array.isArray(record.nodes)
      ? record.nodes
          .filter(
            (entry): entry is Record<string, unknown> =>
              Boolean(entry) && typeof entry === "object",
          )
          .map((entry) => ({
            id: typeof entry.id === "string" ? entry.id : "",
            name: typeof entry.name === "string" ? entry.name : "",
            kind: typeof entry.kind === "string" ? entry.kind : undefined,
            paths: Array.isArray(entry.paths)
              ? entry.paths
                  .filter((path): path is string => typeof path === "string")
                  .slice(0, 80)
              : [],
          }))
          .filter((entry) => entry.id && entry.name)
          .slice(0, 200)
      : [];
    const effects: AiStudioCritiqueEffect[] = Array.isArray(record.effects)
      ? record.effects
          .filter(
            (entry): entry is Record<string, unknown> =>
              Boolean(entry) && typeof entry === "object",
          )
          .map((entry) => ({
            id: typeof entry.id === "string" ? entry.id : "",
            name: typeof entry.name === "string" ? entry.name : "",
            type: typeof entry.type === "string" ? entry.type : undefined,
          }))
          .filter((entry) => entry.id && entry.name)
          .slice(0, 100)
      : [];
    return critiqueAiStudioFrame({
      taskId,
      prompt,
      summary:
        typeof record.summary === "string" ? record.summary : undefined,
      image,
      nodes,
      effects,
    });
  }

  private async runAiStudioStream(
    result: AiStudioStartResult,
    controller: AbortController,
  ): Promise<void> {
    try {
      await subscribeAiStudioEvents(
        result.taskId,
        (event) => this.handleAiStudioEvent(result, event),
        controller.signal,
      );
    } catch (error) {
      if (!controller.signal.aborted) {
        this.emitAiStudioEvent(result, {
          event: "stream.failed",
          data: {
            message:
              error instanceof Error ? error.message : "The AI event stream failed.",
          },
        });
      }
    } finally {
      this.aiTasks.delete(result.taskId);
    }
  }

  /**
   * Generated assets are materialised in the user's `ai-assets/` directory
   * before the next stage arrives, so the editor imports a stable local URL.
   * Awaiting here also keeps the SSE stream ordered behind the download.
   */
  private async handleAiStudioEvent(
    result: Pick<AiStudioStartResult, "taskId" | "sessionId">,
    event: AiStudioEvent,
  ): Promise<void> {
    if (event.event !== "asset.ready") {
      this.emitAiStudioEvent(result, event);
      return;
    }
    const data =
      event.data && typeof event.data === "object" && !Array.isArray(event.data)
        ? (event.data as Record<string, unknown>)
        : {};
    const assetId = typeof data.assetId === "string" ? data.assetId : "";
    const planAssetId =
      typeof data.planAssetId === "string" ? data.planAssetId : assetId;
    if (!assetId) {
      this.emitAiStudioEvent(result, {
        event: "asset.failed",
        data: { planAssetId, assetId, message: "The asset id was missing." },
      });
      return;
    }
    try {
      const downloaded = await fetchAiStudioAsset(assetId);
      const extension =
        typeof data.extension === "string" && data.extension
          ? data.extension
          : extensionForMime(downloaded.contentType);
      const written = writeAiAssetToRoot(
        this.deps.aiAssetsDir,
        result.sessionId,
        assetId,
        extension,
        downloaded.bytes,
      );
      this.emitAiStudioEvent(result, {
        event: "asset.local",
        data: {
          ...data,
          planAssetId,
          url: written.url,
          bytes: written.bytes,
        },
      });
    } catch (error) {
      logger.warn("ai studio asset download failed", {
        assetId,
        error: String(error),
      });
      this.emitAiStudioEvent(result, {
        event: "asset.failed",
        data: {
          planAssetId,
          assetId,
          message:
            error instanceof Error
              ? error.message
              : "The generated asset could not be saved.",
        },
      });
    }
  }

  private emitAiStudioEvent(
    result: Pick<AiStudioStartResult, "taskId" | "sessionId">,
    event: AiStudioEvent,
  ): void {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) return;
    contents.send("vizzy:ai-event", {
      taskId: result.taskId,
      sessionId: result.sessionId,
      event,
    });
  }

  /** Write a snapshot to `projects/` atomically. Shared by shell and view saves. */
  saveProject(name: string, json: string): VizzySaveResult {
    const parsed = parseProjectText(json);
    if (!parsed.ok) throw new Error(parsed.message);
    const projectName =
      typeof parsed.snapshot.project === "object" && parsed.snapshot.project !== null
        ? String((parsed.snapshot.project as Record<string, unknown>).name ?? name)
        : name;
    const directory = ensureProjectsDir(this.deps.projectsDir);
    const filePath = projectFilePath(directory, projectName);
    const contents = serialiseProjectFile(parsed.snapshot);
    atomicWriteText(filePath, contents);

    const bytes = Buffer.byteLength(contents, "utf8");
    this.lastPath = filePath;
    this.update({ projectName, path: filePath, dirty: false, error: null });
    logger.info("vizzy project saved", { file: path.basename(filePath), bytes });
    this.notifySaved(filePath);
    return { path: filePath, name: projectName, bytes };
  }

  /** Shell strip Save: read the live snapshot, then write it. */
  async saveCurrent(): Promise<VizzySaveResult> {
    const json = await this.readProjectJson();
    return this.saveProject(this.state.projectName || "untitled-project", json);
  }

  /** The live project as the editor serialises it, plus its parsed snapshot. */
  async readSnapshot(): Promise<{ json: string; snapshot: Record<string, unknown> }> {
    const json = await this.readProjectJson();
    const parsed = parseProjectText(json);
    if (!parsed.ok) throw new Error(parsed.message);
    return { json, snapshot: parsed.snapshot };
  }

  /**
   * Everything "Save as video template" needs from the live preview: the exact
   * snapshot JSON and a PNG capture of the editor.
   *
   * The shell hides the view while its modal is open, so re-show it briefly for
   * the capture. `capturePage()` on a hidden view would be blank on Windows.
   */
  async captureTemplateSource(): Promise<{
    json: string;
    snapshot: Record<string, unknown>;
    thumbnail: Uint8Array;
  }> {
    if (!this.hasView()) throw new Error("Open the Vizzy editor first.");
    if (!this.state.ready) throw new Error("The Vizzy editor is still starting.");
    const wasVisible = this.viewVisible;
    if (!wasVisible) {
      this.setVisible(true);
      await this.waitForPaint();
    }
    try {
      const { json, snapshot } = await this.readSnapshot();
      const contents = this.view?.webContents;
      if (!contents || contents.isDestroyed()) {
        throw new Error("The Vizzy editor is not attached.");
      }
      const image = await contents.capturePage();
      if (image.isEmpty()) {
        throw new Error("The editor preview could not be captured for the thumbnail.");
      }
      return { json, snapshot, thumbnail: new Uint8Array(image.toPNG()) };
    } finally {
      if (!wasVisible) this.setVisible(false);
    }
  }

  /**
   * Load a saved project (a video template, or any studio snapshot) into the
   * editor without going through a file on disk. This is the same command the
   * native Open path sends; the editor applies it with `applyProjectSnapshot`.
   */
  async openProjectJson(input: {
    json: string;
    name: string;
    path?: string | null;
  }): Promise<VizzyOpenResult> {
    if (!this.hasView() || !this.bridge) throw new Error("Open the Vizzy editor first.");
    const read = parseProjectText(input.json);
    if (!read.ok) throw new Error(read.message);
    const header = read.snapshot.project as Record<string, unknown>;
    const name =
      input.name.trim() || (typeof header.name === "string" ? header.name : "Video template");
    const resolved = input.path ? path.resolve(input.path) : null;
    const ack = await this.sendOpenProject({ json: read.text, name, path: resolved ?? "" });
    if (!ack.ok) throw new Error(ack.error ?? "The editor could not open that template.");
    this.lastPath = resolved;
    const nodeCount = Array.isArray(read.snapshot.nodes) ? read.snapshot.nodes.length : 0;
    const number = (value: unknown): number =>
      typeof value === "number" && Number.isFinite(value) ? value : 0;
    this.update({
      projectName: name,
      dirty: false,
      nodeCount,
      projectWidth: number(header.width),
      projectHeight: number(header.height),
      projectFps: number(header.fps),
      projectDuration: number(header.duration),
      projectRevision: this.state.projectRevision + 1,
      path: resolved,
      error: null,
    });
    return { path: resolved ?? "", name, nodeCount };
  }

  /**
   * Load a run track into the editor. The file is streamed over
   * `camxora-media://` and decoded by the editor's own audio loader; the bytes
   * never enter the project file or a bridge payload.
   */
  async loadAudioTrack(filePath: string): Promise<{ name: string }> {
    if (!this.hasView() || !this.bridge) throw new Error("Open the Vizzy editor first.");
    if (!this.state.ready) throw new Error("The Vizzy editor is still starting.");
    const resolved = path.resolve(filePath);
    let stat: fs.Stats;
    try {
      stat = fs.statSync(resolved);
    } catch {
      throw new Error(`The audio file does not exist: ${resolved}`);
    }
    if (!stat.isFile()) throw new Error("The audio path is not a file.");
    if (stat.size <= 0) throw new Error("The audio file is empty.");
    allowPickedFile(resolved);
    const url = createMediaUrl(resolved);
    const name = path.basename(resolved);
    const requestId = crypto.randomUUID();
    const ack = this.waitForAck(requestId, AUDIO_LOAD_TIMEOUT_MS);
    this.bridge.send({ v: 1, type: "vizzy:load-audio", requestId, name, url });
    const result = await ack;
    if (!result.ok) {
      throw new Error(result.error ?? "The editor could not load the run audio.");
    }
    return { name };
  }

  /** Open the editor's own Creations browser (all 91 staged templates). */
  async openCreationsBrowser(): Promise<boolean> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) throw new Error("Open the Vizzy editor first.");
    const opened: unknown = await contents.executeJavaScript(
      "typeof window.editorOpenCreations === 'function' ? (window.editorOpenCreations(), true) : false",
      true,
    );
    if (opened !== true) throw new Error("The editor does not expose its Creations browser.");
    return true;
  }

  /** Native Open dialog, defaulting to the managed projects directory. */
  async openFromDialog(): Promise<VizzyOpenResult | null> {
    if (!this.hasView()) throw new Error("Open the Vizzy editor first.");
    const directory = ensureProjectsDir(this.deps.projectsDir);
    const window = this.deps.getWindow();
    const options = {
      title: "Open Vizzy project",
      defaultPath: directory,
      properties: ["openFile"] as Array<"openFile">,
      filters: [
        { name: "Vizzy project", extensions: ["json"] },
        { name: "All files", extensions: ["*"] },
      ],
    };
    const result = window
      ? await dialog.showOpenDialog(window, options)
      : await dialog.showOpenDialog(options);
    if (result.canceled || result.filePaths.length === 0) return null;
    return this.openPath(result.filePaths[0]);
  }

  /**
   * Open a specific file. Paths outside the managed projects directory are only
   * accepted in E2E builds so the harness can open a fixture.
   */
  async openPath(filePath: string): Promise<VizzyOpenResult> {
    if (!this.hasView() || !this.bridge) throw new Error("Open the Vizzy editor first.");
    const resolved = path.resolve(filePath);
    const insideProjects = isInsidePath(this.deps.projectsDir, resolved);
    if (!insideProjects && process.env.CAMXORA_E2E !== "1") {
      throw new Error("Only projects inside the Camxora projects folder can be opened.");
    }

    const read = readProjectFile(resolved);
    if (!read.ok) throw new Error(read.message);
    const project = read.snapshot.project as Record<string, unknown>;
    const name = typeof project.name === "string" ? project.name : path.basename(resolved);

    const result = await this.sendOpenProject({ json: read.text, name, path: resolved });
    if (!result.ok) throw new Error(result.error ?? "The editor could not open that project.");

    this.lastPath = resolved;
    const nodeCount = Array.isArray(read.snapshot.nodes) ? read.snapshot.nodes.length : 0;
    const number = (value: unknown): number =>
      typeof value === "number" && Number.isFinite(value) ? value : 0;
    this.update({
      projectName: name,
      dirty: false,
      nodeCount,
      projectWidth: number(project.width),
      projectHeight: number(project.height),
      projectFps: number(project.fps),
      projectDuration: number(project.duration),
      projectRevision: this.state.projectRevision + 1,
      path: resolved,
      error: null,
    });
    return { path: resolved, name, nodeCount };
  }

  /* ---------------------------------------------------------------- */
  /* Native export + managed renders                                   */
  /* ---------------------------------------------------------------- */

  /** Managed `renders/` files, newest first. */
  listRenders(): VizzyRenderSummary[] {
    return listRenderFiles(ensureRendersDir(this.deps.rendersDir));
  }

  /**
   * Render the live editor project to `renders/<slug>-<timestamp>.<ext>`.
   *
   * The editor's own exporter does the rendering; the host owns the file and
   * the settings. Resolves when the job settles (done / cancelled / failed).
   * `outputName` names the file from a template id instead of the project name.
   */
  exportVideo(
    input: VizzyExportSettingsInput | null,
    options: { outputName?: string; onStarted?: (jobId: string) => void } = {},
  ): Promise<VizzyExportOutcome> {
    return this.session.start(input, options);
  }

  /**
   * Render a saved template without the visible editor.
   *
   * Uses a hidden window with its own session partition and the same editor
   * bundle; the caller supplies the exact project JSON and the run audio. This
   * is the pipeline's render port, so a queued job never depends on `/vizzy`
   * being open.
   */
  async renderTemplateOffscreen(input: {
    projectJson: string;
    name: string;
    audioPath: string;
    settings: VizzyExportSettingsInput;
    outputName: string;
    outputDir?: string;
    fileStem?: string;
    onProgress?: (progress: VizzyExportProgress) => void;
    onStarted?: (jobId: string) => void;
    shouldAbort?: () => boolean;
  }): Promise<VizzyExportOutcome> {
    const renderer = this.ensureRenderer();
    return renderer.render(input);
  }

  /** True while a batch render window exists (diagnostics/E2E). */
  hasRenderWindow(): boolean {
    return this.renderer?.hasWindow() === true;
  }

  /** Close the batch render window. Deletes no user files. */
  disposeRenderer(): void {
    this.renderer?.dispose();
    this.renderer = null;
  }

  /** Shell cancel: abort the editor's exporter, then delete the partial file. */
  cancelExport(jobId: string): boolean {
    if (this.session.cancel(jobId)) return true;
    return this.renderer?.cancel(jobId) === true;
  }

  /** Editor-origin: one encoder chunk written at its absolute file offset. */
  async writeExportChunk(input: {
    jobId: string;
    position: number;
    data: Uint8Array;
  }): Promise<{ bytes: number }> {
    if (this.renderer && this.renderer.currentJobId === input.jobId) {
      return this.renderer.writeChunk(input);
    }
    return this.session.writeChunk(input);
  }

  /** View progress → shell event. Unknown or cancelled jobs are ignored. */
  handleExportProgress(payload: { jobId: string; done: number; total: number; stage: string }): void {
    this.session.handleProgress(payload);
    this.renderer?.handleProgress(payload);
  }

  /** View completion signal; the host owns the final word on the file. */
  async handleExportFinished(payload: {
    jobId: string;
    ok: boolean;
    cancelled: boolean;
    frames: number;
    error?: string;
  }): Promise<void> {
    await this.session.handleFinished(payload);
    await this.renderer?.handleFinished(payload);
  }

  /** Delete one managed render; anything outside `renders/` is refused. */
  deleteRender(name: string): boolean {
    const removed = deleteRenderFile(ensureRendersDir(this.deps.rendersDir), name);
    if (removed) logger.info("vizzy render deleted", { file: name });
    return removed;
  }

  /** Show a managed render in the OS file manager. */
  revealRender(name: string): boolean {
    const resolved = managedRenderPath(this.deps.rendersDir, name);
    if (!resolved || !fs.existsSync(resolved)) return false;
    shell.showItemInFolder(resolved);
    return true;
  }

  /** Opaque `camxora-media://` URL for inline playback of a managed render. */
  renderUrl(name: string): string | null {
    const resolved = managedRenderPath(this.deps.rendersDir, name);
    if (!resolved || !fs.existsSync(resolved)) return null;
    return createMediaUrl(resolved);
  }

  dispose(): void {
    this.clearPendingAcks("The Vizzy view was closed.");
    this.clearPendingAi("The Vizzy view was closed.");
    this.clearAiTasks();
    this.session.abort("The application is closing.");
    this.disposeRenderer();
    this.destroyView();
  }

  /* ---------------------------------------------------------------- */

  /** Send the editor an open command and wait for its acknowledgement. */
  private async sendOpenProject(input: {
    json: string;
    name: string;
    path: string;
  }): Promise<{ ok: boolean; error?: string }> {
    const bridge = this.bridge;
    if (!bridge) throw new Error("Open the Vizzy editor first.");
    const requestId = crypto.randomUUID();
    const ack = this.waitForAck(requestId);
    bridge.send({
      v: 1,
      type: "vizzy:open-project-json",
      requestId,
      path: input.path,
      name: input.name,
      json: input.json,
    });
    return ack;
  }

  /** Give a re-shown native view a couple of frames to paint. */
  private async waitForPaint(): Promise<void> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) return;
    const script =
      "new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))";
    await Promise.race([
      contents.executeJavaScript(script, true),
      new Promise((resolve) => setTimeout(resolve, THUMBNAIL_PAINT_TIMEOUT_MS)),
    ]);
  }

  /** Project defaults for the export popover, read from the live editor. */
  async readProjectInfo(): Promise<VizzyProjectInfo | null> {
    const contents = this.view?.webContents;
    if (!contents || contents.isDestroyed()) return null;
    const script = `(() => {
      const test = window.__vizzyTest;
      if (!test || typeof test.readProjectInfo !== "function") return null;
      try { return test.readProjectInfo(); } catch { return null; }
    })()`;
    const value: unknown = await Promise.race([
      contents.executeJavaScript(script, true),
      new Promise((resolve) => setTimeout(() => resolve(null), 3_000)),
    ]);
    if (!value || typeof value !== "object") return null;
    const record = value as Record<string, unknown>;
    const number = (input: unknown): number =>
      typeof input === "number" && Number.isFinite(input) ? input : 0;
    return {
      name: typeof record.name === "string" ? record.name : "",
      width: number(record.width),
      height: number(record.height),
      fps: number(record.fps),
      duration: number(record.duration),
    };
  }

  private clearPendingAcks(reason: string): void {
    for (const [, pending] of this.pendingAcks) {
      clearTimeout(pending.timer);
      pending.resolve({ ok: false, error: reason });
    }
    this.pendingAcks.clear();
  }

  private createView(): void {
    const view = new WebContentsView({
      webPreferences: {
        preload: this.deps.preloadPath,
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        webSecurity: true,
        spellcheck: false,
        backgroundThrottling: false,
      },
    });
    view.setBackgroundColor("#070a13");
    view.setVisible(this.viewVisible);
    this.view = view;
    this.attached = false;

    const contents = view.webContents;

    contents.setWindowOpenHandler(({ url }) => {
      if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
      return { action: "deny" };
    });

    contents.on("will-navigate", (event, url) => {
      // The editor never navigates away from its own host origin.
      if (url !== VIZZY_INDEX_URL && !url.startsWith(`${VIZZY_ORIGIN}/`)) {
        event.preventDefault();
        if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
      }
    });

    contents.on("render-process-gone", (_event, details) => {
      logger.error("vizzy render process gone", { reason: details.reason });
      this.clearViewState();
      this.session.abort("The Vizzy editor stopped responding.");
      this.update({
        crashed: true,
        ready: false,
        error: `The Vizzy editor stopped responding (${details.reason}).`,
      });
      this.scheduleCrashReload(details.reason === "clean-exit");
    });

    contents.on("did-fail-load", (_event, code, description, url) => {
      if (code === -3) return; // aborted navigation, e.g. a reload
      logger.error("vizzy load failed", { code, description, url });
      this.update({ ready: false, error: `The Vizzy editor failed to load (${description}).` });
    });

    contents.on("dom-ready", () => {
      // Embed the editor early: the shell strip replaces its topbar/status chrome.
      void contents.insertCSS(EMBEDDED_EDITOR_CSS).catch((error: unknown) => {
        logger.warn("vizzy embedded css failed", { error: String(error) });
      });
    });

    contents.on("did-finish-load", () => {
      // The editor can finish loading before or after the view is attached;
      // nudging here covers the attach-first ordering as well.
      this.nudgeView();
    });

    contents.on("console-message", (_event, level, message, line, sourceId) => {
      if (level >= 2) logger.warn("vizzy console", { message, line, sourceId });
    });

    this.bridge = createVizzyBridge({
      contents,
      handlers: {
        saveProject: async (input) => {
          const result = this.saveProject(input.name, await this.decodeBytes(input.bytes));
          return { path: result.path };
        },
        openProject: async () => {
          const opened = await this.openFromDialog();
          return opened ? { name: opened.name, bytes: new ArrayBuffer(0) } : null;
        },
        pickMedia: async () => null,
        startExport: async () => {
          // Exports are owned by the shell so progress, cancellation and the
          // output file have a single owner. The in-editor dialog keeps working
          // as a fallback and writes through the browser, not this bridge.
          throw new Error("Start exports from the Camxora Export action.");
        },
        cancelExport: async () => false,
        appInfo: async () => ({ version: "2.0.0", env: process.env.NODE_ENV ?? "production" }),
        log: (level, message, detail) => {
          const write = level === "warn" ? logger.warn : level === "error" ? logger.error : logger.info;
          write("vizzy view", { message, detail });
        },
      },
      onDirty: (dirty) => this.update({ dirty }),
      onState: (state) => this.update(state),
      onAck: (payload) => this.resolveAck(payload),
      onAiReply: (payload) => this.resolveAiReply(payload),
      onExportProgress: (payload) => this.handleExportProgress(payload),
      onExportFinished: (payload) => void this.handleExportFinished(payload),
      onAiStudioClosed: () => this.deps.onAiStudioClosed?.(),
    });

    void contents.loadURL(VIZZY_INDEX_URL).catch((error: unknown) => {
      const message = String(error);
      // A reload or in-flight navigation aborts the previous load; that is not
      // a failure and must not paint the red "could not be loaded" banner.
      if (contents.isDestroyed() || message.includes("ERR_ABORTED")) return;
      logger.error("vizzy load error", { error: message });
      this.update({ ready: false, error: "The Vizzy editor could not be loaded." });
    });
  }

  /** Bridge `vizzy:save` carries an ArrayBuffer; accept only text JSON. */
  private async decodeBytes(bytes: ArrayBuffer): Promise<string> {
    return Buffer.from(bytes).toString("utf8");
  }

  private destroyView(): void {
    const view = this.view;
    this.view = null;
    this.viewVisible = true;
    this.bridge?.dispose();
    this.bridge = null;
    this.clearViewState();
    if (!view) return;
    const window = this.deps.getWindow();
    if (this.attached) {
      try {
        window?.contentView.removeChildView(view);
      } catch {
        /* the window may already be gone */
      }
    }
    this.attached = false;
    if (!view.webContents.isDestroyed()) view.webContents.close();
  }

  private clearViewState(): void {
    this.state = {
      ...this.state,
      ready: false,
      crossOriginIsolated: false,
    };
  }

  private scheduleCrashReload(cleanExit: boolean): void {
    if (cleanExit) return;
    const now = Date.now();
    this.crashTimes = this.crashTimes.filter((time) => now - time < CRASH_RELOAD_WINDOW_MS);
    if (this.crashTimes.length >= CRASH_RELOAD_BUDGET) {
      logger.error("vizzy crash loop detected; not reloading");
      return;
    }
    this.crashTimes.push(now);
    setTimeout(() => {
      if (this.state.crashed) this.reload();
    }, 1_000);
  }

  private waitForAck(
    requestId: string,
    timeoutMs = ACK_TIMEOUT_MS,
  ): Promise<{ ok: boolean; error?: string }> {
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pendingAcks.delete(requestId);
        resolve({ ok: false, error: "The editor did not confirm the project." });
      }, timeoutMs);
      this.pendingAcks.set(requestId, { resolve, timer });
    });
  }

  private resolveAck(payload: { requestId: string; ok: boolean; error?: string }): void {
    const pending = this.pendingAcks.get(payload.requestId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingAcks.delete(payload.requestId);
    pending.resolve({ ok: payload.ok, error: payload.error });
  }

  private requestAi(
    command: VizzyAiCommandKind,
    payload?: unknown,
    timeoutMs = AI_REQUEST_TIMEOUT_MS,
  ): Promise<unknown> {
    const bridge = this.bridge;
    const contents = this.view?.webContents;
    if (!bridge || !contents || contents.isDestroyed()) {
      return Promise.reject(new Error("The Vizzy editor is not attached."));
    }
    const requestId = crypto.randomUUID();
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingAi.delete(requestId);
        reject(new Error("The editor did not answer the AI request."));
      }, timeoutMs);
      this.pendingAi.set(requestId, { resolve, reject, timer });
      try {
        bridge.send({
          v: 1,
          type: "vizzy:ai-command",
          requestId,
          command,
          payload,
        });
      } catch (error) {
        clearTimeout(timer);
        this.pendingAi.delete(requestId);
        reject(error instanceof Error ? error : new Error(String(error)));
      }
    });
  }

  private resolveAiReply(payload: VizzyAiReply): void {
    const pending = this.pendingAi.get(payload.requestId);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.pendingAi.delete(payload.requestId);
    if (payload.ok) {
      pending.resolve(payload.data);
      return;
    }
    pending.reject(
      new Error(payload.error?.message ?? "The editor rejected the AI request."),
    );
  }

  private clearPendingAi(reason: string): void {
    for (const [, pending] of this.pendingAi) {
      clearTimeout(pending.timer);
      pending.reject(new Error(reason));
    }
    this.pendingAi.clear();
  }

  private clearAiTasks(): void {
    for (const [, task] of this.aiTasks) task.controller.abort();
    this.aiTasks.clear();
  }

  private notifySaved(filePath: string): void {
    this.bridge?.send({ v: 1, type: "vizzy:project-saved", path: filePath });
  }

  private update(patch: Partial<VizzyState>): VizzyState {
    const wasReady = this.state.ready;
    this.state = {
      ...this.state,
      ...patch,
      // A transient navigation error must not survive the editor becoming ready.
      ...(patch.ready === true && patch.error === undefined ? { error: null } : {}),
      path: patch.path !== undefined ? patch.path : (this.lastPath ?? this.state.path),
    };
    if (patch.ready === true && !wasReady) this.nudgeView();
    this.deps.onState(this.getState());
    return this.state;
  }

  /**
   * Force a first frame.
   *
   * A `WebContentsView` attached before its document paints can stay blank until
   * the window receives a compositor change; users then have to click before the
   * editor appears. Re-applying the bounds and toggling visibility once the
   * editor reports ready gives the compositor that change without moving layout.
   */
  private nudgeView(): void {
    const view = this.view;
    const bounds = this.lastBounds;
    if (!view || view.webContents.isDestroyed() || !this.attached || !bounds) return;
    view.setBounds({
      ...bounds,
      width: Math.max(2, bounds.width),
      height: Math.max(2, bounds.height),
    });
    view.setVisible(false);
    view.setVisible(this.viewVisible);
  }
}
