/**
 * Publication metadata for the manual YouTube upload (ported from
 * `camxora_python/shared/lib/youtube_direct.py`).
 *
 * Everything here is pure: the caller passes the profile's `youtube_config`
 * and the merged-file path, and gets the exact snippet/status YouTube and the
 * platform publish job receive. No token, email or cookie ever enters this
 * module.
 */
import path from "node:path";

export const CATEGORY_MUSIC = "10";
export const MAX_TITLE_CHARS = 100;
export const MAX_DESCRIPTION_CHARS = 5000;
export const MAX_TAG_CHARS = 60;
export const MAX_TAGS_TOTAL_CHARS = 500;

export type YoutubeVisibility = "private" | "unlisted" | "public" | "scheduled";

const VISIBILITIES: ReadonlySet<string> = new Set<YoutubeVisibility>([
  "private",
  "unlisted",
  "public",
  "scheduled",
]);

/**
 * YouTube rejects the whole upload when a keyword is invalid: tags may not
 * contain angle brackets, must be non-empty, and the list is capped at 500
 * characters in total.
 */
export function sanitizeTags(raw: unknown): string[] {
  let candidates: string[];
  if (typeof raw === "string") {
    candidates = raw.split(",");
  } else if (Array.isArray(raw)) {
    candidates = raw.map((item) => String(item));
  } else {
    candidates = [];
  }

  const tags: string[] = [];
  const seen = new Set<string>();
  let total = 0;
  for (const candidate of candidates) {
    let text = String(candidate)
      .replace(/[<>]/g, "")
      .split(/\s+/)
      .filter(Boolean)
      .join(" ")
      .trim();
    if (!text) continue;
    if (text.length > MAX_TAG_CHARS) text = text.slice(0, MAX_TAG_CHARS).trimEnd();
    const key = text.toLowerCase();
    if (seen.has(key)) continue;
    if (total + text.length + 1 > MAX_TAGS_TOTAL_CHARS) break;
    seen.add(key);
    tags.push(text);
    total += text.length + 1;
  }
  return tags;
}

/** `2026-11-19_Night Shift` → `Night Shift`; a bare file name falls back to its stem. */
export function albumFromPath(videoPath: string): string {
  const parent = path.basename(path.dirname(String(videoPath ?? "")));
  const stem = parent.includes("_") ? parent.slice(parent.indexOf("_") + 1) : parent;
  const cleaned = stem.replace(/[-_]/g, " ").trim();
  return cleaned || path.basename(String(videoPath ?? ""), path.extname(String(videoPath ?? "")));
}

export interface TemplateTokens {
  album: string;
  channel: string;
  theme?: string;
  length?: string;
  year?: string;
}

function replaceTokens(template: string, values: TemplateTokens): string {
  const replacements: Array<[string, string]> = [
    ["{title}", values.album],
    ["{album}", values.album],
    ["{channel}", values.channel],
    // Runs without a channel brief have no theme; the album still tells them apart.
    ["{theme}", values.theme || values.album],
    ["{length}", values.length ?? ""],
    ["{year}", values.year ?? ""],
  ];
  let text = template;
  // "{theme} Car Music" with the theme "Muscle Car" must not read "Muscle Car Car Music".
  const lastWord = String(values.theme || values.album).trim().split(/\s+/).at(-1) ?? "";
  if (lastWord) {
    text = text.replace(/\{theme\}(\s+)([\p{L}\p{N}]+)/gu, (match, _space: string, next: string) =>
      next.toLowerCase() === lastWord.toLowerCase() ? "{theme}" : match,
    );
  }
  for (const [token, value] of replacements) text = text.split(token).join(value);
  return text;
}

/** Title tokens on one line, whitespace collapsed. */
export function renderTemplate(
  template: string | null | undefined,
  values: TemplateTokens,
): string {
  const text = replaceTokens(String(template ?? "").trim() || "{title}", values);
  return text.split(/\s+/).filter(Boolean).join(" ");
}

/** Description tokens with the author's line breaks kept. */
export function renderDescription(
  template: string | null | undefined,
  values: TemplateTokens,
): string {
  return replaceTokens(String(template ?? "").trim() || "{title}", values)
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.replace(/[^\S\n]+/g, " ").trim())
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

