# Desktop 2.3.0: Original custom mode checkbox

**Date:** 2026-12-16
**Surface:** `desktop-electron`, `platform_api`

## Summary

Custom mode keeps Option B as the default (SLAI writes a fresh song idea, Suno
writes title + lyrics and chooses any section layout). A new **Original custom
mode** checkbox in Music -> Run settings restores the previous custom pipeline
when checked:

- SLAI writes album, title and lyrics using the selected structure template.
- Structure templates are validated/enforced again.
- Content pools, unique opening, shuffle structure/mood and desktop history
  avoid lists apply to the drafted title/lyrics/album.
- Batch worker and the desktop Draft button both honor the toggle.

The setting persists as `useOriginalCustomMode` and is sent on `/batches` and
`/generation/draft` as `use_original_custom_mode`.

## Backend

- Migration `222_batch_original_custom_mode.py` adds
  `batches.use_original_custom_mode BOOLEAN NOT NULL DEFAULT FALSE`.
- `Batch` domain, repository insert/select/row mapping, `BatchCreateRequest`,
  `DraftGenerationRequest`, batch/router responses and `BatchService.create_batch`
  forward the flag.
- `BatchService._build_draft_requests` and `/generation/draft` set
  `DraftRequest.suno_authored_lyrics = structure_mode != "suno" and not use_original_custom_mode`.

## Desktop

- `MusicSettings.useOriginalCustomMode` (default false), settings autosave patch,
  settings strip checkbox `music-original-custom-mode`, dynamic helper copy.
- Structure selector shows a hint when Option B will let Suno choose sections.
- Version bumped to **2.3.0**.
