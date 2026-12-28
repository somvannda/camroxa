import {
  createLicenseSession,
  sendLicenseHeartbeat,
  type LicenseSession,
} from '@/lib/playback/content-license';
import {
  clearMediaSession,
  setMediaSessionMetadata,
} from '@/lib/playback/media-session';
import {
  assignPlayerSilentHold,
  ensurePlayerSilentHoldPlaying,
  friendlyPlaybackError,
  getSharedAudioContext,
  isAbortLike,
  pausePlayerSilentHold,
  prepareHtmlAudio,
  prepareHtmlVideo,
  primeIosChromeVideoGesture,
  ProtectedAudioGraph,
  releaseHtmlMediaGesture,
  shouldHandleHtmlAudioEvent,
  shouldUseMpegMediaSource,
  unlockMediaPlayback,
} from '@/lib/playback/mpeg-playback';
import { detectPlayer, getPlayBackend, playerUsesNativeVideo } from '@/lib/playback/players';
import type { StreamTrack } from '@/lib/playback/streaming-api';

/** What a listener's licence is asked for. */
export type PlaybackSubject = {
  type: 'stream_track' | 'suno_task';
  id: string;
  variant?: 'ok' | 'alt';
};

export type ProtectedPlayerEvents = {
  onPlaying: (playing: boolean) => void;
  onTime: (seconds: number) => void;
  onEnded: () => void;
  onError: (message: string) => void;
};

/** Apple browsers play protected HLS in a <video>; everything else uses <audio>. */
export function createPlayerMedia(): HTMLMediaElement {
  const native = playerUsesNativeVideo(detectPlayer());
  const media = document.createElement(native ? 'video' : 'audio');
  if (media instanceof HTMLVideoElement) prepareHtmlVideo(media);
  else prepareHtmlAudio(media);
  // The lock screen and iOS only follow an element that is in the page.
  media.setAttribute('aria-hidden', 'true');
  media.style.cssText = 'position:fixed;width:1px;height:1px;opacity:0;pointer-events:none;bottom:0;left:0';
  document.body.append(media);
  return media;
}

/** The element plays the silent file that keeps a click's sound permission. */
export function holdsSilence(media: HTMLMediaElement): boolean {
  return (media.getAttribute('src') || '').includes('camxora-silent-hold.wav');
}

/** Call inside the click: browsers allow sound only from a user gesture. */
export function unlockPlayback(media: HTMLMediaElement): void {
  unlockMediaPlayback(media);
  if (media instanceof HTMLVideoElement) primeIosChromeVideoGesture(media);
}

/** The song plays from a plain address: drop the silent sound that kept the click alive. */
export function releasePlaybackUnlock(): void {
  releaseHtmlMediaGesture();
}

/** A licence for the song, or null when it is not protected (or not available). */
export async function openLicense(subject: PlaybackSubject): Promise<LicenseSession | null> {
  try {
    const session = await createLicenseSession({
      subjectType: subject.type,
      subjectId: subject.id,
      variant: subject.variant,
    });
    return session.ready && session.token ? session : null;
  } catch {
    return null;
  }
}

/**
 * Plays one licensed song at a time through the engines shared with
 * music.camxora.com. It never exposes a plain audio address to the page.
 */
export class ProtectedPlayer {
  private graph: ProtectedAudioGraph | null = null;
  private abort: AbortController | null = null;
  private loadToken = { current: 0 };
  private objectUrl: { current: string | null } = { current: null };
  private playing = { current: false };
  private heartbeat: { current: number | null } = { current: null };
  private muted = false;
  private loaded = false;

  constructor(
    private readonly media: HTMLMediaElement,
    private readonly events: ProtectedPlayerEvents,
  ) {}

  /** True once sound has started; before that, pause means cancel. */
  get started(): boolean {
    return this.loaded;
  }

