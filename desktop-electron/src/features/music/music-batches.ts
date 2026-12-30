import { apiRequest, errorMessage } from "../../lib/api";
import {
  inclusiveDateList,
  manualChannelFolder,
  planManualRunDirectories,
  simpleModeWasIgnored,
  uniqueRunLabel,
  type CreateBatchesOutcome,
} from "./music-format";
import {
  DEFAULT_MUSIC_SETTINGS,
  imageSourceMode,
  manualOutputBase,
  type MusicSettings,
} from "./music-settings";
import type {
  BatchCreatePayload,
  BatchCreateResponse,
  ChannelProfile,
  SettingsRecord,
} from "./music-types";

/** Everything one run needs; `primary[n]` is paired with `secondary[n]`. */
export interface BatchPlanInput {
  primary: ChannelProfile[];
  secondary: ChannelProfile[];
  descriptionId: string;
  structureId: string;
  songCount: number;
  simpleMode: boolean;
  settings: MusicSettings;
  accountSettings: SettingsRecord | undefined;
  fromDate: string;
  toDate: string;
}

export interface BatchSlot {
  date: string;
  okName: string;
  altName: string;
  okRunDir: string;
  altRunDir: string;
  payload: BatchCreatePayload;
  /** Gives the run folder name back when the batch was not created. */
  release: () => void;
}

export interface SubmitOutcome extends CreateBatchesOutcome {
  simpleIgnored: number;
}

/**
 * Run folder names handed out since launch, per channel folder.
 *
 * Sessions submit at the same time, so a folder listing alone cannot tell that
 * another session already took a name whose folder is not on disk yet.
 */
const reservedLabels = new Map<string, Set<string>>();

function channelFolder(profile: ChannelProfile): string {
  return String(profile.folder_name || profile.name || "").trim();
}

function reserveLabel(folders: string[], label: string): () => void {
  const key = label.toLowerCase();
  const sets = folders.map((folder) => {
    const set = reservedLabels.get(folder) ?? new Set<string>();
    reservedLabels.set(folder, set);
    set.add(key);
    return set;
  });
  return () => sets.forEach((set) => set.delete(key));
}

export async function planBatchSlots(input: BatchPlanInput): Promise<BatchSlot[]> {
  const { primary, secondary, settings, simpleMode } = input;
  const baseDir = manualOutputBase(input.accountSettings);
  const manual = imageSourceMode(input.accountSettings) === "manual" && Boolean(baseDir);

  // Manual mode names the run folder on this machine, so collisions have to be
  // resolved here: list each channel folder once, then hand out _02/_03.
  const existingByFolder = new Map<string, string[]>();
  if (manual) {
    const folders = new Set([...primary, ...secondary].map(channelFolder).filter(Boolean));
    for (const folder of folders) {
      const listing = window.camxora.files.listDirs
        ? await window.camxora.files.listDirs(manualChannelFolder(baseDir, folder))
        : null;
      existingByFolder.set(folder, listing?.ok ? listing.data : []);
    }
  }

  // No await below: picking and reserving names must not interleave with
  // another session doing the same.
  const slots: BatchSlot[] = [];
  for (const date of inclusiveDateList(input.fromDate, input.toDate)) {
    primary.forEach((okProfile, index) => {
      const altProfile = secondary[index];
      if (!altProfile) return;
      const okFolder = channelFolder(okProfile);
      const altFolder = channelFolder(altProfile);
      let planned = { okRunDir: "", altRunDir: "" };
      let release = () => {};
      if (manual) {
        const runLabel = uniqueRunLabel(
          date,
          [okFolder, altFolder].flatMap((folder) => [
            ...(existingByFolder.get(folder) ?? []),
            ...(reservedLabels.get(folder) ?? []),
          ]),
        );
        release = reserveLabel([okFolder, altFolder], runLabel);
        planned = planManualRunDirectories({
          baseDir,
          okProfileFolder: okFolder,
          altProfileFolder: altFolder,
          runLabel,
        });
      }
      slots.push({
        date,
        okName: okProfile.name,
        altName: altProfile.name,
        okRunDir: planned.okRunDir,
        altRunDir: planned.altRunDir,
        release,
        payload: {
          ok_profile_id: okProfile.id,
          alt_profile_id: altProfile.id,
          description_id: input.descriptionId || null,
          // Simple mode: Suno picks the section layout, and only the
          // description + song count shape the request.
          structure_id: simpleMode ? null : input.structureId || null,
          mood_id: null,
          structure_mode: simpleMode ? "suno" : "template",
          use_original_custom_mode: simpleMode ? false : settings.useOriginalCustomMode,
          shuffle_structure: simpleMode ? false : settings.shuffleStructure,
          shuffle_mood: simpleMode ? false : settings.shuffleMood,
          auto_gen_image: settings.autoGenImage,
          auto_gsuno: settings.autoGSuno,
          auto_video_after_suno: settings.autoVideoAfterSuno,
          auto_merge_after_video: settings.autoMergeAfterVideo,
          auto_merge_reel_after_video: settings.autoMergeReelAfterVideo,
          auto_reel_after_video: settings.autoReelAfterVideo,
          auto_upload_youtube: false,
          song_count: input.songCount,
          language: simpleMode ? DEFAULT_MUSIC_SETTINGS.language : settings.language,
          secondary_language: simpleMode ? null : settings.secondaryLanguage || null,
          creativity_level: simpleMode ? DEFAULT_MUSIC_SETTINGS.creativity : settings.creativity,
          pairing_mode: "match_key",
          from_date: date,
          to_date: date,
          ok_run_dir: planned.okRunDir || null,
          alt_run_dir: planned.altRunDir || null,
        },
      });
    });
  }
  return slots;
}

