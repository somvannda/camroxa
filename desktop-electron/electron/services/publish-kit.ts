/**
 * Copy-ready upload text for one merged album: title ideas, a description, tags,
 * thumbnail text and a Suno style prompt for the next run on the same theme.
 *
 * Pure and offline: nothing here calls an AI or spends credits, so a kit is
 * ready the moment a merge finishes.
 */
import type { PublishKitTitle } from "../shared/types";
import {
  MAX_DESCRIPTION_CHARS,
  MAX_TITLE_CHARS,
  chapterLines,
  formatMixLength,
  renderDescription,
  renderTemplate,
  sanitizeTags,
  titleKey,
  titleTemplates,
  type TemplateTokens,
  type UploadTrack,
} from "./youtube-metadata";

export const SUNO_STYLE_MAX_CHARS = 1000;
const MAX_TITLE_IDEAS = 6;

export interface KitTheme {
  name: string;
  setting: string;
  energy: string;
}

export interface KitInput {
  album: string;
  channel: string;
  /** Null when the run had no music brief. */
  theme: KitTheme | null;
  tracks: UploadTrack[];
  youtubeConfig: Record<string, unknown>;
  usedTitles: string[];
  now: Date;
}

export interface KitText {
  titles: PublishKitTitle[];
  description: string;
  tags: string[];
  thumbnailText: string;
  sunoPrompt: string | null;
}

/** Built-in ideas for themed channels; `{lead}` is the channel's main keyword. */
const THEMED_IDEAS = [
  "{lead} 🔊 {theme} Bass Boosted EDM {year}",
  "{lead} 🔊 {theme} Car Music {length} Mix",
  "{theme} Bass Music {year} 🔥 {lead} {length}",
  "{lead} 🔊 {album} | {theme} EDM Mix",
];

const PLAIN_IDEAS = [
  "{album} | {length} Mix {year}",
  "{album} | {channel}",
  "{channel}: {album} {length} Mix",
];

/** First keyword or tag, as the phrase viewers already search for. */
function leadKeyword(config: Record<string, unknown>): string {
  const first = sanitizeTags(config.keywords)[0] ?? sanitizeTags(config.tags)[0] ?? "Bass Boosted";
  return first.toUpperCase();
}

function clean(title: string): string {
  return title
    .replace(/[<>]/g, "")
    .replace(/\s+/g, " ")
    .replace(/\s*[|:]\s*$/, "")
    .trim();
}

export function titleIdeas(input: KitInput, values: TemplateTokens): PublishKitTitle[] {
  const lead = leadKeyword(input.youtubeConfig);
  const used = new Set(input.usedTitles.map(titleKey));
  const seen = new Set<string>();
  const ideas: PublishKitTitle[] = [];
  const sources: Array<{ template: string; own: boolean }> = [
    ...titleTemplates(input.youtubeConfig.title_template).map((template) => ({ template, own: true })),
    ...(input.theme ? THEMED_IDEAS : PLAIN_IDEAS).map((template) => ({ template, own: false })),
  ];
  for (const { template, own } of sources) {
    const text = clean(renderTemplate(template.split("{lead}").join(lead), values));
    const key = titleKey(text);
    if (!text || seen.has(key)) continue;
    // A cut-off idea is not worth copying; the channel's own template is shortened as on upload.
    if (!own && text.length > MAX_TITLE_CHARS) continue;
    seen.add(key);
    ideas.push({ text: text.slice(0, MAX_TITLE_CHARS).trim(), alreadyUsed: used.has(key) });
  }
  // New titles first, otherwise in the order written.
  return ideas
    .sort((left, right) => Number(left.alreadyUsed) - Number(right.alreadyUsed))
    .slice(0, MAX_TITLE_IDEAS);
}

