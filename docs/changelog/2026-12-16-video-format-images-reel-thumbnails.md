# Desktop 2.6.0: per-format image choices and 9:16 reel thumbnails

**Date:** 2026-12-16
**Surface:** `platform_api`, `desktop-electron` (2.6.0)

## Summary

Preferences now has an **Images per video format** section:

- **Long video (16:9):** Background, Thumbnail (both checked by default).
- **Short / Reel (9:16):** Background (checked by default), Thumbnail
  (unchecked by default, preserving pre-2.6 behaviour).

When **Image** is enabled on a run, the checked boxes decide which images are
generated for that video format. Reel options only do anything while
**Video (9:16)** is enabled. A thumbnail renders from its orientation's
background, so a background is generated as the dependency when its checkbox is
off but the thumbnail is selected.

## Reel thumbnails

- Reel mode now creates a portrait `thumbnail-9x16.png` job when **Reel
  Thumbnail** is checked.
- The reel thumbnail reuses the exact long-thumbnail design inputs: same admin
  style/prompt selection, same thumbnail text or text lockup, same provider,
  same style reference, same reference mode (AI text on background / composite)
  and same style strength.
- Its base image is the portrait `background-9x16.png`, so the reel and long
  thumbnails match in concept while each is fitted to its frame.
- Thumbnail typography fit rules are now aspect-aware:
  - 16:9 keeps the existing 38–42% width / 18–22% height rule.
  - 9:16 uses 72–80% width / 20–26% height for background-text and composite
    prompts, with matching lockup fit rules and safe margins.
- Portrait background and thumbnail jobs stay out of the album/streaming cover
  upload path; covers remain the 16:9 output.
- Image counts and Music credit estimates include the optional portrait
  thumbnail and respect the four preference switches.

## Image preview

The Image workspace right preview pane now has **Long · 16:9** and
**Reel · 9:16** tabs. Each tab previews that orientation's generated background
and thumbnail, with the existing open-folder/reveal actions.

## Tests

```bash
cd desktop-electron
npm run typecheck
npm test
python -m pytest \
  ../platform_api/tests/test_batch_service.py \
  ../platform_api/tests/test_batch_preflight_credits_only.py \
  ../platform_api/tests/test_batch_router.py \
  ../platform_api/tests/test_batch_repo_status_counters.py \
  ../platform_api/tests/test_thumbnail_composite.py \
  ../platform_api/tests/test_thumbnail_text_lockup.py \
  ../platform_api/tests/test_image_job_service.py \
  ../platform_api/tests/test_image_job_source_remap.py \
  ../platform_api/tests/test_channel_asset_service.py -q
```

- Desktop: 64 files / 502 tests passed; AI config: 9 files / 40 tests passed.
- Backend: 106 passed across the batch, image-job, thumbnail and asset suites.
- Image and Settings desktop E2E suites passed against the stub API.

## Deploy / release notes

- Backend settings only (no schema or migration change); deploy `platform_api`.
- Package production Windows installer and publish desktop **2.6.0** (mandatory).
- Release notes: new Preferences image checkboxes for long and reel formats,
  optional 9:16 reel thumbnails matching the long design/text, fitted 9:16
  typography, and Long/Reel preview tabs on the Image page.
