import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BatchPlanInput } from "../../src/features/music/music-batches";
import {
  SESSION_POLL_MS,
  useMusicSessionStore,
} from "../../src/features/music/music-session-store";
import { DEFAULT_MUSIC_SETTINGS } from "../../src/features/music/music-settings";
import { useSessionStore } from "../../src/store/session";

type Request = { method: string; path: string; body?: Record<string, unknown> };

const requests: Request[] = [];
let respond: (request: Request) => Promise<unknown>;
let created = 0;

const ok = (data: unknown) => ({ ok: true, data: { status: 200, data } });
const fail = (message: string) => ({ ok: false, error: { code: "X", message } });
const settle = () => vi.advanceTimersByTimeAsync(0);
const store = () => useMusicSessionStore.getState();

function plan(names: [string, string][], overrides: Partial<BatchPlanInput> = {}): BatchPlanInput {
  const profile = (name: string) => ({ id: name, name });
  return {
    primary: names.map(([name]) => profile(name)),
    secondary: names.map(([, name]) => profile(name)),
    descriptionId: "d1",
    structureId: "s1",
    songCount: 20,
    simpleMode: false,
    settings: DEFAULT_MUSIC_SETTINGS,
    accountSettings: {},
    fromDate: "2026-12-30",
    toDate: "2026-12-30",
    ...overrides,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  requests.length = 0;
  created = 0;
  respond = async (request) =>
    request.method === "POST"
      ? ok({ batch_id: `b${(created += 1)}`, status: "queued" })
      : ok({
          status: "completed",
          total_songs: 1,
          drafts_completed: 1,
          suno_submitted: 0,
          suno_completed: 0,
          suno_failed: 0,
        });
  vi.stubGlobal("window", {
    camxora: {
      api: {
        request: (request: Request) => {
          requests.push(request);
          return respond(request);
        },
      },
      files: {
        ensureDir: async (dir: string) => ({ ok: true, data: dir }),
        listDirs: async () => ({ ok: true, data: [] }),
      },
    },
  });
  useSessionStore.setState({ status: "authenticated" });
});

afterEach(() => {
  store().reset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("parallel music sessions", () => {
  it("submits one session while another is still submitting, each with its own values", async () => {
    const waiting: Array<() => void> = [];
    respond = (request) =>
      new Promise((resolve) => {
        waiting.push(() =>
          resolve(ok({ batch_id: `b-${request.body?.ok_profile_id}`, status: "queued" })),
        );
      });
    void store().start("one", plan([["Drive", "Reactor"]]));
    void store().start("two", plan([["Gravity", "Ignition"]], { songCount: 10, descriptionId: "d2" }));
    await settle();

    expect(requests.map((item) => [item.body?.ok_profile_id, item.body?.song_count, item.body?.description_id])).toEqual([
      ["Drive", 20, "d1"],
      ["Gravity", 10, "d2"],
    ]);
    waiting.forEach((release) => release());
    await settle();
    expect(store().runs.one.batches.map((batch) => batch.id)).toEqual(["b-Drive"]);
    expect(store().runs.two.batches.map((batch) => batch.id)).toEqual(["b-Gravity"]);
  });

  it("ignores a second start while the first is submitting", async () => {
    respond = () => new Promise(() => {});
    void store().start("one", plan([["Drive", "Reactor"]]));
    void store().start("one", plan([["Drive", "Reactor"]]));
    await settle();
    expect(requests).toHaveLength(1);
  });

  it("polls every session to the end, then stops", async () => {
    void store().start("one", plan([["Drive", "Reactor"]]));
    void store().start("two", plan([["Gravity", "Ignition"]]));
    await settle();
    await vi.advanceTimersByTimeAsync(SESSION_POLL_MS);
    expect(store().runs.one.batches[0].status).toBe("completed");
    expect(store().runs.two.batches[0].status).toBe("completed");
    const count = requests.length;
    await vi.advanceTimersByTimeAsync(SESSION_POLL_MS * 4);
    expect(requests).toHaveLength(count);
  });

  it("reports the reason of a failed pair and keeps the created one", async () => {
    respond = async (request) =>
      request.body?.ok_profile_id === "Prime"
        ? fail("Not enough credits.")
        : ok({ batch_id: "b1", status: "queued" });
    void store().start("two", plan([["Gravity", "Ignition"], ["Prime", "Vortex"]]));
    await settle();
    const run = store().runs.two;
    expect(run.batches).toHaveLength(1);
    expect(run.problem).toBe(true);
    expect(run.message).toContain("Prime ↔ Vortex");
    expect(run.message).toContain("Not enough credits.");
  });

  it("gives parallel runs of one channel different manual folders", async () => {
    const manual = { accountSettings: { imageSourceMode: "manual", sunoOutputDir: "C:\\Runs" } };
    void store().start("one", plan([["Drive", "Reactor"]], manual));
    void store().start("two", plan([["Drive", "Gravity"]], manual));
    await settle();
    expect(requests.map((item) => item.body?.ok_run_dir)).toEqual([
      "C:\\Runs\\Drive\\2026-12-30",
      "C:\\Runs\\Drive\\2026-12-30_02",
    ]);
  });

  it("stops submitting and forgets the runs on sign-out", async () => {
    let release = () => {};
    respond = () =>
      new Promise((resolve) => {
        release = () => resolve(ok({ batch_id: "b1", status: "queued" }));
      });
    void store().start("two", plan([["Gravity", "Ignition"], ["Prime", "Vortex"]]));
    await settle();
    useSessionStore.getState().clear();
    release();
    await settle();
    expect(requests).toHaveLength(1);
    expect(store().runs).toEqual({});
  });
});
