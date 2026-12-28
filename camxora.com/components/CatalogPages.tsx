"use client";

import Link from "next/link";
import { useState } from "react";
import {
  AlbumGrid,
  ArtistGrid,
  CatalogMessage,
  CatalogStatus,
  PlaylistGrid,
  Shelf,
  TrackGrid,
} from "@/components/CatalogShelves";
import { Icon } from "@/components/Icon";
import { usePlayer } from "@/components/PlayerProvider";
import {
  countLabel,
  fetchAlbum,
  fetchAlbums,
  fetchCatalogHome,
  fetchGenre,
  fetchGenres,
  fetchPlaylist,
  fetchPublicArtist,
  fetchPublicArtists,
  fetchPublicPlaylists,
  toPlayerTrack,
  type CatalogTrack,
} from "@/lib/catalog-api";
import { useCatalog } from "@/lib/use-catalog";

const ALBUMS_PER_PAGE = 30;

/** One failing shelf must not hide the others; the page fails only if all do. */
async function loadDiscover() {
  const [home, genres, playlists, artists] = await Promise.allSettled([
    fetchCatalogHome(),
    fetchGenres(),
    fetchPublicPlaylists(10),
    fetchPublicArtists(8),
  ]);
  const all = [home, genres, playlists, artists];
  if (all.every((entry) => entry.status === "rejected")) {
    throw (home as PromiseRejectedResult).reason;
  }
  return {
    tracks: home.status === "fulfilled" ? home.value.recent_tracks : [],
    albums: home.status === "fulfilled" ? home.value.albums : [],
    genres: genres.status === "fulfilled" ? genres.value.items : [],
    playlists: playlists.status === "fulfilled" ? playlists.value.items : [],
    artists: artists.status === "fulfilled" ? artists.value.items : [],
  };
}

export function DiscoverShelves() {
  const { data, loading, error, status } = useCatalog("discover", loadDiscover);
  if (!data) return <CatalogStatus loading={loading} error={error} status={status} />;
  const { tracks, albums, genres, playlists, artists } = data;
  if (![tracks, albums, playlists, artists].some((list) => list.length)) {
    return (
      <CatalogMessage
        title="No public music yet"
        body="Songs, albums and playlists appear here as soon as creators publish them."
        action={{ href: "/create", label: "Create a song" }}
      />
    );
  }
  return (
    <>
      {genres.length ? (
        <nav className="chip-row discover-filters" aria-label="Genres">
          {genres.map((genre) => (
            <Link className="chip2" key={genre.slug} href={`/genres/${genre.slug}`}>
              {genre.genre}
            </Link>
          ))}
        </nav>
      ) : null}
      {tracks.length ? (
        <Shelf title="New releases" href="/charts">
          <TrackGrid tracks={tracks} />
        </Shelf>
      ) : null}
      {albums.length ? (
        <Shelf title="Albums" href="/albums">
          <AlbumGrid albums={albums} />
        </Shelf>
      ) : null}
      {playlists.length ? (
        <Shelf title="Playlists">
          <PlaylistGrid playlists={playlists} />
        </Shelf>
      ) : null}
      {artists.length ? (
        <Shelf title="Artists" href="/community">
          <ArtistGrid artists={artists} />
        </Shelf>
      ) : null}
    </>
  );
}

/** Home shelves. Home still works when the catalogue is empty or offline. */
export function HomeShelves() {
  const { data } = useCatalog("home", fetchCatalogHome);
  if (!data) return null;
  return (
    <>
      {data.recent_tracks.length ? (
        <Shelf title="New releases" href="/discover">
          <TrackGrid tracks={data.recent_tracks.slice(0, 5)} />
        </Shelf>
      ) : null}
      {data.albums.length ? (
        <Shelf title="Albums" href="/albums">
          <AlbumGrid albums={data.albums.slice(0, 5)} />
        </Shelf>
      ) : null}
    </>
  );
}

export function ArtistsShelf() {
  const { data, loading, error, status } = useCatalog("artists", () => fetchPublicArtists(48));
  if (!data) return <CatalogStatus loading={loading} error={error} status={status} />;
  return data.items.length ? (
    <ArtistGrid artists={data.items} />
  ) : (
    <CatalogMessage
      icon="fa-users"
      title="No public artists yet"
      body="Creators appear here after they publish a song or a playlist."
    />
  );
}

export function AlbumsView() {
  const [index, setIndex] = useState(0);
  const { data, loading, error, status } = useCatalog(`albums:${index}`, () =>
    fetchAlbums(ALBUMS_PER_PAGE, index * ALBUMS_PER_PAGE)
  );
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <div className="eyebrow">Browse</div>
          <h1>Albums</h1>
          <p>Every album published on Camxora.</p>
        </div>
      </div>
      {!data ? (
        <CatalogStatus loading={loading} error={error} status={status} />
      ) : data.items.length ? (
        <>
          <AlbumGrid albums={data.items} />
          <div className="page-actions" style={{ marginTop: 24 }}>
            {index > 0 ? (
              <button className="btn btn-ghost" type="button" onClick={() => setIndex(index - 1)}>
                Previous
              </button>
            ) : null}
            {data.offset + data.items.length < data.total ? (
              <button className="btn btn-ghost" type="button" onClick={() => setIndex(index + 1)}>
                Next
              </button>
            ) : null}
          </div>
        </>
      ) : (
        <CatalogMessage title="No albums yet" body="Published albums will appear here." />
      )}
    </div>
  );
}

