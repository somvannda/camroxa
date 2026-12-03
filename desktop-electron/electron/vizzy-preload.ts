/**
 * Dedicated preload for the hosted Vizzy editor.
 *
 * The view runs with `contextIsolation: true`, `sandbox: true` and
 * `nodeIntegration: false`. This file injects exactly one object —
 * `window.camxoraVizzy` — and nothing else: no `ipcRenderer`, no `fs`, no shell
 * bridge. Every channel it touches is validated on the main side against the
 * view's own webContents id.
 *
 * Contract: `vizzy/patches/bridge.ts` (vendored into `vizzy/src/host/bridge.ts`).
 */
import { contextBridge, ipcRenderer } from "electron";

const BRIDGE_CHANNEL = "vizzy:bridge";

interface VizzyHostState {
  ready: boolean;
  projectName: string;
  dirty: boolean;
  nodeCount: number;
  projectWidth: number;
  projectHeight: number;
  projectFps: number;
  projectDuration: number;
  crossOriginIsolated: boolean;
  fftTier: string;
}

interface VizzySavedProject {
  path: string;
  name: string;
}

interface VizzyOpenedProject {
  path: string;
  name: string;
  json: string;
}

interface VizzyExportSettings {
  width: number;
  height: number;
  fps: number;
  format: "mp4" | "webm";
  codec: "h264" | "vp8" | "vp9";
  engine: "wasm" | "webcodecs";
  bitrate: number;
  crf: number;
  preset: string;
  profile: string;
  audioBitrate: number;
  start: number;
  end: number;
}

type VizzyAiCommandKind =
  | "capabilities"
  | "snapshot"
  | "apply"
  | "validate"
  | "audio.status"
  | "render.probe";

interface VizzyAiCommand {
  v: 1;
  type: "ai-command";
  requestId: string;
  command: VizzyAiCommandKind;
  payload?: unknown;
}

interface VizzyAiReply {
  requestId: string;
  ok: boolean;
  data?: unknown;
  error?: { code: string; message: string; details?: unknown };
}

interface VizzyAiStartResult {
  sessionId: string;
  taskId: string;
}

interface VizzyAiEventPayload {
  taskId: string;
  sessionId: string;
  event: { event: string; data: unknown; id?: string };
}

type VizzyHostCommand =
  | {
      v: 1;
      type: "open-project";
      requestId: string;
      path: string;
      name: string;
      json: string;
    }
  | { v: 1; type: "project-saved"; path: string; name: string }
  | { v: 1; type: "load-audio"; requestId: string; name: string; url: string }
  | { v: 1; type: "export-run"; jobId: string; settings: VizzyExportSettings }
  | { v: 1; type: "export-cancel"; jobId: string }
  | VizzyAiCommand;

interface HostMessage {
  v?: number;
  type?: string;
  requestId?: string;
  path?: string;
  name?: string;
  url?: string;
  json?: string;
  jobId?: string;
  settings?: Partial<VizzyExportSettings>;
  command?: string;
  payload?: unknown;
  data?: unknown;
  ok?: boolean;
  error?: unknown;
}

