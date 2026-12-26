import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { buildKitText, hashtags, sunoStylePrompt, type KitInput } from "../../electron/services/publish-kit";
import { YoutubeUploadService } from "../../electron/services/youtube-upload";
import { writeTrackList } from "../../electron/services/pipeline-mix";
import { clock, groupByBatch } from "../../src/features/publish-kit/kit-batches";
import { newMerges } from "../../src/features/publish-kit/new-merges";
import type { ApiRequest, PipelineSnapshot } from "../../electron/shared/types";

const tracks = [0, 1200, 2400].map((startSec, index) => ({
  title: `Drop ${index + 1}`,
  startSec,
  durationSec: 1200,
}));

function input(overrides: Partial<KitInput> = {}): KitInput {
  return {
    album: "Redline Pulse",
    channel: "BASS DRIVE",
    theme: { name: "Muscle Car", setting: "engine start, burnout", energy: "hard and confident" },
    tracks,
    youtubeConfig: { keywords: ["mega bass", "edm"], description: "Subscribe!\n\nNew mixes weekly." },
    usedTitles: [],
    now: new Date(2026, 11, 26),
    ...overrides,
  };
}

describe("publish kit text", () => {
  it("leads titles with the channel's own search term and puts used ones last", () => {
    const first = buildKitText(input()).titles;
    expect(first[0].text).toBe("MEGA BASS 🔊 Muscle Car Bass Boosted EDM 2026");
    expect(new Set(first.map((title) => title.text)).size).toBe(first.length);
    expect(first.every((title) => title.text.length <= 100 && !title.alreadyUsed)).toBe(true);

    const again = buildKitText(input({ usedTitles: [first[0].text.toLowerCase()] })).titles;
    expect(again.at(-1)).toEqual({ text: first[0].text, alreadyUsed: true });
    expect(again[0].alreadyUsed).toBe(false);
  });

  it("puts the channel's own templates first", () => {
    const { titles } = buildKitText(input({ youtubeConfig: { title_template: "{theme} by {channel}" } }));
    expect(titles[0].text).toBe("Muscle Car by BASS DRIVE");
  });

  it("writes a description with the theme, the channel text, chapters and hashtags", () => {
    const { description } = buildKitText(input());
    expect(description).toBe(
      [
        "Muscle Car bass music from BASS DRIVE: 1 hour of bass boosted EDM. Engine start, burnout. Hard and confident.",
        "Subscribe!\n\nNew mixes weekly.",
        "Tracklist:\n00:00 Drop 1\n20:00 Drop 2\n40:00 Drop 3",
        "#megabass #edm #musclecarmusic",
      ].join("\n\n"),
    );
  });

  it("stays neutral for a channel without a brief or a track list", () => {
    const kit = buildKitText(input({ theme: null, tracks: [], youtubeConfig: {} }));
    expect(kit.sunoPrompt).toBeNull();
    expect(kit.thumbnailText).toBe("REDLINE PULSE");
    expect(`${kit.titles.map((title) => title.text).join()} ${kit.description}`).not.toMatch(/bass boosted|undefined/i);
    expect(kit.titles.map((title) => title.text)).toContain("Redline Pulse | BASS DRIVE");
  });

  it("keeps the Suno prompt within the style box", () => {
    const prompt = sunoStylePrompt({ name: "Drift", setting: "x".repeat(120), energy: "y".repeat(120) });
    expect(prompt.length).toBeLessThanOrEqual(1000);
    expect(prompt).toContain("drift mix");
    expect(hashtags(["a", "Night Drive", "night drive", "R&B"])).toBe("#nightdrive #rb");
  });
});

