/**
 * Channel music brief: the editable form of `profile.music_config`.
 *
 * Mirrors `platform_api/services/music_brief.py`, which validates again on save.
 */

export type VocalMode = "hooks" | "mixed" | "instrumental";

export const VOCAL_MODE_OPTIONS: Array<{ value: VocalMode; label: string }> = [
  { value: "mixed", label: "Mixed: hooks and instrumentals" },
  { value: "hooks", label: "Short vocal hooks" },
  { value: "instrumental", label: "Instrumental only" },
];

export const DEFAULT_THEME_LINES = [
  "Night Drive | empty highway, city lights | steady and hypnotic",
  "Subwoofer Test | car audio, windows shaking | slow, very heavy bass",
  "Gym | last set, heavy lift | fast and aggressive",
  "Muscle Car | engine start, burnout | hard and confident",
  "Off-Road | mud, jungle, mountain trail | raw and pounding",
  "Drift | tunnel, tyre smoke | quick and tense",
  "Club | packed floor, strobe lights | big drops and chants",
];

export const DEFAULT_NEGATIVE_TAGS =
  "ballad, acoustic guitar, piano ballad, folk, lo-fi, soft romantic vocals, " +
  "storytelling verses, spoken intro, long ambient intro, orchestral";

export interface MusicBriefDraft {
  enabled: boolean;
  /** One theme per line: `Name | setting | energy`. */
  themes: string;
  vocalMode: VocalMode;
  negativeTags: string;
  /** Percentages; the API stores 0-1. */
  styleWeight: number;
  weirdness: number;
  variety: number;
  /** Seconds; 0 lets Suno decide. */
  durationSec: number;
}

export interface MusicTheme {
  name: string;
  setting: string;
  energy: string;
}

function recordOf(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function defaultMusicBrief(): MusicBriefDraft {
  return {
    enabled: false,
    themes: DEFAULT_THEME_LINES.join("\n"),
    vocalMode: "mixed",
    negativeTags: DEFAULT_NEGATIVE_TAGS,
    styleWeight: 75,
    weirdness: 25,
    variety: 0,
    durationSec: 180,
  };
}

export function parseThemes(text: string): MusicTheme[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.split("|").map((part) => part.trim()))
    .filter((parts) => parts[0])
    .map(([name, setting = "", energy = ""]) => ({ name, setting, energy }));
}

function percent(value: unknown, fallback: number): number {
  return typeof value === "number" && value >= 0 && value <= 1 ? Math.round(value * 100) : fallback;
}

export function buildMusicBriefDraft(config: unknown): MusicBriefDraft {
  const record = recordOf(config);
  const base = defaultMusicBrief();
  if (Object.keys(record).length === 0) return base;
  const themes = Array.isArray(record.themes)
    ? record.themes
        .map(recordOf)
        .filter((theme) => typeof theme.name === "string" && theme.name)
        .map((theme) =>
          [theme.name, theme.setting, theme.energy]
            .map((part) => (typeof part === "string" ? part : ""))
            .join(" | ")
            .replace(/(\s*\|\s*)+$/, ""),
        )
    : [];
  return {
    enabled: record.enabled === true,
    themes: themes.length ? themes.join("\n") : base.themes,
    vocalMode:
      VOCAL_MODE_OPTIONS.find((option) => option.value === record.vocal_mode)?.value ??
      base.vocalMode,
    negativeTags:
      typeof record.negative_tags === "string" ? record.negative_tags : base.negativeTags,
    styleWeight: percent(record.style_weight, base.styleWeight),
    weirdness: percent(record.weirdness, base.weirdness),
    variety: percent(record.variety, base.variety),
    durationSec: typeof record.duration_sec === "number" ? record.duration_sec : 0,
  };
}

export function buildMusicConfig(draft: MusicBriefDraft): Record<string, unknown> {
  return {
    enabled: draft.enabled,
    themes: parseThemes(draft.themes),
    vocal_mode: draft.vocalMode,
    negative_tags: draft.negativeTags.trim(),
    style_weight: draft.styleWeight / 100,
    weirdness: draft.weirdness / 100,
    variety: draft.variety / 100,
    duration_sec: draft.durationSec || null,
  };
}

/** First problem worth showing, or null. */
export function validateMusicBrief(draft: MusicBriefDraft): string | null {
  const themes = parseThemes(draft.themes);
  if (!themes.length) return "Add at least one theme.";
  if (themes.length > 20) return "Use 20 themes or fewer.";
  if (themes.some((theme) => theme.name.length > 40)) return "Keep theme names within 40 characters.";
  if (themes.some((theme) => Math.max(theme.setting.length, theme.energy.length) > 120)) {
    return "Keep theme details within 120 characters.";
  }
  if (draft.negativeTags.trim().length > 1000) return "Keep excluded styles within 1000 characters.";
  for (const value of [draft.styleWeight, draft.weirdness, draft.variety]) {
    if (!Number.isFinite(value) || value < 0 || value > 100) return "Percentages must be 0-100.";
  }
  if (
    draft.durationSec !== 0 &&
    (!Number.isInteger(draft.durationSec) || draft.durationSec < 60 || draft.durationSec > 360)
  ) {
    return "Song length must be 60-360 seconds, or 0 to let Suno decide.";
  }
  return null;
}
