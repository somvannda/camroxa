# Purge B2 audio when a catalog track or album is deleted

**Date:** 2026-12-01
**Branch:** `fix/library-delete-purge`
**Surfaces:** platform_api (admin catalog)
**Status:** implemented, tests green; not merged/deployed

## Summary

`DELETE /admin/streaming/tracks/{id}` and `/albums/{id}` removed the
`stream_tracks` rows (the album FK cascades) but left every object in B2: the
MP3, playback packages (`.cxa` / `.b.cxa`), encrypted original (`.cxo`) and the
HLS segments. Deleting an object only writes a delete marker, and B2 keeps
non-current versions, so the audio stayed billable — the same pattern fixed for
web-music "delete forever" in #488, at lower volume.

## Fix

- `StreamingCatalogService.delete_track()` reads the track's storage keys before
  deleting the row, then purges `storage_key` / packages / encrypted original /
  HLS prefix (all versions) from B2.
- `delete_album()` collects every track in the album first (the cascade removes
  the rows), then purges the same set.
- Objects are matched by their base (`{user}/{album}/{slug}-{variant}`) so
  `.mp3`, `.cxa`, `.b.cxa`, `.cxo` and `.cxa.hls/*` go together, and only the
  shortest base per family is listed.
- Safety: the purge is skipped when another `stream_tracks` row still points at
  one of the keys, and storage/DB failures never block the row delete.
- Album covers are left in place (they are shared by the album's tracks and are
  a few hundred KB each).

## Tests

`platform_api/tests/test_streaming_catalog_delete.py` covers the single-track
purge, the per-version match, the shared-key guard, the album cascade, and the
no-storage path. Full suite: 3,574 passed.
