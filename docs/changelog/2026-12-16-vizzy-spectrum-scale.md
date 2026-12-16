# Desktop 2.5.1: make Vizzy spectrum scale and position controls work

**Date:** 2026-12-16
**Surface:** `desktop-electron` (2.5.1)

## Summary

Spectrum items drew through the Canvas2D path renderer, but that renderer read
only imported reference fields. Inspector controls under **Positioning & Size**
were written to the node mapping and then ignored, so dragging **Scale
multiplier**, **Scale**, **X**, **Y**, **Width** or **Height** did not resize or
move the spectrum (the reported "cannot make it smaller" bug).

- `transform.scaleMultiplier` is now the single canonical percent controller
  (reference factor x100), consumed by the path renderer and kept in sync with
  the reference-factor mirror used by the Audio Impact readout.
- **Scale**, **Width**, **Height**, **X** and **Y** now compose onto the
  path-rendered item while preserving imported reference templates/presets and
  the built-in Trap Motion look.
- Manual **Scale multiplier** edits rebase an active Audio Impact range so the
  new size also sticks during playback; undo/redo restores both the scale and
  the automation range.
- Existing studio-project v1 saves migrate their scale controller and
  audio-impact ranges to the new units on open, preserving their rendered look.
- The X/Y sliders expose the reference's 1000-unit stage coordinates (used by
  AI Studio), and the shader fallback uses the same item scale fields.

## Tests

```bash
cd desktop-electron
npm run typecheck
npm test
node scripts/sync-vizzy.mjs --check
```

- Desktop: 64 files / 499 tests passed; AI config: 9 files / 40 tests passed.
- Verified in the packaged Electron editor that Scale multiplier, Scale,
  Width/Height and X/Y change the drawn path bounding box, persistence/undo
  works, playback keeps the resized range, imported presets render unchanged,
  and a saved v1 project migrates without changing its rendered size.

## Deploy / release notes

- Desktop-only; no API, schema, or migration change.
- Package Windows production installer and publish as **2.5.1** (mandatory).
