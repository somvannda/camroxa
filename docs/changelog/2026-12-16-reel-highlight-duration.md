# Desktop 2.4.0: highlight reel duration preference

**Date:** 2026-12-16
**Surface:** `desktop-electron` (2.4.0)
**Branch:** `feat/reel-highlight-duration`

## Summary

Every 9:16 reel now uses a highlight length chosen in **Settings -> Preferences**:

- New **Reel duration** dropdown with `10s`, `15s`, `30s`, `60s`, `90s`, or
  **Full song**; default is `30s`.
- The setting persists as `reelDurationSec` (`0` means the full song) through
  the existing `/settings` key-value API. No backend, schema, or migration
  change is required.
- Positive lengths cut the most interesting contiguous window of the song and
  render a reel of exactly that length instead of starting at `0:00`.
- **Full song** renders the whole track from the start. If the selected length
  is longer than the song, the reel falls back to the whole song.

## Highlight detection

New pure module `electron/services/audio-highlight.ts`:

- Decodes the run track to 16 kHz mono PCM with bundled FFmpeg and computes
  0.5 s features: RMS loudness, spectral flux (onsets), low/mid/high band
  energy, and spectral brightness.
- Scores windows using normalized loudness/interest, penalizes quiet gaps, and
  adds a repeat/chorus bonus from self-similarity of downsampled spectral
  vectors (repeated high-energy sections beat one-off loud passages).
- Slides a window of the selected duration, snaps the start to a nearby strong
  onset, and uses deterministic tie-breaking.
- Falls back to `start = 0` on analysis failure or unusable audio.

New `electron/services/reel-highlight.ts` caches the choice by audio path +
size + mtime, extracts a temporary 44.1 kHz stereo PCM WAV excerpt with
FFmpeg, retries from 0 on extraction failure, and cleans up the temp folder
after the render. Analysis/extraction failures fall back safely rather than
failing the batch.

## Pipeline changes

- Reel jobs carry `reelDurationSec` through the shared enqueue types, Zod schema,
  queue payload, snapshot, retry path, auto-video candidate builder, and Music
  pipeline plan.
- The auto-video coordinator reads `reelDurationSec` from `/settings` every poll
  and attaches it to reel jobs only; long 16:9 jobs are unchanged.
- `PipelineRunner.renderOne` prepares the highlight excerpt for positive reel
  durations, forces the render plan (`durationOverrideSec`) to the clip length
  or full source length for `0`, and passes the excerpt path to the hidden
  renderer. The long branch stays on the original audio and template duration.
- Rendered reels are ffprobe-validated for expected duration and resolution
  before the row is marked `done`.
- Retry/force paths keep the queued reel duration for deterministic reruns.

## Tests

```bash
cd desktop-electron
npm run typecheck
npm test
```

- `vitest`: 63 files, 496 tests passed; AI config: 9 files, 40 tests passed.
- New tests cover highlight selection on synthetic audio, full-song/short-song
  fallbacks, settings defaults/patch/validation, auto-video and Music plan
  duration propagation, queue persistence/retry, render-plan override, and
  orchestrator excerpt/cleanup/full-song/output-validation behavior.
- A temporary local integration check generated a real 50 s WAV, extracted a
  10 s highlighted WAV with FFmpeg, verified its duration with ffprobe, and
  confirmed cleanup.

## Deploy / release notes

- Desktop-only; no API, schema, or migration change.
- Package Windows production installer and publish as **2.4.0** (mandatory).
