# AI Visualizer Studio — Camxora-owned editor source

This directory is **owned by Camxora**, not by the upstream Rea/Vizzy editor.

`desktop-electron/scripts/sync-vizzy.mjs` preserves `src/ai/**` when it vendors
a new Rea checkout. The parity checker and the vendored-tree hash exclude this
directory, so AI code changes do not look like upstream drift.

## Rules

- Do not move this code outside `desktop-electron/vizzy`.
- Do not duplicate the renderer, layer engine, spectrum engine, audio engine or
  export pipeline. Import the existing modules.
- All AI mutations must go through the command API planned in
  `docs/electron-desktop/vizzy/05-AI-VISUALIZER-STUDIO.md`.
- Keep AI-wide layout/panel CSS in `src/ai/ai.css`, not `src/styles.css`.
  `index.html` links it after the base stylesheet.

## Planned modules

| File | Responsibility |
|---|---|
| `registry-types.ts` | Capability Registry schema |
| `capabilities.ts` | Build the registry from live node/analyzer/effect definitions |
| `digest.ts` | Pure prompt digest derived from the registry |
| `command-types.ts` | Command batch types |
| `commands.ts` | Validated command executors |
| `transaction.ts` | History group / rollback |
| `validate.ts` | Composition validation |
| `assets.ts` | Asset import and stable URLs |
| `apply.ts` | Live application of streamed stages in one undo group |
| `bridge.ts` | View-side AI host bridge |
| `layout.ts` | AI panel resize and persistence |
| `ui/panel.ts` | Transcript, stage progress, composer and result actions |
