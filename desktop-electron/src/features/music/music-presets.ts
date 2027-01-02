import { SONG_COUNT_MAX, SONG_COUNT_MIN, clamp } from "./music-settings";
import type { ChannelProfile, PromptOption, SettingsRecord } from "./music-types";

/** `/settings` keys. Presets follow the account, like the saved pairing. */
export const MUSIC_PRESETS_KEY = "musicPresets";
export const ACTIVE_MUSIC_PRESET_KEY = "activeMusicPresetId";

export const PRESET_NAME_MAX = 60;
/** Keeps the stored list far below the server's 64 KB limit per setting. */
export const PRESET_LIMIT = 30;

/** The id is what runs; the name finds the item again when the id is gone. */
export interface PresetRef {
  id: string;
  name: string;
}

/** One saved music session: channel pairs, description recipe, songs per batch. */
export interface MusicPreset {
  id: string;
  name: string;
  /** `primary[n]` is paired with `secondary[n]`. */
  primary: PresetRef[];
  secondary: PresetRef[];
  description: PresetRef;
  songCount: number;
}

export interface ResolvedPreset {
  primary: ChannelProfile[];
  secondary: ChannelProfile[];
  description: PromptOption | null;
  songCount: number;
  /** What the account no longer has. A session only runs when this is empty. */
  missing: string[];
}

export interface PresetSelection {
  primaryIds: string[];
  secondaryIds: string[];
  descriptionId: string;
  songCount: number;
}

/** "BASS DRIVE", "Bass Drive" and "BassDrive" are the same channel. */
function nameKey(value: string): string {
  return value.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
}

function findRef<T extends { id: string; name: string }>(ref: PresetRef, items: T[]): T | null {
  const byId = ref.id ? items.find((item) => item.id === ref.id) : undefined;
  if (byId) return byId;
  const key = nameKey(ref.name);
  return (key && items.find((item) => nameKey(item.name) === key)) || null;
}

/**
 * Descriptions are often saved with a subtitle: "Bass Recipe C - Long Build".
 * The short name finds one as long as only one description starts with it.
 */
function findDescription(ref: PresetRef, items: PromptOption[]): PromptOption | null {
  const found = findRef(ref, items);
  const key = nameKey(ref.name);
  if (found || !key) return found;
  const titled = items.filter((item) => nameKey(item.name.split(/\s[-–—:|]\s/u)[0]) === key);
  return titled.length === 1 ? titled[0] : null;
}

function readRef(value: unknown): PresetRef | null {
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  const id = typeof record.id === "string" ? record.id.trim() : "";
  const name = typeof record.name === "string" ? record.name.trim() : "";
  return id || name ? { id, name } : null;
}

function readPreset(value: unknown): MusicPreset | null {
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  const id = typeof record.id === "string" ? record.id.trim() : "";
  const name = typeof record.name === "string" ? record.name.trim() : "";
  if (!id || !name || !Array.isArray(record.primary) || !Array.isArray(record.secondary)) {
    return null;
  }
  const primary = record.primary.map(readRef);
  const secondary = record.secondary.map(readRef);
  // Dropping one bad entry would shift every later pair onto the wrong channel.
  if (primary.includes(null) || secondary.includes(null)) return null;
  if (primary.length === 0 || primary.length !== secondary.length) return null;
  const count = Number(record.songCount);
  if (!Number.isFinite(count)) return null;
  return {
    id,
    name,
    primary: primary as PresetRef[],
    secondary: secondary as PresetRef[],
    description: readRef(record.description) ?? { id: "", name: "" },
    songCount: clamp(Math.trunc(count), SONG_COUNT_MIN, SONG_COUNT_MAX),
  };
}

/** `null` means presets were never saved; an empty list means all were deleted. */
export function readMusicPresets(
  settings: SettingsRecord | null | undefined,
): MusicPreset[] | null {
  let value: unknown = settings?.[MUSIC_PRESETS_KEY];
  if (typeof value === "string") {
    try {
      value = JSON.parse(value);
    } catch {
      return null;
    }
  }
  if (!Array.isArray(value)) return null;
  return value.map(readPreset).filter((preset): preset is MusicPreset => preset !== null);
}

