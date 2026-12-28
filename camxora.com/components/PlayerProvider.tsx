"use client";

import { resolveTrackAudio } from "@/lib/catalog-api";
import {
  createPlayerMedia,
  holdsSilence,
  openLicense,
  ProtectedPlayer,
  releasePlaybackUnlock,
  unlockPlayback,
  type PlaybackSubject,
} from "@/lib/playback/protected-player";
import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

export type Track = {
  id?: string;
  title: string;
  artist: string;
  cover: string;
  duration: number;
  elapsed?: number;
  audioUrl?: string;
  /** A public song: a licence is requested when it is played. */
  subject?: PlaybackSubject;
  /** Plain address of a public song that turns out not to be protected. */
  fallbackUrl?: string;
  /** Set by the player while the licensed engine owns this song. */
  licensed?: boolean;
};

/** Same song: by id when both have one, else by title and artist. */
export function sameTrack(a: Track | null | undefined, b: Track | null | undefined): boolean {
  if (!a || !b) return false;
  if (a.id && b.id) return a.id === b.id;
  return a.title === b.title && a.artist === b.artist;
}

type PlayerContextValue = {
  tracks: Track[];
  current: Track | null;
  playing: boolean;
  /** Why the current track does not play, in words for the listener. */
  error: string;
  elapsed: number;
  liked: boolean;
  muted: boolean;
  queueOpen: boolean;
  currentIndex: number;
  playTrack: (track: Track) => void;
  /** Replace the queue and start with its first track. */
  playAll: (tracks: Track[]) => void;
  enqueue: (track: Track) => void;
  loadIndex: (index: number) => void;
  togglePlay: () => void;
  seek: (seconds: number) => void;
  next: () => void;
  previous: () => void;
  toggleLike: () => void;
  toggleMute: () => void;
  toggleQueue: () => void;
};

const PlayerContext = createContext<PlayerContextValue | null>(null);