function introLine(input: KitInput, length: string): string {
  if (!input.theme) {
    return `${input.album}${length ? `, a ${length.toLowerCase()} mix` : ""} from ${input.channel}.`;
  }
  const { name, setting, energy } = input.theme;
  const detail = [setting, energy]
    .filter(Boolean)
    .map((part) => `${part.charAt(0).toUpperCase()}${part.slice(1)}.`)
    .join(" ");
  const lead = `${name} bass music from ${input.channel}${length ? `: ${length.toLowerCase()} of bass boosted EDM` : ""}.`;
  return detail ? `${lead} ${detail}` : lead;
}

export function hashtags(tags: string[]): string {
  const words = tags
    .map((tag) => tag.replace(/[^\p{L}\p{N}]+/gu, ""))
    .filter((tag) => tag.length > 1);
  // YouTube shows the first three above the title.
  return [...new Set(words.map((word) => word.toLowerCase()))].slice(0, 3).map((word) => `#${word}`).join(" ");
}

export function kitDescription(input: KitInput, values: TemplateTokens, tags: string[]): string {
  const config = input.youtubeConfig;
  const own = String(config.description_template ?? "").trim() || String(config.description ?? "").trim();
  const chapters = chapterLines(input.tracks);
  const blocks = [
    introLine(input, values.length ?? ""),
    own ? renderDescription(own, values) : "",
    chapters.length ? `Tracklist:\n${chapters.join("\n")}` : "",
    hashtags(tags),
  ].filter(Boolean);
  let text = blocks.join("\n\n");
  if (text.length > MAX_DESCRIPTION_CHARS && chapters.length) {
    // Half a chapter list is worse than none.
    text = blocks.filter((block) => !block.startsWith("Tracklist:")).join("\n\n");
  }
  return text.slice(0, MAX_DESCRIPTION_CHARS);
}

/** Style prompt for Suno's 1,000-character style box; the theme comes first. */
export function sunoStylePrompt(theme: KitTheme): string {
  const scene = [theme.setting, theme.energy].filter(Boolean).join(", ");
  return (
    `Bass-boosted EDM for a ${theme.name.toLowerCase()} mix${scene ? ` (${scene})` : ""}, 140 BPM, minor key. ` +
    "Sub-bass is the loudest part of the mix. " +
    "The intro and every build have no kick and no bass: only a filtered synth riff, a short chopped vocal hook and a rising snare roll. " +
    "One beat of silence, then a massive drop: deep sustained 40 Hz sub-bass, punchy side-chained kick, growling mid-bass and a simple catchy synth lead. " +
    "After each drop, kick and bass cut out completely for 8 bars, then slam back harder. " +
    "Three long drops, each with a new bass pattern. Very loud, clean club master, mono sub."
  ).slice(0, SUNO_STYLE_MAX_CHARS);
}

function thumbnailText(theme: KitTheme | null, album: string): string {
  if (!theme) return album.toUpperCase();
  const name = theme.name.toUpperCase();
  // Same rule as the server's thumbnail_theme_text, so both images and text agree.
  return /BASS|SUBWOOFER/.test(name) ? name : `${name} BASS`;
}

export function buildKitText(input: KitInput): KitText {
  const values: TemplateTokens = {
    album: input.album,
    channel: input.channel,
    theme: input.theme?.name ?? "",
    length: formatMixLength(input.tracks.reduce((total, track) => total + track.durationSec, 0)),
    year: String(input.now.getFullYear()),
  };
  const tags = sanitizeTags([
    ...sanitizeTags(input.youtubeConfig.tags),
    ...sanitizeTags(input.youtubeConfig.keywords),
    ...(input.theme ? [`${input.theme.name} music`, "bass boosted", "car music", "edm remix"] : []),
  ]);
  return {
    titles: titleIdeas(input, values),
    description: kitDescription(input, values, tags),
    tags,
    thumbnailText: thumbnailText(input.theme, input.album),
    sunoPrompt: input.theme ? sunoStylePrompt(input.theme) : null,
  };
}
