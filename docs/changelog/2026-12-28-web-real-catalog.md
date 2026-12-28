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

## Still on music.camxora.com

Subscriptions and renewal, and the licensed player for encrypted tracks. Those
tracks say so here instead of failing silently.
