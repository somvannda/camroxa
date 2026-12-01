# Stop duplicate B2 writes (version bloat) and make "delete forever" real

**Date:** 2026-12-01
**Branch:** `fix/b2-upload-idempotency`
**Surfaces:** platform_api (web-music ingest, permanent delete), B2 bucket policy
**Status:** implemented, tests green; not deployed

## Summary

The media bucket (`productions-camxora-song`) billed **2.10 TB** while only
**614 GB** was visible: 1.48 TB was non-current object versions created by
repeated re-uploads of the same keys. The versions were purged on 2026-11-30
(159,545 versions / 1,515 GB) and a 14-day non-current-version lifecycle rule now
caps regrowth. This change removes the two code paths that produced them.

## Root causes

1. **Web-music ingest was not idempotent.** `_run_suno_streaming_upload()` uploads
   both variants unconditionally, and it is scheduled from the Suno callback, the
   batch reconcile, the playback/download backfill and the 15-minute sweep.
   Every pass rewrote the same object; with versioning on, each copy is billable.
   Production showed 702 versions of one `musicapi/wav` object and 3,797 versions
   of one library track, all written within a day.
2. **Hard delete only removed the row.** `delete_generation(permanent=True)` and
   `empty_trash()` deleted `suno_tasks` but left the MP3/WAV/packages/HLS in B2.
   Because object deletes only add a delete marker, the bytes survived (and any
   "delete forever" promise was not honoured at rest).

## Fix

- `_run_suno_streaming_upload()` now reads `b2_storage_key_*` and
  `package_status_*` first. When the key is already stored **and the object
  exists**, it skips the upload (packaging the existing MP3 if that step is still
  outstanding). A missing object is still repaired.
- `_upload_web_music_variant()` has the same guard, so a future caller cannot
  resurrect the loop.
- `schedule_suno_streaming_upload()` keeps one in-flight upload per task id, the
  same way `schedule_web_music_b2_backfill()` already did.
- `StorageService.object_exists()` (HEAD; only 404 means missing) and
  `StorageService.delete_versions_under(prefix, match=...)` (deletes every
  version and delete marker) are new.
- `delete_generation(permanent=True)` and `empty_trash()` purge
  `web-music/{user}/{task}/` (all versions) before/after removing the row;
  a single-variant purge filters to `ok.*` / `alt.*`.
- Bucket policy (applied 2026-11-30): non-current versions expire after 14 days,
  incomplete multipart uploads abort after 7, `publish/` hides after 7.

## Tests

`platform_api/tests/test_streaming_upload_service.py` covers stored-and-ready
(skip), stored-but-unpackaged (package without re-upload), missing object
(repair), and in-flight dedupe. `test_web_music_delete_generation.py` covers the
version purge on permanent delete, the per-variant filter, and `empty_trash`.

## Notes

- Current objects are never selected for expiry — only superseded versions.
- The 14-day rule is the backstop; with the ingest guard, normal traffic should
  produce one version per key.