function number(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function toCommand(message: HostMessage): VizzyHostCommand | null {
  if (message.v !== 1) return null;
  if (message.type === "vizzy:open-project-json") {
    if (
      typeof message.requestId !== "string" ||
      typeof message.path !== "string" ||
      typeof message.name !== "string" ||
      typeof message.json !== "string"
    ) {
      return null;
    }
    return {
      v: 1,
      type: "open-project",
      requestId: message.requestId,
      path: message.path,
      name: message.name,
      json: message.json,
    };
  }
  if (message.type === "vizzy:project-saved" && typeof message.path === "string") {
    return { v: 1, type: "project-saved", path: message.path, name: "" };
  }
  if (message.type === "vizzy:load-audio") {
    if (
      typeof message.requestId !== "string" ||
      typeof message.name !== "string" ||
      typeof message.url !== "string"
    ) {
      return null;
    }
    return {
      v: 1,
      type: "load-audio",
      requestId: message.requestId,
      name: message.name,
      url: message.url,
    };
  }
  if (message.type === "vizzy:export-run" && typeof message.jobId === "string") {
    const settings = message.settings ?? {};
    return {
      v: 1,
      type: "export-run",
      jobId: message.jobId,
      settings: {
        width: number(settings.width, 1920),
        height: number(settings.height, 1080),
        fps: number(settings.fps, 30),
        format: settings.format === "webm" ? "webm" : "mp4",
        codec:
          settings.codec === "vp8" || settings.codec === "vp9" ? settings.codec : "h264",
        engine: settings.engine === "webcodecs" ? "webcodecs" : "wasm",
        bitrate: number(settings.bitrate, 0),
        crf: number(settings.crf, 20),
        preset: typeof settings.preset === "string" ? settings.preset : "veryfast",
        profile: typeof settings.profile === "string" ? settings.profile : "high",
        audioBitrate: number(settings.audioBitrate, 192),
        start: number(settings.start, 0),
        end: number(settings.end, 0),
      },
    };
  }
  if (message.type === "vizzy:export-cancel" && typeof message.jobId === "string") {
    return { v: 1, type: "export-cancel", jobId: message.jobId };
  }
  if (
    message.type === "vizzy:ai-command" &&
    typeof message.requestId === "string" &&
    (message.command === "capabilities" ||
      message.command === "snapshot" ||
      message.command === "apply" ||
      message.command === "validate" ||
      message.command === "audio.status" ||
      message.command === "render.probe")
  ) {
    return {
      v: 1,
      type: "ai-command",
      requestId: message.requestId,
      command: message.command,
      payload: message.payload,
    };
  }
  return null;
}

const bridge = {
  version: 1 as const,
  platform: "camxora-desktop" as const,

  saveProject(name: string, json: string): Promise<VizzySavedProject | null> {
    return ipcRenderer.invoke("vizzy:project:save", { name, json }) as Promise<VizzySavedProject | null>;
  },

  openProject(): Promise<VizzyOpenedProject | null> {
    return ipcRenderer.invoke("vizzy:project:open") as Promise<VizzyOpenedProject | null>;
  },

  notifyDirty(dirty: boolean): void {
    ipcRenderer.send(BRIDGE_CHANNEL, { v: 1, type: "vizzy:dirty", dirty: dirty === true });
  },

  reportState(state: VizzyHostState): void {
    ipcRenderer.send(BRIDGE_CHANNEL, { v: 1, type: "vizzy:state", state });
  },

  acknowledge(payload: { requestId: string; ok: boolean; error?: string }): void {
    ipcRenderer.send(BRIDGE_CHANNEL, {
      v: 1,
      type: "vizzy:ack",
      requestId: payload.requestId,
      ok: payload.ok === true,
      ...(payload.error ? { error: payload.error } : {}),
    });
  },

  /* Native export ---------------------------------------------------- */

  /** One encoder chunk, written by the host at its absolute file offset. */
  async exportChunk(
    jobId: string,
    position: number,
    data: Uint8Array,
  ): Promise<{ bytes: number }> {
    const result = (await ipcRenderer.invoke("vizzy:export:chunk", {
      jobId,
      position,
      data,
    })) as { ok: true; data: { bytes: number } } | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && !result.ok ? result.error.message : "The host rejected that render chunk.");
    }
    return result.data;
  },

  exportProgress(payload: { jobId: string; done: number; total: number; stage: string }): void {
    ipcRenderer.send(BRIDGE_CHANNEL, {
      v: 1,
      type: "vizzy:export-progress",
      jobId: payload.jobId,
      done: payload.done,
      total: payload.total,
      stage: payload.stage,
    });
  },

  exportFinished(payload: {
    jobId: string;
    ok: boolean;
    cancelled: boolean;
    frames: number;
    error?: string;
  }): void {
    ipcRenderer.send(BRIDGE_CHANNEL, {
      v: 1,
      type: "vizzy:export-finished",
      jobId: payload.jobId,
      ok: payload.ok === true,
      cancelled: payload.cancelled === true,
      frames: Math.max(0, Math.round(Number(payload.frames) || 0)),
      ...(payload.error ? { error: payload.error.slice(0, 400) } : {}),
    });
  },

  aiReply(payload: VizzyAiReply): void {
    if (!payload || typeof payload.requestId !== "string") return;
    const error =
      payload.error &&
      typeof payload.error === "object" &&
      typeof payload.error.code === "string" &&
      typeof payload.error.message === "string"
        ? {
            code: payload.error.code.slice(0, 80),
            message: payload.error.message.slice(0, 800),
            details: payload.error.details,
          }
        : undefined;
    ipcRenderer.send(BRIDGE_CHANNEL, {
      v: 1,
      type: "vizzy:ai-reply",
      requestId: payload.requestId.slice(0, 120),
      ok: payload.ok === true,
      data: payload.data,
      ...(error ? { error } : {}),
    });
  },

  async aiStart(request: unknown): Promise<VizzyAiStartResult> {
    const result = (await ipcRenderer.invoke("vizzy:ai:start", request)) as
      | { ok: true; data: VizzyAiStartResult }
      | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && result.ok === false ? result.error.message : "AI Studio could not start.");
    }
    return result.data;
  },

  async aiCancel(taskId: string): Promise<{ cancelled: boolean }> {
    const result = (await ipcRenderer.invoke("vizzy:ai:cancel", { taskId })) as
      | { ok: true; data: { cancelled: boolean } }
      | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && result.ok === false ? result.error.message : "AI Studio could not cancel.");
    }
    return result.data;
  },

  async aiCritique(request: unknown): Promise<unknown> {
    const result = (await ipcRenderer.invoke("vizzy:ai:critique", request)) as
      | { ok: true; data: unknown }
      | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && result.ok === false ? result.error.message : "The quality review failed.");
    }
    return result.data;
  },

  async saveBuildReport(report: unknown): Promise<{ path: string }> {
    const result = (await ipcRenderer.invoke("vizzy:save-build-report", report)) as
      | { ok: true; data: { path: string } }
      | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && result.ok === false ? result.error.message : "The build report could not be saved.");
    }
    return result.data;
  },

  async openBuildReport(filePath: string): Promise<boolean> {
    const result = (await ipcRenderer.invoke("vizzy:open-build-report", { path: filePath })) as
      | { ok: true; data: boolean }
      | { ok: false; error: { message: string } };
    if (!result || result.ok !== true) {
      throw new Error(result && result.ok === false ? result.error.message : "The build report could not be opened.");
    }
    return result.data;
  },

  onAiEvent(handler: (payload: VizzyAiEventPayload) => void): () => void {
    const listener = (_event: unknown, payload: VizzyAiEventPayload) => handler(payload);
    ipcRenderer.on("vizzy:ai-event", listener);
    return () => {
      ipcRenderer.removeListener("vizzy:ai-event", listener);
    };
  },

  aiStudioClosed(): void {
    ipcRenderer.send(BRIDGE_CHANNEL, { v: 1, type: "vizzy:ai-studio-closed" });
  },

  onCommand(handler: (command: VizzyHostCommand) => void): () => void {
    const listener = (_event: unknown, message: HostMessage) => {
      const command = toCommand(message ?? {});
      if (command) handler(command);
    };
    ipcRenderer.on(BRIDGE_CHANNEL, listener);
    return () => {
      ipcRenderer.removeListener(BRIDGE_CHANNEL, listener);
    };
  },
};

contextBridge.exposeInMainWorld("camxoraVizzy", bridge);