function CollectionHero({
  kind,
  title,
  description,
  cover,
  meta,
  tracks,
}: {
  kind: string;
  title: string;
  description?: string | null;
  cover?: string | null;
  meta: string[];
  tracks: CatalogTrack[];
}) {
  const { playAll } = usePlayer();
  return (
    <section className="playlist-hero">
      <img src={cover || tracks[0]?.cover_url || "/hero.png"} alt="" />
      <div className="playlist-hero-copy">
        <div className="eyebrow">{kind}</div>
        <h1>{title}</h1>
        {description ? <p>{description}</p> : null}
        <div className="playlist-meta">
          {meta.filter(Boolean).map((item) => (
            <span key={item}>{item}</span>
          ))}
        </div>
        {tracks.length ? (
          <button
            className="btn btn-primary"
            type="button"
            onClick={() => playAll(tracks.map(toPlayerTrack))}
          >
            <Icon name="fa-play" /> Play all
          </button>
        ) : null}
      </div>
    </section>
  );
}

export function AlbumView({ albumId }: { albumId: string }) {
  const { data, loading, error, status } = useCatalog(albumId, () => fetchAlbum(albumId));
  if (!data) {
    return (
      <div className="page">
        <CatalogStatus loading={loading} error={error} status={status} />
      </div>
    );
  }
  const tracks = data.tracks.map((track) => ({
    ...track,
    artist_name: track.artist_name || data.artist_name,
    cover_url: track.cover_url || data.cover_url,
  }));
  return (
    <div className="page">
      <CollectionHero
        kind="Album"
        title={data.album_name}
        cover={data.cover_url}
        meta={[data.artist_name || "", data.genre || "", countLabel(tracks.length, "track")]}
        tracks={tracks}
      />
      <Shelf title="Tracks">
        <TrackGrid tracks={tracks} />
      </Shelf>
    </div>
  );
}

export function PlaylistView({ playlistId }: { playlistId: string }) {
  const { data, loading, error, status } = useCatalog(playlistId, () => fetchPlaylist(playlistId));
  if (!data) {
    return (
      <div className="page">
        <CatalogStatus
          loading={loading}
          error={error}
          status={status}
          returnTo={`/playlists/${playlistId}`}
        />
      </div>
    );
  }
  return (
    <div className="page">
      <CollectionHero
        kind="Playlist"
        title={data.name}
        description={data.description}
        meta={[countLabel(data.tracks.length, "track")]}
        tracks={data.tracks}
      />
      {data.tracks.length ? (
        <Shelf title="Tracks">
          <TrackGrid tracks={data.tracks} />
        </Shelf>
      ) : (
        <CatalogMessage title="Nothing to play yet" body="This playlist has no finished songs." />
      )}
    </div>
  );
}

export function GenreView({ slug }: { slug: string }) {
  const { data, loading, error, status } = useCatalog(slug, () => fetchGenre(slug));
  if (!data) {
    return (
      <div className="page">
        <CatalogStatus loading={loading} error={error} status={status} />
      </div>
    );
  }
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <div className="eyebrow">Genre</div>
          <h1>{data.genre}</h1>
          <p>
            {countLabel(data.track_count, "track")} · {countLabel(data.album_count, "album")}
          </p>
        </div>
      </div>
      {data.tracks.length ? (
        <Shelf title="Tracks">
          <TrackGrid tracks={data.tracks} />
        </Shelf>
      ) : null}
      {data.albums.length ? (
        <Shelf title="Albums">
          <AlbumGrid albums={data.albums} />
        </Shelf>
      ) : null}
    </div>
  );
}

export function ArtistView({ artistId }: { artistId: string }) {
  const { data, loading, error, status } = useCatalog(artistId, () => fetchPublicArtist(artistId));
  if (!data) {
    return (
      <div className="page">
        <CatalogStatus loading={loading} error={error} status={status} />
      </div>
    );
  }
  return (
    <div className="page">
      <section className="artist-hero">
        <img className="artist-hero-bg" src={data.albums[0]?.cover_url || "/hero.png"} alt="" />
        <img className="artist-avatar" src={data.avatar_url || "/hero.png"} alt="" />
        <div className="artist-hero-copy">
          <div className="eyebrow">Artist</div>
          <h1>{data.artist_name}</h1>
          <div className="artist-meta">
            <span>{countLabel(data.track_count, "track")}</span>
            <span>{countLabel(data.album_count, "album")}</span>
            <span>{countLabel(data.playlist_count, "playlist")}</span>
          </div>
        </div>
      </section>
      {data.albums.length ? (
        <Shelf title="Albums">
          <AlbumGrid albums={data.albums} />
        </Shelf>
      ) : null}
      {data.playlists.length ? (
        <Shelf title="Playlists">
          <PlaylistGrid playlists={data.playlists} />
        </Shelf>
      ) : null}
      {!data.albums.length && !data.playlists.length ? (
        <CatalogMessage title="No public music yet" body="This artist has not published anything." />
      ) : null}
    </div>
  );
}
