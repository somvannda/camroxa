/** The song fields the playback engines read. */
export type StreamTrack = {
  id: string;
  title: string;
  artist_name?: string;
  album_name?: string;
  cover_url?: string | null;
  duration_seconds?: number | null;
};

const AUDIO_PATH =
  /^\/api\/v[13]\/(?:web-music\/play\/[A-Za-z0-9._-]+|web-music\/generations\/[0-9a-fA-F-]+\/stream(?:\/(?:ok|alt))?(?:\?variant=(?:ok|alt))?|web-music\/licenses\/segments\/[A-Za-z0-9._-]+|web-music\/licenses\/play\/[A-Za-z0-9._-]+|web-music\/licenses\/hls\/[A-Za-z0-9._-]+\/index\.m3u8|web-music\/licenses\/hls\/[A-Za-z0-9._-]+\/seg[0-9]+\.ts|web-music\/licenses\/hls-key\/[A-Za-z0-9._-]+|public\/streaming\/tracks\/[0-9a-fA-F-]+\/stream)$/;

/** Only same-origin Camxora audio paths may be handed to a media element. */
export function isTrustedPlayUrl(url: string): boolean {
  const text = String(url || '').trim();
  if (!text || /^(blob:|data:)/i.test(text)) return false;
  if (!/^https?:\/\//i.test(text)) return AUDIO_PATH.test(text);
  try {
    const parsed = new URL(text);
    if (typeof window !== 'undefined' && parsed.origin !== window.location.origin) return false;
    return AUDIO_PATH.test(`${parsed.pathname}${parsed.search}`);
  } catch {
    return false;
  }
}
