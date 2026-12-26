import { describe, expect, it } from "vitest";
import {
  buildMusicBriefDraft,
  buildMusicConfig,
  defaultMusicBrief,
  parseThemes,
  validateMusicBrief,
} from "../../src/features/settings/music-brief";
import {
  buildPublicationDraft,
  emptyPublicationDraft,
  repeatsEveryTitle,
  validatePublicationDraft,
} from "../../src/features/settings/settings-types";

describe("music brief settings", () => {
  it("is off until the user turns it on", () => {
    expect(defaultMusicBrief().enabled).toBe(false);
    expect(buildMusicBriefDraft(undefined)).toEqual(defaultMusicBrief());
    expect(emptyPublicationDraft().music.enabled).toBe(false);
  });

  it("round-trips through the stored shape", () => {
    const draft = { ...defaultMusicBrief(), enabled: true, themes: "Gym\nBoat | sea", durationSec: 0 };
    expect(buildMusicConfig(draft)).toMatchObject({ enabled: true, style_weight: 0.75, variety: 0, duration_sec: null });
    expect(buildMusicBriefDraft(buildMusicConfig(draft))).toEqual(draft);
  });

  it("parses themes and explains invalid values", () => {
    expect(parseThemes("\n Gym | a | b \n|x\n")).toEqual([{ name: "Gym", setting: "a", energy: "b" }]);
    const base = defaultMusicBrief();
    expect(validateMusicBrief(base)).toBeNull();
    expect(validateMusicBrief({ ...base, themes: " " })).toMatch(/at least one theme/);
    expect(validateMusicBrief({ ...base, durationSec: 30 })).toMatch(/60-360/);
    expect(validateMusicBrief({ ...base, variety: 101 })).toMatch(/0-100/);
  });

  it("warns about titles that repeat and allows several templates", () => {
    expect(repeatsEveryTitle("MEGA BASS EDM {year}")).toBe(true);
    expect(repeatsEveryTitle("MEGA BASS {theme}")).toBe(false);
    expect(repeatsEveryTitle("")).toBe(false);
    const draft = { ...emptyPublicationDraft(), titleTemplate: `${"a".repeat(90)}\n${"b".repeat(90)}` };
    const context = { connected: false, playlistsLoaded: false, playlists: [] };
    expect(validatePublicationDraft(draft, context)).toEqual({});
  });

  it("defaults disclosure to on but keeps a saved No", () => {
    const profile = (youtube_config: Record<string, unknown>) =>
      ({ id: "p", name: "P", youtube_config }) as unknown as Parameters<typeof buildPublicationDraft>[0];
    expect(buildPublicationDraft(profile({})).aiUse).toBe(true);
    expect(buildPublicationDraft(profile({ ai_use: false })).aiUse).toBe(false);
  });
});