export async function submitBatchSlots(
  slots: BatchSlot[],
  options: {
    dayCount: number;
    pairCount: number;
    simpleMode: boolean;
    onCreated: (slot: BatchSlot, response: BatchCreateResponse) => void;
    onFolderError: (message: string) => void;
    /** Checked before each request; false stops the rest of the run. */
    shouldContinue?: () => boolean;
  },
): Promise<SubmitOutcome> {
  const outcome: SubmitOutcome = {
    planned: slots.length,
    dayCount: options.dayCount,
    pairCount: options.pairCount,
    created: [],
    failed: [],
    simpleIgnored: 0,
  };
  for (const slot of slots) {
    if (options.shouldContinue && !options.shouldContinue()) {
      slot.release();
      continue;
    }
    const label = { date: slot.date, okName: slot.okName, altName: slot.altName };
    let response: BatchCreateResponse;
    try {
      response = await apiRequest<BatchCreateResponse>({
        method: "POST",
        path: "/batches",
        body: slot.payload,
      });
    } catch (cause) {
      slot.release();
      outcome.failed.push({ ...label, message: errorMessage(cause) });
      continue;
    }
    // The server echoes the persisted mode. A build without the Simple-mode
    // backend drops the field (Pydantic ignores unknown request fields), so
    // the batch silently runs the template pipeline. Say so instead of
    // letting local titles, lyrics and moods appear unexplained.
    if (simpleModeWasIgnored(options.simpleMode, response)) outcome.simpleIgnored += 1;
    outcome.created.push(label);
    options.onCreated(slot, response);
    for (const dir of [
      response.ok_run_dir || slot.okRunDir,
      response.alt_run_dir || slot.altRunDir,
    ]) {
      if (!dir) continue;
      const result = await window.camxora.files
        .ensureDir(dir)
        .catch((cause: unknown) => ({ ok: false as const, error: { message: errorMessage(cause) } }));
      if (!result.ok) options.onFolderError(`Unable to create ${dir}. ${result.error.message}`);
    }
  }
  return outcome;
}

export function simpleModeIgnoredMessage(count: number): string {
  return (
    `The server did not apply Simple mode for ${count === 1 ? "this batch" : `${count} batches`}: ` +
    "it runs an older build, so titles, lyrics and moods will be generated locally. " +
    "Update the API before generating again."
  );
}
