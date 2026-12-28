import { musicAuthFetch } from "@/lib/auth-fetch";
import type { Track } from "@/components/PlayerProvider";

/** Read side of the public music catalogue, shared with music.camxora.com. */

export type CatalogTrack = {
  id: string;
  title?: string | null;
  artist_name?: string | null;
  user_id?: string | null;
  album_id?: string | null;
  album_name?: string | null;
  cover_url?: string | null;
  duration_seconds?: number | null;
  play_count?: number | null;
  genre?: string | null;
  play_url?: string | null;
  /** Set for a generated song that is not in the published catalogue. */
  task_id?: string | null;
  variant?: string | null;
};

export type CatalogAlbum = {
  id: string;
  album_name: string;
  artist_name?: string | null;
  user_id?: string | null;
  cover_url?: string | null;
  track_count?: number;
  play_count?: number;
  genre?: string | null;
};

export type CatalogGenre = {
  genre: string;
  slug: string;
  album_count: number;
  track_count: number;
};

export type PublicPlaylist = {
  id: string;
  name: string;
  description?: string | null;
  song_count?: number;
  cover_url?: string | null;
  creator_user_id?: string;
  creator_name?: string;
};

export type PublicArtist = {
  user_id: string;
  artist_name: string;
  avatar_url?: string | null;
  playlist_count?: number;
  album_count?: number;
  track_count?: number;
};

export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

export class CatalogError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
    this.name = "CatalogError";
  }
}

async function catalogJson<T>(path: string): Promise<T> {
  const response = await musicAuthFetch(`/api/v3${path}`);
  if (!response.ok) {
    const message =
      response.status === 404
        ? "This page does not exist or is no longer public."
        : response.status === 401
          ? "Sign in to continue."
          : `Could not load music (${response.status}).`;
    throw new CatalogError(message, response.status);
  }
  return (await response.json()) as T;
}

const page = (limit: number, offset: number) => `limit=${limit}&offset=${offset}`;
const id = (value: string) => encodeURIComponent(value);

export const fetchCatalogHome = () =>
  catalogJson<{ recent_tracks: CatalogTrack[]; albums: CatalogAlbum[] }>("/public/streaming/home");
export const fetchAlbums = (limit = 24, offset = 0) =>
  catalogJson<Page<CatalogAlbum>>(`/public/streaming/albums?${page(limit, offset)}`);
export const fetchAlbum = (albumId: string) =>
  catalogJson<CatalogAlbum & { tracks: CatalogTrack[] }>(`/public/streaming/albums/${id(albumId)}`);
export const fetchGenres = () =>
  catalogJson<{ items: CatalogGenre[] }>("/public/streaming/genres");
export const fetchGenre = (slug: string) =>
  catalogJson<CatalogGenre & { albums: CatalogAlbum[]; tracks: CatalogTrack[] }>(
    `/public/streaming/genres/${id(slug)}`
  );
export const fetchPublicPlaylists = (limit = 24, offset = 0) =>
  catalogJson<Page<PublicPlaylist>>(`/web-music/public/playlists?${page(limit, offset)}`);
export const fetchPublicArtists = (limit = 48, offset = 0) =>
  catalogJson<Page<PublicArtist>>(`/web-music/public/artists?${page(limit, offset)}`);
export const fetchPublicArtist = (userId: string) =>
  catalogJson<PublicArtist & { playlists: PublicPlaylist[]; albums: CatalogAlbum[] }>(
    `/web-music/public/artists/${id(userId)}`
  );

type PlaylistItem = {
  id: string;
  task_id: string;
  variant?: string;
  title: string;
  ready?: boolean;
  audio_url?: string;
  image_url?: string | null;
};

/** The API opens a public playlist only for a signed-in listener. */
export async function fetchPlaylist(playlistId: string): Promise<{
  name: string;
  description?: string | null;
  tracks: CatalogTrack[];
}> {
  const [playlist, list] = await Promise.all([
    catalogJson<{ name: string; description?: string | null }>(
      `/web-music/playlists/${id(playlistId)}`
    ),
    catalogJson<{ items: PlaylistItem[] }>(`/web-music/playlists/${id(playlistId)}/items`),
  ]);
  return {
    name: playlist.name,
    description: playlist.description,
    tracks: list.items
      .filter((item) => item.ready && item.audio_url)
      .map((item) => ({
        id: item.id,
        title: item.title,
        cover_url: item.image_url,
        play_url: item.audio_url,
        task_id: item.task_id,
        variant: item.variant,
      })),
  };
}

/** Ask the API for a catalogue track's stream address. Needs a signed-in listener. */
export async function resolveTrackAudio(trackId: string): Promise<string> {
  let payload: { url: string; package_status?: string };
  try {
    payload = await catalogJson(`/public/streaming/tracks/${id(trackId)}/play-url`);
  } catch (cause) {
    if (cause instanceof CatalogError && cause.status === 401) {
      throw new CatalogError("Sign in to listen.", 401);
    }
    if (cause instanceof CatalogError && cause.status === 404) {
      throw new CatalogError("This track is not available.", 404);
    }
    throw cause;
  }
  if (payload.package_status === "ready") {
    // A protected song has no plain address; without a licence it cannot play.
    throw new CatalogError("This track is not ready to play yet.", 409);
  }
  return payload.url;
}

export function toPlayerTrack(track: CatalogTrack): Track {
  return {
    id: track.id,
    title: track.title || "Untitled",
    artist: track.artist_name || "Camxora",
    cover: track.cover_url || "/hero.png",
    duration: Math.max(0, Math.round(Number(track.duration_seconds ?? 0))),
    subject: track.task_id
      ? { type: "suno_task", id: track.task_id, variant: track.variant === "alt" ? "alt" : "ok" }
      : { type: "stream_track", id: track.id },
    fallbackUrl: track.play_url || undefined,
  };
}

export function formatPlays(value?: number | null): string {
  const count = Number(value ?? 0);
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (count >= 1_000) return `${Math.round(count / 1_000)}K`;
  return count > 0 ? String(count) : "New";
}

/** Empty when the length is unknown: never show an invented time. */
export function formatDuration(value?: number | null): string {
  const seconds = Math.round(Number(value ?? 0));
  if (!(seconds > 0)) return "";
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function countLabel(count: number | null | undefined, noun: string): string {
  const value = Number(count ?? 0);
  return `${value.toLocaleString("en-US")} ${noun}${value === 1 ? "" : "s"}`;
}
