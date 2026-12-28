"use client";

import { resolveTrackAudio } from "@/lib/catalog-api";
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
  /** Catalogue track whose stream address is requested when it is played. */
  catalogId?: string;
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
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const currentIndex = tracks.findIndex((track) => sameTrack(track, current));

  useEffect(() => {
    const audio = new Audio();
    audio.preload = "metadata";
    audioRef.current = audio;
    const onTime = () => setElapsed(audio.currentTime);
    const onEnded = () => setPlaying(false);
    const onError = () => {
      if (!audio.getAttribute("src")) return;
      setPlaying(false);
      setError("This track could not be played.");
    };
    const onLength = () => {
      const length = audio.duration;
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
      audioRef.current = null;
    };
  }, []);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.pause();
    if (current?.audioUrl) {
      audio.src = current.audioUrl;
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
    if (audioRef.current) audioRef.current.muted = muted;
  }, [muted]);

  // A catalogue track has no address of its own: ask for one when it is played.
  const wantedId = current && !current.audioUrl ? current.catalogId : undefined;
  useEffect(() => {
    if (!wantedId || !playing) return;
    let active = true;
    resolveTrackAudio(wantedId).then(
      (audioUrl) => {
        if (!active) return;
        setCurrent((track) => (track?.catalogId === wantedId ? { ...track, audioUrl } : track));
      },
      (cause) => {
        if (!active) return;
        setPlaying(false);
        setError(cause instanceof Error ? cause.message : "This track could not be played.");
      }
    );
    return () => {
      active = false;
    };
  }, [wantedId, playing]);

  const start = (track: Track) => {
    setError("");
    setCurrent(track);
    setElapsed(track.elapsed ?? 0);
    setQueueOpen(false);
    if (track.audioUrl || track.catalogId) {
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

  const togglePlay = () => {
    if (!current || !(current.audioUrl || current.catalogId)) return;
    setError("");
    const audio = audioRef.current;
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
    if (current.audioUrl && audioRef.current) {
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
