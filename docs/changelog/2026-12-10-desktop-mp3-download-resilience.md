# Desktop 1.7.2 — MP3 download resilience

**Date:** 2026-12-10
**Area:** `camxora_python` (PySide6 desktop)
**Status:** implemented; build + release pending

## Summary

A production account was stuck at **Music / Downloading** for its two newest
batches. The server showed both batches complete and returned 20 pending items
(40 files); every `media.camxora.com` URL returned `200 audio/mpeg` with a valid
ID3 payload. The desktop kept re-syncing `downloaded_ok = false` after each
attempt, so the server correctly kept the runs at Music / Downloading.

The Python 1.7.1 downloader was the failing side:

- four downloads in parallel (`_DOWNLOAD_PARALLELISM = 4`);
- a 30-second timeout per file (`_DOWNLOAD_TIMEOUT_S = 30.0`);
- the full 3–6 MB response loaded into memory before writing;
- `_download_file()` returned only `bool`, so the UI toasted "download failed"
  without the timeout/HTTP/disk reason.

On a slow or busy link, four parallel 4 MB requests can exceed the 30-second
budget, so every attempt times out, is retried, and never completes.

## Product impact

- Stuck runs can finish on slow or busy connections instead of retrying every
  track forever.
- Progress tells the user the actual reason when a download still fails
  (timeout, HTTP status, unavailable run folder, no free disk space).
- A failed or interrupted download never leaves a partial `.mp3` that the next
  disk scan could treat as saved.

## Technical impact

`camxora_python/shared/workers/data_workers.py`:

- `_DOWNLOAD_PARALLELISM` is now **2** and `_DOWNLOAD_TIMEOUT_S` is **180 s**.
- `_download_file()` streams `response.iter_bytes()` into a sibling temporary
  file and only replaces the target after the payload is a complete MP3.
- Failed attempts return a `_DownloadOutcome` with a concise user-facing
  message (timeout, HTTP status, non-MP3, empty body, write/disk error).
- `_download_many()` still accepts the historical `bool` return from test
  doubles and normalizes it.
- The missing-MP3 worker checks that the resolved run folder exists after
  `ensure_directory()` and reports an unavailable drive/path immediately.

`camxora_python/features/progress/views/progress_view.py`:

- The Progress notice now appends `MissingMp3DownloadResult.first_error`, so the
  user sees the real reason instead of only "Check the log".

## Files touched

- `camxora_python/shared/workers/data_workers.py`
- `camxora_python/features/progress/views/progress_view.py`
- `camxora_python/tests/test_music_download_coordinator.py`
- `camxora_python/tests/test_missing_mp3_download_worker.py`
- `camxora_python/pyproject.toml`
- `camxora_python/resources/app-version.txt`
- `camxora_python/installer/release-notes.txt`
- `CHANGELOG.md`
- `docs/changelog/2026-12-10-desktop-mp3-download-resilience.md` (this file)

## Migration / deploy

Desktop-only. Bump `camxora_python/pyproject.toml` and
`resources/app-version.txt` to **1.7.2**; rebuild the installer and publish as
the next desktop release. No API, schema, or migration change.

## Tests

```bash
python -m pytest \
  tests/test_music_download_coordinator.py \
  tests/test_missing_mp3_download_worker.py \
  tests/test_run_folder_recovery_worker.py \
  tests/test_missing_mp3.py \
  tests/test_missing_mp3_auto.py \
  tests/test_suno_mp3_download.py \
  tests/test_progress_view.py -q
```

67 passed.

Broader related suite:

```bash
python -m pytest tests -q -k "download or missing or progress or run_folder or music"
```

263 passed, 1175 deselected.

## Follow-ups

- If the production account still fails after 1.7.2, read the new Progress
  notice or the desktop diagnostics upload. A `Run folder is not available`
  message means the configured drive/path is missing; use **Change Run Folder**.
- Consider capping the number of distinct error strings kept in
  `MissingMp3DownloadResult.errors` if future batches surface many causes.
