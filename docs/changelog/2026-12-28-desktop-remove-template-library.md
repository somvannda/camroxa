# Desktop: the 91-project template library is removed

**Date:** 2026-12-28
**Surface:** `desktop-electron`, editor (not released yet)

- The installer no longer packs `vizzy-library/` (267 MB unpacked).
- The Library button in the Templates rail now opens the Marketplace.
- The editor's project browser, its Templates panel and menu entry are gone,
  with the `/creations/*` route, the IPC channel, scripts and tests.

## Effect on saved work

Projects or templates made from a library project that point at `/creations/...`
pictures show without those pictures after this update. Replace the picture
before the release. Known: `beattok`, `bass-vortex`.
