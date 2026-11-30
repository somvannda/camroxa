# Page errors move from inline banners to the notification corner

**Date:** 2026-11-30
**Surface:** `desktop-electron` (shell, Dashboard, Progress, Music, Image, Marketplace, Plan, Settings)
**Branch:** `feat/error-notifications`

## Summary

A failed data load used to paint a full-width red banner above the page (for
example "Unable to load dashboard statistics right now" on Dashboard). The page
now keeps rendering its retained data, and the error is delivered through the
existing top-right notification viewport and the bell history.

The notification system learnt two things to make that safe:

- **keyed toasts** — a polling page updates one toast instead of stacking a new
  one every retry; `durationMs = 0` keeps a load error visible until it clears or
  the page unmounts;
- **toast actions** — an inline banner's Retry (or Dismiss / Open checkout) is
  now a button on the toast and in the notification history.

## Moved from inline banners

| Surface | Before | Now |
|---|---|---|
| Dashboard | full-width "stats failed" banner | notification + Retry, KPI cards stay |
| Progress | `ProgressErrorBanner` above the table | notification + Retry; retained rows stay; error clears on recovery |
| Progress action notices | inline success/warning/danger card | toast (5 s), checkout-style actions supported |
| Progress settings warning | warning line | notification (warning) |
| Music | `MusicErrorBanner` | notification; hard-failure page keeps a neutral Retry card |
| Image | load-error card + action `banner` card | notification + Retry, action errors toast |
| Image metadata warnings | warning lines | notification (warning) |
| Marketplace | combined load/install error card | notification + Retry; install errors toast; neutral empty state when the catalog is down |
| Plan | notice card (including "Open checkout") | toast with an **Open checkout** action |
| Plan credit packs | red error card | notification + Retry; neutral Retry card in the grid |
| Settings (all tabs) | `ErrorBanner` | notification + Retry/Dismiss (one conversion covers profiles, pools, publication, preferences, prompts, Suno) |

## Intentionally left inline

- **Field validation** (`Field`, settings inputs, Progress range error, Music
  date range): the message must stay next to the control that is wrong.
- **Dialogs and panels**: YouTube upload confirm/panel, Image detail save state,
  top-up modal, template dialogs — the error belongs to the open surface.
- **Auth screens**: sign-in, confirmation and licence gates are standalone.
- **Vizzy editor**: its export/render strips live inside the full-bleed native
  surface and are part of that editor's chrome.
- **The mandatory update gate** and the updater badge keep their own dedicated
  UI.

## Tests

```bash
cd desktop-electron
npm run typecheck
npx eslint src tests/e2e/progress.mjs tests/e2e/music.mjs
npx vitest run                    # 58 files, 459 tests

node tests/e2e/progress.mjs       # stale + hard error now assert the toast + Retry
node tests/e2e/progress-retry.mjs
node tests/e2e/music.mjs          # error scenario reads the toast, no inline banner
node tests/e2e/image-marketplace.mjs
node tests/e2e/settings.mjs       # every tab's error appears in the toast viewport
node tests/e2e/account.mjs
```
