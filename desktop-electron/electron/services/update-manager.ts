/**
 * Background desktop updater.
 *
 * A published release is checked against the platform's generic feed
 * (`/api/v1/public/desktop-release/latest.yml`). electron-updater downloads the
 * installer silently, verifies the sha512 from the feed, and holds it until the
 * user clicks "Restart & install" (or quits the app). The renderer only ever
 * sees phases and byte progress — no tokens or paths.
 *
 * Mandatory gating stays in `updates.ts`: the JSON manifest decides whether the
 * app is blocked; this manager only delivers the bits. Keeping them separate
 * also lets the old 2.0.2–2.0.5 clients (which only understand the JSON
 * manifest) keep their force-update gate.
 */
import { logger } from "./logger";
import { getApiBaseUrl } from "./api-client";
import { APP_VERSION } from "../shared/version";
import type { UpdatePhase, UpdateState } from "../shared/types";

export interface UpdaterProgress {
  percent: number;
  transferred: number;
  total: number;
}

export interface UpdaterInfo {
  version: string;
  releaseNotes?: unknown;
}

export interface UpdaterLike {
  autoDownload: boolean;
  autoInstallOnAppQuit: boolean;
  disableDifferentialDownload: boolean;
  allowPrerelease: boolean;
  allowDowngrade: boolean;
  forceDevUpdateConfig: boolean;
  logger?: unknown;
  setFeedURL(options: { provider: "generic"; url: string }): void;
  checkForUpdates(): Promise<unknown>;
  quitAndInstall(isSilent?: boolean, isForceRunAfter?: boolean): void;
  on(
    event: "checking-for-update" | "update-not-available",
    listener: () => void,
  ): void;
  on(
    event: "update-available" | "update-downloaded",
    listener: (info: UpdaterInfo) => void,
  ): void;
  on(event: "download-progress", listener: (progress: UpdaterProgress) => void): void;
  on(event: "error", listener: (error: Error) => void): void;
}

export interface UpdateManagerOptions {
  isPackaged: boolean;
  /** Enable in a dev checkout (E2E / manual verification only). */
  force?: boolean;
  currentVersion?: string;
  /** Overrides the platform feed; tests point this at a loopback server. */
  feedUrl?: string;
  updater?: UpdaterLike;
  initialDelayMs?: number;
  intervalMs?: number;
  allowHttp?: boolean;
}

const DEFAULT_INITIAL_DELAY_MS = 20_000;
const DEFAULT_INTERVAL_MS = 30 * 60_000;
/** Coming back to the window asks again, but not on every click. */
const FOCUS_CHECK_GAP_MS = 5 * 60_000;

function feedUrlForApi(): string {
  return `${getApiBaseUrl().replace(/\/+$/, "")}/public/desktop-release`;
}

