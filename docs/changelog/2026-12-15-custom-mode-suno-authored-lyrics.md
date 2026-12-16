# Custom mode Option B: SLAI idea -> Suno lyrics/title -> Suno custom mode

**Date:** 2026-12-15
**Surface:** `platform_api`, `desktop-electron` (2.2.0)
**Branch:** `feat/custom-mode-suno-lyrics`

## Summary

Simple mode is unchanged. Custom mode drafts (non-`suno` structure mode) now use
Option B:

1. Read the shared recent-text avoid snapshot (`song_text_registry`).
2. Ask SLAI `gpt-5.6-sol` for one ≤200-char song-idea description that avoids
   recent titles, opening lines/hooks, and previous descriptions. No lyrics or
   title are written by the LLM, and the selected structure template is not sent
   to Suno — Suno's lyrics API chooses any section layout it wants.
3. Call Suno's lyrics API through musicapi (`POST /api/v1/lyrics` → poll
   `/api/v1/lyrics/record-info`) to generate the title and lyrics.
4. Validate and claim the description, title, and lyrics in the shared registry
   (exact `(kind, hash)` unique claim + recent lyrics similarity check). Retry
   with feedback on collisions, near-duplicate lyrics, or invalid Suno output.
5. Persist the Suno title/lyrics as the song draft.
6. Submit the song to Suno in custom mode with our style description (`style`),
   Suno's `title`, and Suno's `lyrics`.

## Technical impact

- New migration `221_song_text_diversity.py` creates `song_text_registry`
  (`kind` in `title`/`lyrics`/`prompt`, normalized hash unique index, recent
  indexes).
- New `platform_api/services/song_diversity_service.py`: normalization,
  shingle similarity, SimHash, avoid snapshots, reservation/claim/finalize/
  release, and song-text replacement.
- `DraftRequest.suno_authored_lyrics` enables Option B for custom-mode draft
  requests (`_build_draft_requests` and `/generation/draft`); Simple-mode
  batches keep `False`.
- `GenerationService._generate_suno_authored_title_lyrics`: SLAI description
  loop, Suno lyrics call (uses existing `generate_suno_lyrics` returning
  `(text, title)`), registry checks/claims, refund-on-exhaustion.
- Title rewrite and manual retry overrides update/claim registry rows.
- One-time backfill: `python -m platform_api.scripts.backfill_song_text_diversity`
  imports existing song titles/lyrics into `song_text_registry`.
- Desktop version bumped to **2.2.0** (`package.json`, `package-lock.json`,
  `electron/shared/version.ts`).

## Tests

- New `test_song_diversity_service.py` and `test_suno_authored_draft.py` cover
  normalization, similarity/SimHash, claims/release, successful Option B draft,
  title-collision retry, near-duplicate lyrics retry, exhaustion refund/release.
- Existing generation/batch/router/draft suites pass (`180` + others).
