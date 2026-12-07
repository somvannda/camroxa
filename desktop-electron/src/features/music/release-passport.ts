/**
 * Release Passport wire types and defaults for the Music workspace.
 *
 * The server is the source of truth for the tier; this module only carries the
 * evidence the editor submits and the passport it renders back.
 */

export type ContributionRole =
  | "lyrics"
  | "composition"
  | "vocals"
  | "instrumentation"
  | "production"
  | "artwork"
  | "video";

export type ContributionValue = "human" | "ai" | "ai_assisted" | "none" | "unknown";

export type AiTier = "none" | "partly" | "fully" | "unknown";

export type ModelUse = {
  provider: string;
  model?: string | null;
  role?: ContributionRole | null;
  licensed?: boolean | null;
};

export type PassportWarning = {
  code: string;
  severity: "info" | "warning" | "critical";
  message: string;
  action?: string | null;
};

export type PlatformVerdict = {
  id: string;
  label: string;
  distribution: string;
  royalties: string;
  discovery: string;
  requires_disclosure: boolean;
  notes: string[];
};

export type ReleasePassport = {
  schema: string;
  generated_at: string;
  asset: { id: string; title: string | null; artist: string | null; isrc: string | null };
  tier: AiTier;
  tier_label: string;
  confidence: string;
  rationale: string[];
  contributions: Record<string, ContributionValue>;
  assumed_roles: string[];
  models: ModelUse[];
  platforms: PlatformVerdict[];
  warnings: PassportWarning[];
  checklist: Array<{ id: string; label: string; done: boolean; detail?: string | null }>;
};

export type ProvenanceRow = {
  song_id: string;
  title: string | null;
  artist: string | null;
  isrc: string | null;
  contributions: Partial<Record<ContributionRole, ContributionValue>>;
  models: ModelUse[];
  originality: Record<string, number | null>;
  declared_tier: AiTier | null;
  tier: AiTier;
  passport_generated_at: string | null;
  created_at: string;
  updated_at: string;
};

export type DistributorDeclaration = {
  contains_ai: string;
  youtube_tier: AiTier;
  distrokid_audio: string;
  distrokid_lyrics_ai: boolean | null;
  distrokid_music_ai: boolean | null;
  artist_is_ai_persona: boolean | null;
  tidal_delivery: string;
  notes: string[];
};

export const CONTRIBUTION_ROLES: Array<{
  key: ContributionRole;
  label: string;
  hint: string;
}> = [
  { key: "lyrics", label: "Lyrics", hint: "Who wrote the words" },
  { key: "composition", label: "Composition", hint: "Melody and song structure" },
  { key: "vocals", label: "Vocals", hint: "Lead and backing voice" },
  { key: "instrumentation", label: "Instrumentation", hint: "Instruments and beats" },
  { key: "production", label: "Production", hint: "Mix, master, pitch correction" },
  { key: "artwork", label: "Artwork", hint: "Cover and thumbnail" },
  { key: "video", label: "Video", hint: "Visualizer and footage" },
];

export const CONTRIBUTION_VALUES: Array<{ value: ContributionValue; label: string }> = [
  { value: "human", label: "Human" },
  { value: "ai", label: "AI" },
  { value: "ai_assisted", label: "AI-assisted" },
  { value: "none", label: "Not used" },
  { value: "unknown", label: "Unknown" },
];

export const DECLARED_TIERS: Array<{ value: AiTier; label: string }> = [
  { value: "none", label: "No Gen AI" },
  { value: "partly", label: "Partly Gen AI" },
  { value: "fully", label: "Fully Gen AI" },
  { value: "unknown", label: "Not sure" },
];

/**
 * Best guess for a track produced by the pipeline. Users correct anything that
 * is wrong; a human role is what moves a track from Fully to Partly.
 */
export function defaultEvidence(): Record<ContributionRole, ContributionValue> {
  return {
    lyrics: "ai",
    composition: "ai",
    vocals: "ai",
    instrumentation: "ai",
    production: "ai_assisted",
    artwork: "ai",
    video: "ai",
  };
}

export function tierTone(tier: AiTier): "neutral" | "success" | "warning" | "danger" {
  if (tier === "none") return "success";
  if (tier === "partly") return "warning";
  if (tier === "fully") return "danger";
  return "neutral";
}

export function royaltyLabel(value: string): string {
  if (value === "eligible") return "Subscription eligible";
  if (value === "ad_only") return "Ad revenue only";
  if (value === "ineligible") return "No royalties";
  return "Not certified";
}

export function declarationLabel(value: string): string {
  if (value === "all") return "All (Fully Gen AI)";
  if (value === "partly") return "Partly Gen AI";
  if (value === "part") return "Part of the audio";
  if (value === "none") return "None (No Gen AI)";
  return "Unknown";
}

export function booleanLabel(value: boolean | null): string {
  return value === true ? "Yes" : value === false ? "No" : "Unknown";
}
