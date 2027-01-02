import { describe, expect, it } from "vitest";
import {
  buildPreset,
  MUSIC_PRESETS_KEY,
  nextPresetName,
  presetIsModified,
  presetNameError,
  readMusicPresets,
  resolvePreset,
  starterPresets,
  type MusicPreset,
} from "../../src/features/music/music-presets";

const NAMES = [
  "Bassvolt",
  "BASS DRIVE",
  "Bass Nova",
  "Bass Reactor",
  "Bass Gravity",
  "Bass Ignition",
  "Bass Prime",
  "Bass Vortex",
  "Thunder Bass",
  "Beattok Remixes",
];
const profiles = NAMES.map((name, index) => ({ id: `p${index}`, name }));
const descriptions = [
  { id: "d1", name: "EDM / Workout Gym" },
  { id: "d2", name: "Bass Recipe C", needs_custom_mode: true },
];

const preset: MusicPreset = {
  id: "a",
  name: "Session 1",
  primary: [{ id: "p1", name: "BASS DRIVE" }],
  secondary: [{ id: "p3", name: "Bass Reactor" }],
  description: { id: "d2", name: "Bass Recipe C" },
  songCount: 20,
};

describe("starter presets", () => {
  const starters = starterPresets(profiles, descriptions);

  it("holds the two requested sessions", () => {
    expect(
      starters.map((item) => ({
        name: item.name,
        pairs: item.primary.map((ref, index) => [ref.name, item.secondary[index].name]),
        description: item.description,
        songCount: item.songCount,
      })),
    ).toEqual([
      {
        name: "Session 1",
        pairs: [["BASS DRIVE", "Bass Reactor"]],
        description: { id: "d2", name: "Bass Recipe C" },
        songCount: 20,
      },
      {
        name: "Session 2",
        pairs: [
          ["Bass Gravity", "Bass Ignition"],
          ["Bass Prime", "Bass Vortex"],
          ["Thunder Bass", "Beattok Remixes"],
        ],
        description: { id: "d1", name: "EDM / Workout Gym" },
        songCount: 10,
      },
    ]);
  });

  it("never includes Bassvolt or Bass Nova", () => {
    const used = starters.flatMap((item) => [...item.primary, ...item.secondary]);
    expect(used.map((ref) => ref.id)).not.toContain("p0");
    expect(used.map((ref) => ref.id)).not.toContain("p2");
  });

  it("offers nothing to an account without these channels", () => {
    expect(starterPresets([{ id: "x", name: "Night Shift" }], descriptions)).toEqual([]);
  });

  it("keeps a missing description by name and finds it once it exists", () => {
    const [first] = starterPresets(profiles, []);
    expect(first.description).toEqual({ id: "", name: "Bass Recipe C" });
    expect(resolvePreset(first, profiles, []).missing).toEqual(['description "Bass Recipe C"']);
    expect(resolvePreset(first, profiles, descriptions).description?.id).toBe("d2");
  });

  it("finds a description that was saved with a subtitle", () => {
    const long = {
      id: "d9",
      name: "Bass Recipe C - Long Build Extended (140 BPM)",
      needs_custom_mode: true,
    };
    const [first] = starterPresets(profiles, [long]);
    expect(first.description).toEqual({ id: "d9", name: long.name });
    const twin = { ...long, id: "d10", name: "Bass Recipe C - Short" };
    expect(starterPresets(profiles, [long, twin])[0].description.id).toBe("");
  });
});

describe("stored presets", () => {
  it("separates never saved from all deleted", () => {
    expect(readMusicPresets({})).toBeNull();
    expect(readMusicPresets({ [MUSIC_PRESETS_KEY]: [] })).toEqual([]);
  });

  it("round-trips and accepts a JSON string", () => {
    expect(readMusicPresets({ [MUSIC_PRESETS_KEY]: [preset] })).toEqual([preset]);
    expect(readMusicPresets({ [MUSIC_PRESETS_KEY]: JSON.stringify([preset]) })).toEqual([preset]);
  });

  it("drops damaged entries and clamps the song count", () => {
    const read = readMusicPresets({
      [MUSIC_PRESETS_KEY]: [
        null,
        { ...preset, secondary: [] },
        { ...preset, primary: [null] },
        { ...preset, songCount: 900 },
      ],
    });
    expect(read).toEqual([{ ...preset, songCount: 50 }]);
  });
});

describe("resolving and editing", () => {
  it("drops half a pair whole so other pairs keep their partner", () => {
    const two = {
      ...preset,
      primary: [{ id: "gone", name: "Gone" }, ...preset.primary],
      secondary: [{ id: "p4", name: "Bass Gravity" }, ...preset.secondary],
    };
    const resolved = resolvePreset(two, profiles, descriptions);
    expect(resolved.primary.map((item) => item.id)).toEqual(["p1"]);
    expect(resolved.secondary.map((item) => item.id)).toEqual(["p3"]);
    expect(resolved.missing).toEqual(['channel "Gone"']);
  });

  it("detects changes, including a different pair order", () => {
    const resolved = resolvePreset(preset, profiles, descriptions);
    const same = { primaryIds: ["p1"], secondaryIds: ["p3"], descriptionId: "d2", songCount: 20 };
    expect(presetIsModified(resolved, same)).toBe(false);
    expect(presetIsModified(resolved, { ...same, songCount: 10 })).toBe(true);
    expect(presetIsModified(resolved, { ...same, descriptionId: "d1" })).toBe(true);
    expect(
      presetIsModified(resolved, { ...same, primaryIds: ["p3"], secondaryIds: ["p1"] }),
    ).toBe(true);
  });

  it("builds a preset from the page and checks names", () => {
    expect(
      buildPreset("a", " Session 1 ", {
        primary: [profiles[1]],
        secondary: [profiles[3]],
        description: descriptions[1],
        songCount: 20,
      }),
    ).toEqual(preset);
    expect(presetNameError("session 1", [preset])).not.toBe("");
    expect(presetNameError("session 1", [preset], "a")).toBe("");
    expect(presetNameError("  ", [])).not.toBe("");
    expect(nextPresetName([{ ...preset, name: "Session 2" }])).toBe("Session 3");
  });
});