  async play(session: LicenseSession, track: StreamTrack): Promise<void> {
    this.stop();
    const token = ++this.loadToken.current;
    const abort = new AbortController();
    this.abort = abort;
    const playerId = detectPlayer();
    const backend = getPlayBackend(playerId);
    if (
      !backend.usesNativeVideo &&
      !shouldUseMpegMediaSource() &&
      this.media instanceof HTMLAudioElement
    ) {
      assignPlayerSilentHold(this.media);
    } else {
      this.media.loop = false;
    }
    setMediaSessionMetadata({
      title: track.title,
      artist: track.artist_name,
      album: track.album_name,
      coverUrl: track.cover_url,
    });
    try {
      await backend.play({
        playerId: backend.id,
        media: this.media,
        session,
        track,
        token,
        loadToken: this.loadToken,
        objectUrlRef: this.objectUrl,
        signal: abort.signal,
        volume: 1,
        muted: this.muted,
        catalogDuration: track.duration_seconds ?? 0,
        ensureGraph: () => this.ensureGraph(),
        setPlaying: (value) => {
          if (token === this.loadToken.current) this.report(value);
        },
        setError: (message) => {
          if (message && token === this.loadToken.current) this.events.onError(message);
        },
        playingRef: this.playing,
        heartbeatRef: this.heartbeat,
        ramCacheKey: `${session.subject_type}:${session.subject_id}:${session.variant}`,
        startPositionHeartbeat: (position) => this.startHeartbeat(session, position),
        startMediaSessionTick: () => undefined,
        syncNowPlayingFromRefs: () => undefined,
      });
    } catch (cause) {
      if (token !== this.loadToken.current || abort.signal.aborted) return;
      this.report(false);
      if (!isAbortLike(cause)) this.events.onError(friendlyPlaybackError(cause));
    }
  }

  pause(): void {
    if (this.graph?.hasBuffer) {
      this.graph.pause();
      if (this.media instanceof HTMLAudioElement) pausePlayerSilentHold(this.media);
    } else {
      this.media.pause();
    }
    this.report(false);
  }

  async resume(): Promise<void> {
    const token = this.loadToken.current;
    try {
      if (this.graph?.hasBuffer) {
        if (this.media instanceof HTMLAudioElement) ensurePlayerSilentHoldPlaying(this.media);
        await this.graph.resume();
      } else {
        await this.media.play();
      }
      if (token === this.loadToken.current) this.report(true);
    } catch (cause) {
      if (token !== this.loadToken.current) return;
      this.report(false);
      if (!isAbortLike(cause)) this.events.onError(friendlyPlaybackError(cause));
    }
  }

  seek(seconds: number): void {
    if (this.graph?.hasBuffer) {
      this.graph.seek(Math.min(seconds, this.graph.decodedLength || seconds));
    } else {
      this.media.currentTime = seconds;
    }
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
    this.graph?.setGain(1, muted);
    if (!this.graph?.hasBuffer) this.media.muted = muted;
  }

  /** Events of the shared element that belong to a protected song. */
  ownsMediaEvents(): boolean {
    return (
      !this.graph?.hasBuffer &&
      !holdsSilence(this.media) &&
      shouldHandleHtmlAudioEvent(this.media)
    );
  }

  stop(): void {
    if (this.loaded) this.media.pause();
    this.loadToken.current += 1;
    this.abort?.abort();
    this.abort = null;
    this.graph?.stop();
    if (this.heartbeat.current != null) window.clearInterval(this.heartbeat.current);
    this.heartbeat.current = null;
    if (this.objectUrl.current) URL.revokeObjectURL(this.objectUrl.current);
    this.objectUrl.current = null;
    this.playing.current = false;
    this.loaded = false;
  }

  dispose(): void {
    this.stop();
    releaseHtmlMediaGesture();
    clearMediaSession();
  }

  private report(value: boolean): void {
    this.playing.current = value;
    if (value) this.loaded = true;
    this.events.onPlaying(value);
  }

  private ensureGraph(): ProtectedAudioGraph {
    if (!this.graph) {
      this.graph = new ProtectedAudioGraph(getSharedAudioContext());
      this.graph.onTime = this.events.onTime;
      this.graph.onEnded = () => {
        this.playing.current = false;
        this.events.onEnded();
      };
    }
    return this.graph;
  }

  private startHeartbeat(session: LicenseSession, position: () => number): void {
    if (this.heartbeat.current != null) window.clearInterval(this.heartbeat.current);
    let seq = 1;
    this.heartbeat.current = window.setInterval(
      () => {
        seq += 1;
        void sendLicenseHeartbeat({
          token: session.token,
          positionSeconds: position(),
          seq,
          sessionBind: session.session_bind,
        }).catch(() => undefined);
      },
      12_000 + Math.floor(Math.random() * 4_000),
    );
  }
}
