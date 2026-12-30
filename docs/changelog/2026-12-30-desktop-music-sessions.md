# Desktop: saved music sessions that can run in parallel

**Date:** 2026-12-30
**Surface:** `desktop-electron` (built on 2.7.2), Music page

## Summary

- **Sessions card:** save the channel pairs, description recipe and songs per
  batch as a named session. Select, run, change, rename or delete it.
- **Parallel runs:** each session submits and is followed on its own, also after
  leaving the Music page. Dates and automation come from the page.
- **First sessions:** an account that owns all the named channels gets Session 1
  and Session 2 once. Other accounts start with an empty list.

## Product impact

- Channel pairs now follow the selection order, which is what the numbers in the
  lists already showed. Before, they followed the profile list order.
- Returning to the Music page keeps the last saved run settings instead of the
  ones loaded before the change.

## Technical impact

- Stored per account in `/settings` as `musicPresets` and `activeMusicPresetId`.
- `music-batches.ts` holds the batch planning shared by Generate and sessions.
  Manual run folder names are reserved, so parallel runs cannot pick the same one.
- `music-session-store.ts` holds running sessions in memory. After an app restart,
  the Progress page is where their batches are followed.

## Migration / deploy

No migration and no API change. Ships with the next desktop build.

## Tests

- `tests/unit/music-presets.test.ts`, `tests/unit/music-session-store.test.ts`
- `tests/e2e/music.mjs` (sessions scenario)