export function PlayerProvider({ children }: { children: ReactNode }) {
  const [tracks, setTracks] = useState<Track[]>([]);
  const [current, setCurrent] = useState<Track | null>(null);
  const [playing, setPlaying] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState("");
  const [liked, setLiked] = useState(false);
  const [muted, setMuted] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);
  const audioRef = useRef<HTMLMediaElement | null>(null);
  const protectedRef = useRef<ProtectedPlayer | null>(null);
  const endedRef = useRef<() => void>(() => undefined);

  const currentIndex = tracks.findIndex((track) => sameTrack(track, current));

  useEffect(() => {
    const audio = createPlayerMedia();
    audio.preload = "metadata";
    audioRef.current = audio;
    const licensed = new ProtectedPlayer(audio, {
      onPlaying: setPlaying,
      onTime: setElapsed,
      onEnded: () => endedRef.current(),
      onError: (message) => {
        setPlaying(false);
        setError(message);
      },
    });
    protectedRef.current = licensed;
    // While Web Audio plays a protected song the element only holds silence.
    const onTime = () => licensed.ownsMediaEvents() && setElapsed(audio.currentTime);
    const onEnded = () => licensed.ownsMediaEvents() && endedRef.current();
    const onError = () => {
      if (!audio.getAttribute("src") || !licensed.ownsMediaEvents()) return;
      setPlaying(false);
      setError("This track could not be played.");
    };
    const onLength = () => {
      const length = audio.duration;
      if (!licensed.ownsMediaEvents()) return;
      if (!Number.isFinite(length) || length <= 0) return;
      setCurrent((track) => (track && !track.duration ? { ...track, duration: length } : track));
    };
    audio.addEventListener("timeupdate", onTime);
    audio.addEventListener("ended", onEnded);
    audio.addEventListener("error", onError);
    audio.addEventListener("loadedmetadata", onLength);
    return () => {
      audio.pause();
      audio.removeEventListener("timeupdate", onTime);
      audio.removeEventListener("ended", onEnded);
      audio.removeEventListener("error", onError);
      audio.removeEventListener("loadedmetadata", onLength);
      licensed.dispose();
      audio.remove();
      protectedRef.current = null;
      audioRef.current = null;
    };
  }, []);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    // iOS: the click primed this element with silence; clearing it loses the permission.
    if (current?.subject && !current.audioUrl && holdsSilence(audio)) return;
    audio.pause();
    if (current?.audioUrl) {
      audio.src = current.audioUrl;
      audio.muted = muted;
      audio.currentTime = Math.max(0, current.elapsed ?? 0);
      audio.load();
      if (playing) {
        void audio.play().catch(() => setPlaying(false));
      }
    } else {
      audio.removeAttribute("src");
      audio.load();
    }
  }, [current?.audioUrl, current?.id, current?.title, current?.artist]);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio || !current?.audioUrl) return;
    if (playing) {
      void audio.play().catch(() => setPlaying(false));
    } else {
      audio.pause();
    }
  }, [playing, current?.audioUrl]);

  useEffect(() => {
    protectedRef.current?.setMuted(muted);
  }, [muted]);

  // A public song is played through its licence, or by its plain address when
  // it is not protected.
  const wanted = current && !current.audioUrl && !current.licensed ? current.subject : undefined;
  const wantedKey = wanted ? `${wanted.type}:${wanted.id}:${wanted.variant ?? "ok"}` : "";
  useEffect(() => {
    if (!wanted || !current || !playing) return;
    let active = true;
    const track = current;
    const load = async () => {
      const session = await openLicense(wanted);
      if (!active) return;
      if (session) {
        setCurrent((value) => (sameTrack(value, track) ? { ...track, licensed: true } : value));
        await protectedRef.current?.play(session, {
          id: track.id ?? wanted.id,
          title: track.title,
          artist_name: track.artist,
          cover_url: track.cover,
          duration_seconds: track.duration || null,
        });
        return;
      }
      releasePlaybackUnlock();
      const audioUrl = track.fallbackUrl ?? (await resolveTrackAudio(wanted.id));
      if (active) setCurrent((value) => (sameTrack(value, track) ? { ...track, audioUrl } : value));
    };
    load().catch((cause) => {
      if (!active) return;
      setPlaying(false);
      setError(cause instanceof Error ? cause.message : "This track could not be played.");
    });
    return () => {
      active = false;
    };
    // `wantedKey` stands for `wanted`, and `current` is read for that song only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantedKey, playing]);

  const start = (track: Track) => {
    protectedRef.current?.stop();
    if (track.subject && audioRef.current) unlockPlayback(audioRef.current);
    setError("");
    setCurrent({ ...track, licensed: false });
    setElapsed(track.elapsed ?? 0);
    setQueueOpen(false);
    if (track.audioUrl || track.subject) {
      setPlaying(true);
    } else {
      setPlaying(false);
      setError("This track has no audio.");
    }
  };

  const append = (items: Track[], track: Track) =>
    items.some((item) => sameTrack(item, track)) ? items : [...items, track];

  const playTrack = (track: Track) => {
    setTracks((items) => append(items, track));
    start(track);
  };

  const playAll = (items: Track[]) => {
    if (!items[0]) return;
    setTracks(items);
    start(items[0]);
  };

  /** Append a track to the play queue without starting playback. */
  const enqueue = (track: Track) => setTracks((items) => append(items, track));

  const loadIndex = (index: number) => {
    const track = tracks[index];
    if (track) start({ ...track, elapsed: 0 });
  };

  const next = () => {
    if (!tracks.length) return;
    const base = currentIndex === -1 ? 0 : currentIndex;
    loadIndex((base + 1) % tracks.length);
  };

  const previous = () => {
    if (!tracks.length) return;
    const base = currentIndex === -1 ? 0 : currentIndex;
    loadIndex((base - 1 + tracks.length) % tracks.length);
  };

  endedRef.current = () => {
    if (currentIndex >= 0 && currentIndex + 1 < tracks.length) {
      loadIndex(currentIndex + 1);
      return;
    }
    // A licence covers one listen: the next press asks for a new one.
    protectedRef.current?.stop();
    setPlaying(false);
    setElapsed(0);
    setCurrent((track) => (track ? { ...track, licensed: false, elapsed: 0 } : track));
  };

  const togglePlay = () => {
    if (!current || !(current.audioUrl || current.subject)) return;
    setError("");
    const audio = audioRef.current;
    const licensed = protectedRef.current;
    if (current.licensed && licensed) {
      if (licensed.started) {
        if (playing) licensed.pause();
        else void licensed.resume();
      } else {
        // Nothing is audible yet: pausing cancels, playing starts over.
        licensed.stop();
        setCurrent({ ...current, licensed: false });
        setPlaying(!playing);
      }
      return;
    }
    if (!playing && current.subject && !current.audioUrl && audio) unlockPlayback(audio);
    if (current.audioUrl && audio) {
      if (playing) {
        audio.pause();
      } else {
        audio.currentTime = elapsed;
        void audio.play().catch(() => setPlaying(false));
      }
    }
    setPlaying((value) => !value);
  };

  const seek = (seconds: number) => {
    if (!current) return;
    const next = Math.max(0, Math.min(current.duration, seconds));
    setElapsed(next);
    if (current.licensed) {
      protectedRef.current?.seek(next);
    } else if (current.audioUrl && audioRef.current) {
      audioRef.current.currentTime = next;
    }
  };

  const value: PlayerContextValue = {
    tracks,
    current,
    playing,
    error,
    elapsed,
    liked,
    muted,
    queueOpen,
    currentIndex,
    playTrack,
    playAll,
    enqueue,
    loadIndex,
    togglePlay,
    seek,
    next,
    previous,
    toggleLike: () => setLiked((value) => !value),
    toggleMute: () => setMuted((value) => !value),
    toggleQueue: () => setQueueOpen((value) => !value),
  };

  return <PlayerContext.Provider value={value}>{children}</PlayerContext.Provider>;
}

export function usePlayer() {
  const context = useContext(PlayerContext);
  if (!context) {
    throw new Error("usePlayer must be used inside PlayerProvider");
  }
  return context;
}
