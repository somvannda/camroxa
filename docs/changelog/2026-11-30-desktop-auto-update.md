# Desktop 2.0.6: scoped force-update and background installer

**Date:** 2026-11-30
**Surface:** `desktop-electron` (updates, title bar, mandatory gate), `platform_api` (public desktop release)
**Branch:** `feat/desktop-auto-update`

## Summary

Two changes to how the Windows desktop updates:

1. **Mandatory updates are scoped to the 2.x line.** The 1.7.1 PySide desktop
   talks to `/api/v3`, the Electron 2.x app to `/api/v1`; the public release
   endpoint now returns `mandatory: false` on `/api/v3`, so a published
   mandatory release can force 2.0.2+ without hard-blocking 1.7.1 users. The
   Electron client also refuses to gate builds older than **2.0.2**, even if
   the server marks the release mandatory.
2. **2.0.6 downloads updates in the background.** `electron-updater` polls the
   platform's generic feed, downloads and sha512-verifies the installer, then
   the title-bar icon shows a ready badge. Clicking it opens a small popover
   with **Restart & install** / **Later**; nothing installs on quit behind the
   user's back. Mandatory releases use the same downloader and replace the
   gate's download button with live progress and a ready button.

## Bootstrap limitation

2.0.5 and earlier have no updater, so they cannot auto-update to 2.0.6. They
still see the JSON manifest gate (2.0.2–2.0.5 can be forced to download 2.0.6
manually). Auto-update starts **from 2.0.6 onward**: 2.0.6 → 2.0.7+ is
downloaded in the background.

## Technical impact

- `platform_api/routers/public_desktop.py`
  - `mandatory` is returned only for `/api/v1` (Electron 2.x).
  - new `GET /public/desktop-release/latest.yml` generates the generic feed
    from the published installer (sha512, size, version, release date); the
    hash is cached by file mtime/size and computed off the event loop.
- `desktop-electron/electron/services/update-manager.ts`
  - wraps `electron-updater`: auto-download, no differential download (the API
    does not host blockmaps), 20 s initial check then every 6 h, state machine
    `idle → checking → available → downloading → ready → installing` (or
    `error`), no auto-install on quit.
- `desktop-electron/electron/services/updates.ts`
  - mandatory floor `2.0.2`; the manifest request now carries
    `client=electron&current_version=<version>` for future per-version policy.
- `desktop-electron/electron/ipc/updates.ts`, `preload.ts`, `src/lib/bridge.ts`
  - `updates:state|install|retry` and an `updates:changed` event.
- `src/features/updates/update-button.tsx`, `update-gate.tsx`
  - title-bar progress/ready popover; mandatory gate shows download progress
    and installs from the ready badge.
- Build: `electron-updater` moved to `dependencies`; `electron-builder.yml` gets
  the generic publish feed; `package-release` passes the per-environment feed
  and `--publish never`.

## Tests

```bash
cd desktop-electron
npm run typecheck
npx eslint electron src tests/unit tests/e2e/update.mjs
npx vitest run                    # 59 files, 467 tests
node tests/e2e/update.mjs         # gate, persistence, withdrawal, ready badge

python -m pytest platform_api/tests/test_public_desktop_router.py -q   # 5 passed
```

## Deploy / release notes

- The client half is safe to ship before the server: a missing `latest.yml`
  leaves the existing manual download gate in place.
- The scoped mandatory policy only takes effect after `platform_api` is deployed;
  until then the single mandatory flag still applies to both API versions.
- Auto-update only works after the installer is uploaded **and published** so
  `/public/desktop-release/latest.yml` can resolve the stored file.
- The installer remains unsigned; SmartScreen will warn until a certificate is
  configured.
