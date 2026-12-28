import { describe, expect, it, vi } from "vitest";
import { UpdateManager, type UpdaterLike } from "../../electron/services/update-manager";
import type { UpdateState } from "../../electron/shared/types";

type Handler = (...args: unknown[]) => void;

function fakeUpdater() {
  const handlers = new Map<string, Handler[]>();
  const state = {
    feedUrl: "",
    checking: 0,
    installed: [] as Array<{ silent: boolean | undefined; force: boolean | undefined }>,
    fail: null as Error | null,
  };
  const updater = {
    autoDownload: false,
    autoInstallOnAppQuit: false,
    disableDifferentialDownload: false,
    allowPrerelease: true,
    allowDowngrade: true,
    setFeedURL(options: { provider: "generic"; url: string }) {
      state.feedUrl = options.url;
    },
    async checkForUpdates() {
      state.checking += 1;
      if (state.fail) throw state.fail;
      return null;
    },
    quitAndInstall(silent?: boolean, force?: boolean) {
      state.installed.push({ silent, force });
    },
    on(event: string, listener: Handler) {
      const list = handlers.get(event) ?? [];
      list.push(listener);
      handlers.set(event, list);
    },
  } as unknown as UpdaterLike;
  const emit = (event: string, ...args: unknown[]) => {
    for (const listener of handlers.get(event) ?? []) listener(...args);
  };
  return { updater, state, emit };
}

function manager(updater: UpdaterLike, overrides: Partial<{ allowHttp: boolean; feedUrl: string }> = {}) {
  return new UpdateManager({
    isPackaged: true,
    currentVersion: "2.0.6",
    feedUrl: overrides.feedUrl ?? "https://updates.example.com/desktop-release",
    allowHttp: overrides.allowHttp,
    updater,
  });
}

async function started(updater: UpdaterLike) {
  const instance = manager(updater);
  const states: UpdateState[] = [];
  instance.onChange((state) => states.push(state));
  expect(await instance.start(false)).toBe(true);
  return { instance, states };
}

describe("update manager", () => {
  it("configures the generic feed and auto-download", async () => {
    const { updater, state } = fakeUpdater();
    const { instance } = await started(updater);
    expect(state.feedUrl).toBe("https://updates.example.com/desktop-release");
    expect(updater.autoDownload).toBe(true);
    expect(updater.autoInstallOnAppQuit).toBe(false);
    expect(updater.disableDifferentialDownload).toBe(true);
    expect(instance.state()).toMatchObject({ phase: "idle", supported: true });
  });

  it("moves from available to downloading to ready", async () => {
    const { updater, emit } = fakeUpdater();
    const { instance } = await started(updater);

    emit("update-available", { version: "2.0.7", releaseNotes: "Faster progress page." });
    expect(instance.state()).toMatchObject({
      phase: "available",
      version: "2.0.7",
      notes: "Faster progress page.",
    });

    emit("download-progress", { percent: 42, transferred: 420, total: 1000 });
    expect(instance.state()).toMatchObject({
      phase: "downloading",
      percent: 42,
      transferred: 420,
      total: 1000,
    });

    emit("update-downloaded", { version: "2.0.7" });
    expect(instance.state()).toMatchObject({
      phase: "ready",
      version: "2.0.7",
      percent: 100,
    });
  });

  it("installs only a ready update and asks the updater to restart", async () => {
    const { updater, state, emit } = fakeUpdater();
    const { instance } = await started(updater);

    expect(instance.install()).toBe(false);
    emit("update-downloaded", { version: "2.0.7" });
    expect(instance.install()).toBe(true);
    expect(state.installed).toEqual([{ silent: true, force: true }]);
    expect(instance.state().phase).toBe("installing");
  });

  it("does not start a check while downloading or ready", async () => {
    const { updater, state, emit } = fakeUpdater();
    const { instance } = await started(updater);

    emit("update-available", { version: "2.0.7" });
    state.checking = 0;
    expect(instance.check()).toBe(false);
    emit("update-downloaded", { version: "2.0.7" });
    expect(instance.check()).toBe(false);
    expect(state.checking).toBe(0);
  });

  it("keeps a ready build when a later check fails", async () => {
    const { updater, emit } = fakeUpdater();
    const { instance } = await started(updater);

    emit("update-downloaded", { version: "2.0.7" });
    emit("error", new Error("network down"));
    expect(instance.state().phase).toBe("ready");

    const failed = fakeUpdater();
    const second = (await started(failed.updater)).instance;
    failed.emit("error", new Error("network down"));
    expect(second.state()).toMatchObject({ phase: "error", message: "network down" });
  });

  it("checks again when the user returns to a long-open window", async () => {
    const { updater, state, emit } = fakeUpdater();
    const { instance } = await started(updater);

    // Before the startup check there is nothing to repeat.
    expect(instance.checkOnFocus()).toBe(false);
    expect(instance.check()).toBe(true);
    expect(instance.checkOnFocus(Date.now() + 60_000)).toBe(false);
    expect(instance.checkOnFocus(Date.now() + 6 * 60_000)).toBe(true);
    expect(state.checking).toBe(2);

    emit("update-downloaded", { version: "2.0.7" });
    expect(instance.checkOnFocus(Date.now() + 60 * 60_000)).toBe(false);
  });

  it("finds a release published while the app stays open", async () => {
    vi.useFakeTimers();
    try {
      const { updater, state } = fakeUpdater();
      const instance = manager(updater);
      await instance.start();
      await vi.advanceTimersByTimeAsync(20_000);
      expect(state.checking).toBe(1);
      await vi.advanceTimersByTimeAsync(60 * 60_000);
      expect(state.checking).toBeGreaterThanOrEqual(3);
      instance.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  it("reports supported=false outside a packaged build", async () => {
    const instance = new UpdateManager({ isPackaged: false });
    expect(await instance.start(false)).toBe(false);
    expect(instance.state()).toMatchObject({ phase: "idle", supported: false });
  });

  it("refuses a plain-http feed unless explicitly allowed", async () => {
    const { updater } = fakeUpdater();
    const instance = manager(updater, { feedUrl: "http://updates.example.com/desktop" });
    expect(await instance.start(false)).toBe(false);
    expect(instance.state()).toMatchObject({ phase: "error", supported: false });
  });
});