const STARTERS = [
  {
    id: "starter-session-1",
    name: "Session 1",
    pairs: [["Bass Drive", "Bass Reactor"]],
    description: "Bass Recipe C",
    songCount: 20,
  },
  {
    id: "starter-session-2",
    name: "Session 2",
    pairs: [
      ["Bass Gravity", "Bass Ignition"],
      ["Bass Prime", "Bass Vortex"],
      ["Thunder Bass", "Beattok Remixes"],
    ],
    description: "EDM / Workout Gym",
    songCount: 10,
  },
];

/**
 * First presets, offered once to the account that owns these channels.
 *
 * Any other account lacks the channels and starts with an empty list.
 */
export function starterPresets(
  profiles: ChannelProfile[],
  descriptions: PromptOption[],
): MusicPreset[] {
  const refTo = <T extends PresetRef>(name: string, items: T[]): PresetRef => {
    const found = findRef({ id: "", name }, items);
    return found ? { id: found.id, name: found.name } : { id: "", name };
  };
  const descriptionTo = (name: string): PresetRef => {
    const found = findDescription({ id: "", name }, descriptions);
    return found ? { id: found.id, name: found.name } : { id: "", name };
  };
  return STARTERS.map((starter) => ({
    id: starter.id,
    name: starter.name,
    primary: starter.pairs.map(([name]) => refTo(name, profiles)),
    secondary: starter.pairs.map(([, name]) => refTo(name, profiles)),
    description: descriptionTo(starter.description),
    songCount: starter.songCount,
  })).filter((preset) => [...preset.primary, ...preset.secondary].every((ref) => ref.id));
}

export function resolvePreset(
  preset: MusicPreset,
  profiles: ChannelProfile[],
  descriptions: PromptOption[],
): ResolvedPreset {
  const missing: string[] = [];
  const primary: ChannelProfile[] = [];
  const secondary: ChannelProfile[] = [];
  const channel = (ref: PresetRef) => {
    const profile = findRef(ref, profiles);
    if (!profile) missing.push(`channel "${ref.name || ref.id}"`);
    return profile;
  };
  preset.primary.forEach((ref, index) => {
    const ok = channel(ref);
    const alt = channel(preset.secondary[index]);
    // Half a pair is dropped whole, so the other pairs keep their partner.
    if (!ok || !alt) return;
    primary.push(ok);
    secondary.push(alt);
  });
  const description = findDescription(preset.description, descriptions);
  if (!description) {
    missing.push(`description "${preset.description.name || preset.description.id || "none"}"`);
  }
  return { primary, secondary, description, songCount: preset.songCount, missing };
}

export function buildPreset(
  id: string,
  name: string,
  selection: { primary: ChannelProfile[]; secondary: ChannelProfile[]; description: PromptOption; songCount: number },
): MusicPreset {
  const ref = (item: PresetRef): PresetRef => ({ id: item.id, name: item.name });
  return {
    id,
    name: name.trim().slice(0, PRESET_NAME_MAX),
    primary: selection.primary.map(ref),
    secondary: selection.secondary.map(ref),
    description: ref(selection.description),
    songCount: selection.songCount,
  };
}

export function presetNameError(name: string, presets: MusicPreset[], ownId = ""): string {
  const trimmed = name.trim();
  if (!trimmed) return "Enter a name.";
  const taken = presets.some(
    (preset) => preset.id !== ownId && preset.name.toLowerCase() === trimmed.toLowerCase(),
  );
  return taken ? "Another session already uses this name." : "";
}

export function nextPresetName(presets: MusicPreset[]): string {
  let index = presets.length + 1;
  while (presetNameError(`Session ${index}`, presets)) index += 1;
  return `Session ${index}`;
}

/** True when the page no longer shows what the preset holds. */
export function presetIsModified(resolved: ResolvedPreset, current: PresetSelection): boolean {
  const ids = (profiles: ChannelProfile[]) => profiles.map((profile) => profile.id).join("|");
  return (
    ids(resolved.primary) !== current.primaryIds.join("|") ||
    ids(resolved.secondary) !== current.secondaryIds.join("|") ||
    (resolved.description?.id ?? "") !== current.descriptionId ||
    resolved.songCount !== current.songCount
  );
}