describe("publish kit list", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-kit-"));
  afterAll(() => fs.rmSync(root, { recursive: true, force: true }));

  function batch(batchId: string, folder: string, updatedAt: number, exists = true) {
    const outputDir = path.join(root, folder);
    fs.mkdirSync(outputDir, { recursive: true });
    const mergedOutput = path.join(outputDir, "album.mp4");
    if (exists) fs.writeFileSync(mergedOutput, "x");
    return { batchId, outputDir, merge: true, mergeName: null, mergedOutput, status: "done", error: null, createdAt: 1, updatedAt };
  }

  it("lists merged long albums, newest first, without a YouTube connection", async () => {
    const instance = new YoutubeUploadService({
      batches: () => [
        batch("b1:long:p1:OK", "2026-12-01_First", 10),
        batch("b2:long:p1:OK", "2026-12-02_Second", 20),
        batch("b2:reel:p1:OK", "2026-12-02_Reel", 30),
        batch("b3:long:p1:OK", "2026-12-03_Deleted", 40, false),
      ],
      api: async (request: ApiRequest) => {
        if (request.path === "/profiles") {
          return {
            data: [{ id: "p1", name: "BASS DRIVE", music_config: { themes: [{ name: "Gym", setting: "last set" }] } }],
          };
        }
        if (request.path === "/batches/b2/music-theme") return { data: { theme: "Gym" } };
        throw new Error("unavailable");
      },
    });
    const kits = await instance.kits();
    expect(kits.map((kit) => [kit.album, kit.theme])).toEqual([
      ["Second", "Gym"],
      ["First", null],
    ]);
    expect(kits[0].sunoPrompt).toContain("last set");
    expect(kits[0].channel).toBe("BASS DRIVE");
    expect(kits[0].tracks).toEqual([]);
  });

  it("makes one kit per batch, each channel with exactly its own merged songs", async () => {
    const mine = batch("b9:long:p1:OK", "2026-12-04_Mine", 10);
    const other = batch("b9:long:p2:ALT", "2026-12-04_Other", 12);
    const names = Array.from({ length: 10 }, (_, index) => `Song ${index + 1}`);
    const list = (titles: string[]) =>
      titles.map((title, index) => ({ title, startSec: index * 180, durationSec: 180, dropSec: 30 }));
    writeTrackList(mine.mergedOutput, list(names));
    writeTrackList(other.mergedOutput, list([...names].reverse()));
    const instance = new YoutubeUploadService({
      batches: () => [mine, other, batch("b8:long:p1:OK", "2026-12-03_Before", 5)],
      api: async (request: ApiRequest) => {
        if (request.path === "/profiles") return { data: [{ id: "p1", name: "One" }, { id: "p2", name: "Two" }] };
        throw new Error("unavailable");
      },
    });
    const grouped = groupByBatch(await instance.kits());
    expect(grouped.map((item) => [item.runId, item.kits.map((kit) => kit.channel)])).toEqual([
      ["b9", ["One", "Two"]],
      ["b8", ["One"]],
    ]);
    const [one, two] = grouped[0].kits;
    expect(one.tracks.map((item) => item.title)).toEqual(names);
    expect(two.tracks[0]).toEqual({ title: "Song 10", startSec: 0, durationSec: 180, dropSec: 30 });
    for (const name of names) expect(one.description).toContain(name);
    expect([clock(65), clock(605), clock(3729)]).toEqual(["1:05", "10:05", "1:02:09"]);
  });
});

describe("merge notice", () => {
  const row = (batchId: string, status: string, mergedOutput: string | null, updatedAt = 1) =>
    ({ batchId, status, mergedOutput, updatedAt }) as unknown as PipelineSnapshot["batches"][number];

  it("announces a new long merge once, and a repeated merge again", () => {
    const first = newMerges(null, [row("a:long:p:OK", "done", "/a.mp4")]);
    expect(first.fresh).toEqual([]);
    const merged = newMerges(first.seen, [
      row("a:long:p:OK", "done", "/a.mp4", 9),
      row("b:long:p:OK", "done", "/b.mp4"),
      row("c:reel:p:OK", "done", "/c.mp4"),
    ]);
    expect(merged.fresh).toEqual(["b:long:p:OK"]);
    const busy = newMerges(merged.seen, [row("b:long:p:OK", "merging", "/b.mp4")]);
    expect(newMerges(busy.seen, [row("b:long:p:OK", "done", "/b.mp4")]).fresh).toEqual(["b:long:p:OK"]);
  });
});
