"use client";

import { Icon } from "./Icon";
import { sameTrack, usePlayer } from "./PlayerProvider";
import {
  formatDuration,
  formatPlays,
  toPlayerTrack,
  type CatalogTrack,
} from "@/lib/catalog-api";

export function TrackCard({ track }: { track: CatalogTrack }) {
  const { current, playing, playTrack, togglePlay } = usePlayer();
  const item = toPlayerTrack(track);
  const active = sameTrack(current, item);
  const isPlaying = active && playing;
  const time = formatDuration(track.duration_seconds);

  return (
    <article className={`card${active ? " is-playing" : ""}`}>
      <div className="art">
        <img src={item.cover} alt="" loading="lazy" />
        <button
          className="play"
          type="button"
          aria-label={isPlaying ? `Pause ${item.title}` : `Play ${item.title}`}
          onClick={() => (active ? togglePlay() : playTrack(item))}
        >
          <Icon name={isPlaying ? "fa-pause" : "fa-play"} />
        </button>
      </div>
      <h3>{item.title}</h3>
      <p>{item.artist}</p>
      {track.play_count != null || time ? (
        <div className="stats">
          {track.play_count != null ? (
            <span>
              <Icon name="fa-play" /> {formatPlays(track.play_count)}
            </span>
          ) : null}
          {time ? <span>{time}</span> : null}
        </div>
      ) : null}
    </article>
  );
}
