// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DiscoverShelves, PlaylistView } from "@/components/CatalogPages";
import { Player } from "@/components/Player";
import { PlayerProvider } from "@/components/PlayerProvider";
import { isTrustedPlayUrl } from "@/lib/playback/streaming-api";
import { formatDuration, formatPlays, toPlayerTrack } from "@/lib/catalog-api";

type Answer = { status?: number; body?: unknown };
let answers: Record<string, Answer>;
let calls: string[];

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status });
}

beforeEach(() => {
  calls = [];
  answers = {};
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const path = String(input).split("?")[0];
      calls.push(path);
      const answer = answers[path];
      return answer ? json(answer.status ?? 200, answer.body ?? {}) : json(404, {});
    })
  );
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const song = { id: "t1", title: "River", artist_name: "Sok", play_count: 3, duration_seconds: 61 };
const page = (items: unknown[]) => ({ items, total: items.length, limit: 10, offset: 0 });

function show(node: React.ReactNode) {
  return render(
    <PlayerProvider>
      {node}
      <Player />
    </PlayerProvider>
  );
}

function discover(tracks: unknown[]) {
  answers["/api/v3/public/streaming/home"] = { body: { recent_tracks: tracks, albums: [] } };
  answers["/api/v3/public/streaming/genres"] = { body: { items: [] } };
  answers["/api/v3/web-music/public/playlists"] = { body: page([]) };
  answers["/api/v3/web-music/public/artists"] = { body: page([]) };
}

describe("catalogue values", () => {
  it("never invents a length or play count", () => {
    expect(formatDuration(null)).toBe("");
    expect(formatDuration(61.4)).toBe("1:01");
    expect(formatPlays(0)).toBe("New");
    expect(formatPlays(1_200_000)).toBe("1.2M");
    expect(toPlayerTrack({ id: "a" })).toMatchObject({
      duration: 0,
      subject: { type: "stream_track", id: "a" },
    });
    expect(
      toPlayerTrack({ id: "row", task_id: "task", variant: "alt", play_url: "/x" })
    ).toMatchObject({
      subject: { type: "suno_task", id: "task", variant: "alt" },
      fallbackUrl: "/x",
    });
  });
});

describe("audio addresses", () => {
  it("trusts only Camxora audio paths on this site", () => {
    const token = "abc.DEF-1_2";
    expect(isTrustedPlayUrl(`/api/v3/web-music/licenses/hls/${token}/index.m3u8`)).toBe(true);
    expect(isTrustedPlayUrl(`/api/v3/web-music/play/${token}`)).toBe(true);
    expect(isTrustedPlayUrl("https://evil.example/api/v3/web-music/play/abc")).toBe(false);
    expect(isTrustedPlayUrl("/api/v3/auth/logout")).toBe(false);
    expect(isTrustedPlayUrl("blob:http://localhost/1")).toBe(false);
  });
});

describe("player", () => {
  it("starts empty instead of with sample songs", () => {
    show(null);
    expect(screen.getByText("Nothing playing")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Play" }).hasAttribute("disabled")).toBe(true);
  });

  it("asks for the stream address and plays it", async () => {
    discover([song]);
    answers["/api/v3/public/streaming/tracks/t1/play-url"] = {
      body: { url: "/api/v3/public/streaming/tracks/t1/stream", package_status: "none" },
    };
    show(<DiscoverShelves />);
    await userEvent.click(await screen.findByRole("button", { name: "Play River" }));
    await waitFor(() => expect(HTMLMediaElement.prototype.play).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Pause River" })).toBeTruthy();
  });

  it("asks a guest to sign in and does not pretend to play", async () => {
    discover([song]);
    answers["/api/v3/public/streaming/tracks/t1/play-url"] = { status: 401 };
    show(<DiscoverShelves />);
    await userEvent.click(await screen.findByRole("button", { name: "Play River" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Sign in to listen.");
    expect(screen.getByRole("button", { name: "Play River" })).toBeTruthy();
  });

  it("says so when a protected track gives no licence", async () => {
    discover([song]);
    answers["/api/v3/public/streaming/tracks/t1/play-url"] = {
      body: { url: "/x", package_status: "ready" },
    };
    show(<DiscoverShelves />);
    await userEvent.click(await screen.findByRole("button", { name: "Play River" }));
    expect((await screen.findByRole("alert")).textContent).toContain("not ready");
    expect(screen.getByRole("button", { name: "Play River" })).toBeTruthy();
  });
});

describe("pages", () => {
  it("shows an empty state, not invented music", async () => {
    discover([]);
    show(<DiscoverShelves />);
    expect(await screen.findByText("No public music yet")).toBeTruthy();
  });

  it("keeps the other shelves when one request fails", async () => {
    discover([song]);
    answers["/api/v3/web-music/public/artists"] = { status: 500 };
    show(<DiscoverShelves />);
    expect(await screen.findByText("River")).toBeTruthy();
  });

  it("reports a failure when the whole catalogue is down", async () => {
    show(<DiscoverShelves />);
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("offers sign-in for a playlist and lists only finished songs", async () => {
    answers["/api/v3/web-music/playlists/p1"] = { status: 401 };
    answers["/api/v3/web-music/playlists/p1/items"] = { status: 401 };
    const view = show(<PlaylistView playlistId="p1" />);
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link.getAttribute("href")).toBe("/login?next=%2Fplaylists%2Fp1");
    view.unmount();

    answers["/api/v3/web-music/playlists/p1"] = { body: { name: "Night" } };
    answers["/api/v3/web-music/playlists/p1/items"] = {
      body: {
        items: [
          { id: "i1", task_id: "k1", title: "Done", ready: true, audio_url: "/a.mp3" },
          { id: "i2", task_id: "k2", title: "Pending", ready: false, audio_url: "" },
        ],
      },
    };
    show(<PlaylistView playlistId="p1" />);
    expect(await screen.findByText("Done")).toBeTruthy();
    expect(screen.queryByText("Pending")).toBeNull();
    await act(async () => undefined);
  });
});