function allowedFeed(url: string, allowHttp: boolean): boolean {
  if (/^https:\/\//i.test(url)) return true;
  return allowHttp && /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(?:\/|$)/i.test(url);
}

function notesText(value: unknown): string | undefined {
  if (typeof value === "string") {
    const text = value.trim();
    return text || undefined;
  }
  if (!Array.isArray(value)) return undefined;
  const parts: string[] = [];
  for (const item of value) {
    if (!item || typeof item !== "object") continue;
    const note = (item as Record<string, unknown>).note;
    if (typeof note === "string" && note.trim()) parts.push(note.trim());
  }
  return parts.length ? parts.join("\n\n") : undefined;
}

async function loadAutoUpdater(): Promise<UpdaterLike | null> {
  try {
    const module = (await import("electron-updater")) as unknown as {
      autoUpdater?: UpdaterLike;
      default?: { autoUpdater?: UpdaterLike };
    };
    // The CJS package is interop-wrapped when imported from the bundled CJS
    // main; the named export may only exist on `default`.
    const updater = module.autoUpdater ?? module.default?.autoUpdater;
    if (!updater) {
      logger.warn("electron-updater has no autoUpdater export");
      return null;
    }
    return updater;
  } catch (error) {
    logger.warn("electron-updater unavailable", { error: String(error) });
    return null;
  }
}

export class UpdateManager {
  private readonly listeners = new Set<(state: UpdateState) => void>();
  private readonly currentVersion: string;
  private updater: UpdaterLike | null = null;
  private started = false;
  private initialTimer: NodeJS.Timeout | null = null;
  private intervalTimer: NodeJS.Timeout | null = null;
  private lastCheckAt = 0;
  private current: UpdateState;

  constructor(private readonly options: UpdateManagerOptions) {
    this.currentVersion = options.currentVersion ?? APP_VERSION;
    this.current = {
      phase: "idle",
      currentVersion: this.currentVersion,
      version: null,
      percent: 0,
      transferred: 0,
      total: 0,
      supported: Boolean(options.updater) || options.isPackaged || options.force === true,
    };
  }

  state(): UpdateState {
    return { ...this.current };
  }

  onChange(listener: (state: UpdateState) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /**
   * Subscribe to the feed and schedule checks. Returns false when this build
   * cannot self-install (dev checkout without an injected updater), so the UI
   * can fall back to the manual download link.
   */
  async start(schedule = true): Promise<boolean> {
    if (this.started) return Boolean(this.updater);
    this.started = true;

    if (!this.options.updater && !this.options.isPackaged && this.options.force !== true) {
      this.emit({ phase: "idle", supported: false });
      return false;
    }

    const updater = this.options.updater ?? (await loadAutoUpdater());
    if (!updater) {
      this.emit({ phase: "error", supported: false, message: "The updater is unavailable." });
      return false;
    }

    const feed = (this.options.feedUrl ?? feedUrlForApi()).trim().replace(/\/+$/, "");
    if (!allowedFeed(feed, this.options.allowHttp === true)) {
      this.emit({
        phase: "error",
        supported: false,
        message: "The update feed must use HTTPS.",
      });
      return false;
    }

    this.updater = updater;
    // In a dev checkout electron-updater refuses to check unless this is set;
    // it then reads `dev-app-update.yml` from the app directory.
    updater.forceDevUpdateConfig = !this.options.isPackaged && this.options.force === true;
    updater.logger = {
      info: (message: unknown) => logger.info("updater", { message: String(message) }),
      warn: (message: unknown) => logger.warn("updater", { message: String(message) }),
      error: (message: unknown) => logger.warn("updater", { message: String(message) }),
      debug: (message: unknown) => logger.info("updater", { message: String(message) }),
    };
    updater.autoDownload = true;
    // The ready badge waits for the user's click; a quit should not install an
    // update behind their back.
    updater.autoInstallOnAppQuit = false;
    // The API hosts the installer, not the differential blockmaps. A missing
    // blockmap would only add a failed request before the full download.
    updater.disableDifferentialDownload = true;
    updater.allowPrerelease = false;
    updater.allowDowngrade = false;
    updater.setFeedURL({ provider: "generic", url: feed });

    updater.on("checking-for-update", () => {
      if (this.busy()) return;
      this.emit({ phase: "checking", message: undefined });
    });
    updater.on("update-available", (info) => {
      this.emit({
        phase: "available",
        version: typeof info?.version === "string" ? info.version : null,
        notes: notesText(info?.releaseNotes),
        percent: 0,
        transferred: 0,
        total: 0,
        message: "Downloading in the background.",
      });
    });
    updater.on("download-progress", (progress) => {
      const total = Number(progress?.total) || 0;
      const transferred = Number(progress?.transferred) || 0;
      this.emit({
        phase: "downloading",
        percent: Math.max(0, Math.min(100, Math.round(Number(progress?.percent) || 0))),
        transferred: Math.max(0, transferred),
        total: Math.max(0, total),
        message: undefined,
      });
    });
    updater.on("update-downloaded", (info) => {
      this.emit({
        phase: "ready",
        version: typeof info?.version === "string" ? info.version : this.current.version,
        notes: notesText(info?.releaseNotes) ?? this.current.notes,
        percent: 100,
        transferred: this.current.total || this.current.transferred,
        total: this.current.total,
        message: "Restart to finish installing.",
      });
    });
    updater.on("update-not-available", () => {
      if (this.current.phase === "downloading" || this.current.phase === "ready") return;
      this.emit({ phase: "idle", version: null, percent: 0, transferred: 0, total: 0 });
    });
    updater.on("error", (error) => this.fail(error));

    this.emit({ phase: "idle", supported: true });
    if (!schedule) return true;

    const delay = Math.max(0, this.options.initialDelayMs ?? DEFAULT_INITIAL_DELAY_MS);
    logger.info("updater scheduled", {
      feed,
      delay,
      packaged: this.options.isPackaged,
      force: this.options.force === true,
    });
    this.initialTimer = setTimeout(() => this.check(), delay);
    const interval = this.options.intervalMs ?? DEFAULT_INTERVAL_MS;
    if (interval > 0) {
      this.intervalTimer = setInterval(() => this.check(), interval);
      this.intervalTimer.unref?.();
    }
    return true;
  }

  /** Ask the feed now; a download already in flight is left alone. */
  check(): boolean {
    if (!this.updater || this.busy()) return false;
    this.lastCheckAt = Date.now();
    logger.info("updater check requested", { phase: this.current.phase });
    void this.updater.checkForUpdates().catch((error: unknown) => this.fail(error));
    return true;
  }

  /**
   * The user came back to the window. An app left open for days finds a new
   * release this way without waiting for the timer or a restart.
   */
  checkOnFocus(now = Date.now()): boolean {
    // The first check belongs to the startup timer.
    if (this.lastCheckAt === 0 || now - this.lastCheckAt < FOCUS_CHECK_GAP_MS) return false;
    return this.check();
  }

  /** Restart into the downloaded installer. */
  install(): boolean {
    if (!this.updater) return false;
    if (this.current.phase !== "ready") return false;
    this.emit({ phase: "installing", message: "Restarting to install…" });
    try {
      this.updater.quitAndInstall(true, true);
      return true;
    } catch (error) {
      this.fail(error);
      return false;
    }
  }

  dispose(): void {
    if (this.initialTimer) clearTimeout(this.initialTimer);
    if (this.intervalTimer) clearInterval(this.intervalTimer);
    this.initialTimer = null;
    this.intervalTimer = null;
    this.listeners.clear();
  }

  private busy(): boolean {
    return (
      this.current.phase === "available" ||
      this.current.phase === "downloading" ||
      this.current.phase === "ready" ||
      this.current.phase === "installing"
    );
  }

  private fail(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    logger.warn("desktop update failed", { error: message });
    // A failed background check must not hide a downloaded, installable build.
    if (this.current.phase === "ready" || this.current.phase === "installing") return;
    this.emit({ phase: "error", message, percent: 0, transferred: 0, total: 0 });
  }

  private emit(patch: Partial<UpdateState>): void {
    this.current = { ...this.current, ...patch };
    const snapshot = { ...this.current };
    for (const listener of this.listeners) {
      try {
        listener(snapshot);
      } catch {
        // A renderer listener must never wedge the updater.
      }
    }
  }
}

export type { UpdatePhase };