/** `1 Hour`, `2 Hours` near a whole hour, otherwise `38 Min` / `1h 17m`. */
export function formatMixLength(totalSec: number): string {
  if (!Number.isFinite(totalSec) || totalSec < 60) return "";
  const minutes = Math.round(totalSec / 60);
  const hours = Math.round(minutes / 60);
  if (hours >= 1 && Math.abs(minutes - hours * 60) <= 3) {
    return hours === 1 ? "1 Hour" : `${hours} Hours`;
  }
  if (minutes < 60) return `${minutes} Min`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function timestamp(totalSec: number, withHours: boolean): string {
  const value = Math.floor(totalSec);
  const pad = (part: number) => String(part).padStart(2, "0");
  const rest = `${pad(Math.floor((value % 3600) / 60))}:${pad(value % 60)}`;
  return withHours ? `${Math.floor(value / 3600)}:${rest}` : rest;
}

export interface UploadTrack {
  title: string;
  startSec: number;
  durationSec: number;
}

/**
 * YouTube shows chapters only when the list starts at 00:00, has at least three
 * entries and each lasts ten seconds; otherwise the list is left out.
 */
export function chapterLines(tracks: UploadTrack[]): string[] {
  if (tracks.length < 3 || tracks[0].startSec !== 0) return [];
  if (tracks.some((track) => track.durationSec < 10)) return [];
  const last = tracks[tracks.length - 1];
  const withHours = last.startSec >= 3600;
  return tracks.map(
    (track) => `${timestamp(track.startSec, withHours)} ${track.title.replace(/[<>]/g, "").trim()}`,
  );
}

/** One title template per line. */
export function titleTemplates(raw: unknown): string[] {
  return String(raw ?? "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function titleKey(title: string): string {
  return title.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
}

/**
 * Rotate through the templates and prefer a title this channel has not used.
 * The start depends only on the channel's history, so the confirmation dialog
 * and the upload pick the same one.
 */
export function chooseTitle(
  raw: unknown,
  values: TemplateTokens,
  usedTitles: string[] = [],
): { title: string; repeated: boolean } {
  const templates = titleTemplates(raw);
  const list = templates.length ? templates : ["{title}"];
  const used = new Set(usedTitles.map(titleKey));
  const start = usedTitles.length % list.length;
  const rendered = list.map((_, offset) =>
    renderTemplate(list[(start + offset) % list.length], values)
      .replace(/[<>]/g, "")
      .slice(0, MAX_TITLE_CHARS)
      .trim(),
  );
  const fresh = rendered.find((title) => title && !used.has(titleKey(title)));
  if (fresh) return { title: fresh, repeated: false };
  const title = rendered.find(Boolean) ?? "";
  return { title, repeated: Boolean(title) };
}

/**
 * `publish_at` is either a full ISO timestamp (passed through) or a local
 * `HH:MM` that schedules the next occurrence in UTC. Anything else is ignored,
 * so a bad setting never silently publishes immediately.
 */
export function nextPublishAt(raw: unknown, now: Date = new Date()): string | null {
  const text = String(raw ?? "").trim();
  if (!text) return null;
  if (text.includes("T")) return text;
  const match = /^(\d{1,2}):(\d{2})$/.exec(text);
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) return null;
  const target = new Date(now.getTime());
  target.setHours(hour, minute, 0, 0);
  if (target.getTime() <= now.getTime()) target.setDate(target.getDate() + 1);
  return target.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export interface YoutubeProfileInput {
  id: string;
  name: string;
  youtubeConfig?: Record<string, unknown> | null;
}

export interface PublicationMetadata {
  title: string;
  description: string;
  tags: string[];
  visibility: YoutubeVisibility;
  publishAt: string | null;
  category: string;
  madeForKids: boolean;
  containsSyntheticMedia: boolean;
  playlistId: string;
  thumbnailPath: string | null;
  warnings: string[];
}

function configOf(profile: YoutubeProfileInput): Record<string, unknown> {
  const config = profile.youtubeConfig;
  return config && typeof config === "object" ? config : {};
}

function boolOf(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  if (typeof value === "string") return ["1", "true", "yes", "on"].includes(value.trim().toLowerCase());
  return false;
}

/** Publication settings from Settings → Publication, rendered for one file. */
export function buildMetadata(input: {
  profile: YoutubeProfileInput;
  videoPath: string;
  thumbnailPath?: string | null;
  now?: Date;
  /** Channel theme this run was generated with. */
  theme?: string | null;
  tracks?: UploadTrack[];
  /** Titles already published on this channel, newest first. */
  usedTitles?: string[];
}): PublicationMetadata {
  const config = configOf(input.profile);
  const album = albumFromPath(input.videoPath);
  const channel = String(input.profile.name ?? "").trim();

  const tracks = input.tracks ?? [];
  const values: TemplateTokens = {
    album,
    channel,
    theme: String(input.theme ?? "").trim(),
    length: formatMixLength(tracks.reduce((total, track) => total + track.durationSec, 0)),
    year: String((input.now ?? new Date()).getFullYear()),
  };

  const chosen = chooseTitle(config.title_template, values, input.usedTitles);
  const title = chosen.title || album.slice(0, MAX_TITLE_CHARS);

  // The channel description is the default when no template was written.
  let description = renderDescription(
    String(config.description_template ?? "").trim() || String(config.description ?? ""),
    values,
  );
  const chapters = chapterLines(tracks);
  if (chapters.length) {
    const block = `Tracklist:\n${chapters.join("\n")}`;
    const combined = description ? `${description}\n\n${block}` : block;
    // Half a chapter list is worse than none.
    if (combined.length <= MAX_DESCRIPTION_CHARS) description = combined;
  }
  description = description.slice(0, MAX_DESCRIPTION_CHARS);

  // Camxora music is generated with Suno, so disclosure is on until turned off.
  const disclosed = config.ai_use === undefined || config.ai_use === null || boolOf(config.ai_use);
  const warnings: string[] = [];
  if (chosen.repeated) {
    warnings.push(
      "This title was already used on this channel. Add another title template, or use {theme} or {album}.",
    );
  }
  if (!disclosed) {
    warnings.push(
      "AI disclosure is off. YouTube asks creators to disclose AI-made music that is the main focus of a video.",
    );
  }

  const configured = String(config.visibility ?? "private").trim().toLowerCase();
  const visibility: YoutubeVisibility = VISIBILITIES.has(configured)
    ? (configured as YoutubeVisibility)
    : "private";

  return {
    title: title || path.basename(input.videoPath, path.extname(input.videoPath)).slice(0, MAX_TITLE_CHARS),
    description,
    tags: sanitizeTags([...sanitizeTags(config.tags), ...sanitizeTags(config.keywords)]),
    visibility,
    publishAt: visibility === "scheduled" ? nextPublishAt(config.publish_at, input.now) : null,
    category: String(config.category ?? CATEGORY_MUSIC).trim() || CATEGORY_MUSIC,
    madeForKids: boolOf(config.made_for_kids),
    containsSyntheticMedia: disclosed,
    playlistId: String(config.playlist ?? "").trim(),
    thumbnailPath: input.thumbnailPath ?? null,
    warnings,
  };
}

/** A scheduled video is uploaded private with `publishAt`, as Studio shows it. */
export function youtubeStatusBody(metadata: PublicationMetadata): Record<string, unknown> {
  const scheduled = metadata.visibility === "scheduled" && Boolean(metadata.publishAt);
  const status: Record<string, unknown> = {
    privacyStatus: scheduled ? "private" : metadata.visibility,
    selfDeclaredMadeForKids: metadata.madeForKids,
    containsSyntheticMedia: metadata.containsSyntheticMedia,
  };
  if (scheduled) status.publishAt = metadata.publishAt;
  return status;
}

/** The `videos.insert` body YouTube receives with the resumable session. */
export function youtubeInsertBody(metadata: PublicationMetadata): Record<string, unknown> {
  return {
    snippet: {
      title: metadata.title,
      description: metadata.description,
      tags: metadata.tags,
      categoryId: metadata.category || CATEGORY_MUSIC,
    },
    status: youtubeStatusBody(metadata),
  };
}

export interface PublishJobPayload {
  profile_id: string;
  platform: "youtube";
  batch_id: string | null;
  role: string;
  title: string;
  description: string | null;
  tags: string[];
  privacy_status: string;
  publish_at: string | null;
  made_for_kids: boolean;
  contains_synthetic_media: boolean;
  file_name: string;
  file_size_bytes: number | null;
  file_path: string;
  thumbnail_path: string | null;
}

/** `POST /publish/jobs` body; mirrors `CreatePublishJobRequest`. */
export function buildPublishJobPayload(input: {
  profileId: string;
  batchId: string | null;
  role: string;
  metadata: PublicationMetadata;
  filePath: string;
  fileSizeBytes?: number | null;
}): PublishJobPayload {
  const metadata = input.metadata;
  return {
    profile_id: input.profileId,
    platform: "youtube",
    batch_id: input.batchId ? input.batchId.trim() || null : null,
    role: (String(input.role ?? "").trim().toUpperCase() || "OK"),
    title: metadata.title,
    description: metadata.description || null,
    tags: metadata.tags,
    privacy_status: metadata.visibility,
    publish_at: metadata.publishAt,
    made_for_kids: metadata.madeForKids,
    contains_synthetic_media: metadata.containsSyntheticMedia,
    file_name: path.basename(input.filePath),
    file_size_bytes: input.fileSizeBytes ?? null,
    file_path: input.filePath,
    thumbnail_path: metadata.thumbnailPath,
  };
}

export function videoUrl(videoId: string): string {
  return `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`;
}

/** Studio-ish label used in the confirmation dialog. */
export function visibilityLabel(metadata: PublicationMetadata): string {
  if (metadata.visibility === "scheduled") {
    return metadata.publishAt
      ? `Scheduled · ${metadata.publishAt}`
      : "Scheduled (no time set — uploads private)";
  }
  return metadata.visibility.charAt(0).toUpperCase() + metadata.visibility.slice(1);
}
