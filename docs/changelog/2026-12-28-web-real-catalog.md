# Web: real catalogue instead of sample music

**Date:** 2026-12-28
**Surface:** `camxora.com`

- Home, Discover, Community, artist and playlist pages read the public
  catalogue API that music.camxora.com uses. Invented artists, songs, play
  counts and the "500 bonus credits" challenge are gone.
- New pages moved from `music_web`: `/albums`, `/albums/[id]`, `/genres/[slug]`.
- The player starts empty and plays the real stream. Before, a song without
  audio only moved the progress bar. Guests are asked to sign in.
- The sidebar lists the listener's own playlists.

## Protected songs

- `lib/playback/` carries the licensed playback engines of `music_web`
  (Media Source, Web Audio, HLS) unchanged apart from imports, `/api/v3` paths
  and a software MP3 decoder that loads on first use. `protected-player.ts`
  connects them to the player bar.
- A public song asks for a licence first and uses its plain address only when
  it is not protected. The queue continues with the next song.

## Not moved on purpose

Subscriptions: retired on 2026-10-15, credit packs are the only product.

## Not tested yet

Protected HLS on a real iPhone and in Safari.
