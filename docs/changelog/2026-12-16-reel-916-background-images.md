# Desktop 2.5.0: 9:16 background images for reels

**Date:** 2026-12-16
**Surface:** `platform_api`, `desktop-electron` (2.5.0)
**Branch:** `feat/reel-916-images`

## Summary

When **Video (9:16)** is checked on a Music batch and AI image generation is on,
the pipeline now generates a second background image in **9:16** (`1080x1920`)
alongside the existing `1920x1080` background.

- The 9:16 image uses the **exact same composed background prompt**, provider,
  style strength, prompt style and reference image as the 16:9 background.
- Only the resolution/aspect changes (`1080x1920`), so providers render the same
  concept in portrait format and the image job writes `background-9x16.png`.
- The 16:9 background and thumbnail flow remain unchanged; thumbnails stay 16:9.
- Manual image source mode still uses the user's run-folder files.
- Each channel/album gets its own portrait background when Auto-Reel is enabled,
  and the extra image job is included in batch cost preflight and the desktop
  Music plan estimate.

## Backend

- Migration `223_image_jobs_resolution_slot.py` changes the album image-job
  unique index to include `resolution`, allowing a landscape background and a
  portrait background to coexist for the same batch/profile/kind/channel role.
- `Batch` gains `auto_reel_after_video` mapped from the existing `batches` column
  (added in migration 077); `BatchRepository` persists/selects it.
- `BatchService.create_image_jobs_for_batch` / `_create_jobs_for_profile`:
  - image-slot keys now include landscape/portrait orientation;
  - when `auto_reel_after_video` is true and a background job is created, a
    `1080x1920` background clone is queued with the same prompt/provider/style/
    reference and `source_job_id = None`;
  - deduped by `(batch, profile, kind, role, resolution)` so repeated callbacks
    or re-enqueues do not duplicate the portrait job.
- Batch image cost estimators in `preflight_music_plan`, `create_batch`,
  `_calculate_batch_cost` and daily image counts include the extra portrait
  background job for background-capable channels.
- `ImageJobService` keeps the 9:16 background out of album/streaming cover
  upload (cover remains the 16:9 background or thumbnail).

## Desktop

- `src/features/music/music-costs.ts` includes the extra 9:16 background job in
  the Music plan estimate when Auto-Reel is on and the channel has backgrounds.
- Version bumped to **2.5.0**.

## Tests

```bash
python -m pytest \
  platform_api/tests/test_batch_service.py \
  platform_api/tests/test_image_job_source_remap.py \
  platform_api/tests/test_image_job_service.py \
  platform_api/tests/test_batch_router.py \
  platform_api/tests/test_batch_repo_status_counters.py \
  platform_api/tests/test_image_jobs_router.py -q
# 91 passed

python -m pytest \
  platform_api/tests/test_deploy_consistency.py \
  platform_api/tests/test_migrations_runner.py \
  platform_api/tests/test_schema_status.py \
  platform_api/tests/test_batch_preflight_credits_only.py \
  platform_api/tests/test_image_job_service_retry.py \
  platform_api/tests/test_image_job_auto_retry.py \
  platform_api/tests/test_prepaid_image_billing.py -q
# 33 passed

cd desktop-electron
npm run typecheck
npm test
# vitest: 63 files, 497 tests passed; AI config: 9 files, 40 tests passed
```

New tests cover same-prompt portrait background creation, orientation-aware
dedupe, thumb-only skip, batch persistence, extra image preflight pricing, and
desktop reel background cost estimation.

## Deploy / release notes

- Deploy `platform_api` (applies migration `223`), then package and publish
  desktop **2.5.0** as a mandatory update.
