"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { Icon } from "@/components/Icon";
import { TrackCard } from "@/components/TrackCard";
import {
  countLabel,
  type CatalogAlbum,
  type CatalogTrack,
  type PublicArtist,
  type PublicPlaylist,
} from "@/lib/catalog-api";

export function Shelf({
  title,
  href,
  children,
}: {
  title: string;
  href?: string;
  children: ReactNode;
}) {
  return (
    <section style={{ marginTop: 30 }}>
      <div className="sec-head">
        <h2>{title}</h2>
        {href ? <Link href={href}>See all</Link> : null}
      </div>
      {children}
    </section>
  );
}

function LinkCard({
  href,
  image,
  title,
  subtitle,
}: {
  href: string;
  image?: string | null;
  title: string;
  subtitle: string;
}) {
  return (
    <article className="card">
      <Link href={href}>
        <div className="art">
          <img src={image || "/hero.png"} alt="" loading="lazy" />
        </div>
        <h3>{title}</h3>
        <p>{subtitle}</p>
      </Link>
    </article>
  );
}

export function TrackGrid({ tracks }: { tracks: CatalogTrack[] }) {
  return (
    <div className="cards">
      {tracks.map((track) => (
        <TrackCard key={track.id} track={track} />
      ))}
    </div>
  );
}

export function AlbumGrid({ albums }: { albums: CatalogAlbum[] }) {
  return (
    <div className="cards">
      {albums.map((album) => (
        <LinkCard
          key={album.id}
          href={`/albums/${album.id}`}
          image={album.cover_url}
          title={album.album_name}
          subtitle={album.artist_name || countLabel(album.track_count, "track")}
        />
      ))}
    </div>
  );
}

export function PlaylistGrid({ playlists }: { playlists: PublicPlaylist[] }) {
  return (
    <div className="cards">
      {playlists.map((playlist) => (
        <LinkCard
          key={playlist.id}
          href={`/playlists/${playlist.id}`}
          image={playlist.cover_url}
          title={playlist.name}
          subtitle={`${playlist.creator_name ? `${playlist.creator_name} · ` : ""}${countLabel(playlist.song_count, "track")}`}
        />
      ))}
    </div>
  );
}

export function ArtistGrid({ artists }: { artists: PublicArtist[] }) {
  return (
    <div className="creator-grid">
      {artists.map((artist) => (
        <Link className="creator-card" key={artist.user_id} href={`/artist/${artist.user_id}`}>
          <img src={artist.avatar_url || "/hero.png"} alt="" loading="lazy" />
          <div>
            <strong>{artist.artist_name}</strong>
            <span>{countLabel(artist.track_count, "track")}</span>
          </div>
        </Link>
      ))}
    </div>
  );
}

export function CatalogMessage({
  icon = "fa-music",
  title,
  body,
  action,
}: {
  icon?: string;
  title: string;
  body: string;
  action?: { href: string; label: string };
}) {
  return (
    <div className="search-empty" style={{ marginTop: 24 }}>
      <span className="search-empty-icon">
        <Icon name={icon} />
      </span>
      <h2>{title}</h2>
      <p>{body}</p>
      {action ? (
        <Link className="btn btn-primary" href={action.href} style={{ marginTop: 14 }}>
          {action.label}
        </Link>
      ) : null}
    </div>
  );
}

/** Shared loading, error and sign-in states of a catalogue page. */
export function CatalogStatus({
  loading,
  error,
  status,
  returnTo,
}: {
  loading: boolean;
  error: string;
  status: number;
  returnTo?: string;
}) {
  if (loading) {
    return (
      <p className="fine" style={{ textAlign: "left", marginTop: 24 }} role="status">
        Loading music…
      </p>
    );
  }
  if (status === 401) {
    return (
      <CatalogMessage
        title="Sign in to open this"
        body="This music is free to play with a Camxora account."
        action={{
          href: returnTo ? `/login?next=${encodeURIComponent(returnTo)}` : "/login",
          label: "Sign in",
        }}
      />
    );
  }
  if (!error) return null;
  return (
    <div role="alert">
      <CatalogMessage
        title={status === 404 ? "Not found" : "Could not load music"}
        body={error}
        action={{ href: "/discover", label: "Go to Discover" }}
      />
    </div>
  );
}
