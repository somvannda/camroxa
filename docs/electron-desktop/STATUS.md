# Implementation Status

> **Updated:** 2026-11-22
> **Worktree:** `G:\Developments\Projects\Camxora Desktop`
> **Branch:** `desktop/electron-v1`
> **Phase:** P1–P8 complete; packaging produces a Windows NSIS installer that defaults to production

---

## Completed

| Area | Evidence |
|---|---|
| Electron/React/Vite foundation | Secure window, typed IPC modules, design tokens, shell, nine routes |
| API client + OpenAPI | Main-process client, 940-path schema, drift check |
| Session storage | `safeStorage`, remember-me, single-flight refresh, saved account summary |
| SQLite store | `node:sqlite`, migrations, templates/projects/jobs tables |
| Media protocol | tokenised `camxora-media://`, CORP/CORS, Range/HEAD E2E |
| FFmpeg | probe, transcode queue, progress/cancel, E2E availability |
| Logging/diagnostics | JSONL, redaction, renderer console/load logging, error boundary |
| CI | Windows workflow: typecheck/lint/test/build/E2E |
| Packaging | `npm run package:win` produces `release/Camxora-2.0.0-setup.exe`; a packaged app defaults to `https://api.camxora.com/api/v1` (unpackaged dev still defaults to localhost) |
| **P1 auth** | Email/password, remember-me, Google OAuth loopback, in-app credits/top-up gate, email-confirmation gate, sign-out, dev/E2E bypass. Free accounts can sign in and buy credits in the app; generation stays gated server-side. A missing channel profile is not a gate |
| **P1 updates** | HTTPS release manifest, mandatory blocking gate, optional update card, download hand-off, unit + E2E coverage |
| **P2 account** | Dashboard (KPIs, weekly chart, quota, activity) and Profile (account, membership, channels, activity) |
| **P2 settings** | Profiles (list/create/edit/delete, allowance, media, YouTube), Publication (visibility, schedule, playlists, metadata), Preferences (FFmpeg, output dir, workers, thumbnails, diagnostics) |
| **P8 settings catalogs** | Descriptions, Structures, Moods (workspace defaults + paired structure + user prompt CRUD), Pools (read-only stats/table/pager) and Suno (bounded defaults); save-all covers all writable tabs |
| **Shell guard** | Unsaved settings block sidebar navigation with a Stay / Discard-and-leave confirm |
| **Shell footer parity** | 40 px footer with Ready, Local/Sandbox/Dev API badge, `v2.0.0`, live credits and profile allowance; auth footer shows env/version only |
| **Update parity** | Checks the platform `/public/desktop-release`, blocks before auth on mandatory offers, persists the gate across restart/unreachable checks and clears it on withdrawal |
| **Device paths** | FFmpeg and Suno output paths persist locally, and FFmpeg resolution prefers the configured binary. Portable backend run keys (`profile\date_album`) and relative image outputs resolve under the Suno output folder, so Open folder, image preview and batch folder creation work from any page |
| **P7 host spike** | `camxora-vizzy://` + loopback, all isolation/WebGL/worker/WASM checks pass; see [`vizzy/HOST-SPIKE.md`](vizzy/HOST-SPIKE.md) |
| **P7 Vizzy host** | Vendored Rea editor served from `camxora-vizzy://`, sandboxed `WebContentsView`, native open/save, crash recovery, shell strip; see [`vizzy/INTEGRATION-STATUS.md`](vizzy/INTEGRATION-STATUS.md) |
| **P7 template library** | All 91 templates staged with a manifest (`vizzy-library/`, 263.4 MB), safe slug-only reader, thumbnails allowed through `camxora-media://`; the editor's Creations browser lists and previews all 91, and `test:e2e:library` imports **91/91** with 0 skipped and exports one to a validated MP4 |
| **P7 pipeline contract** | Validated `pipeline.json`, conservative binding detection, run-input application, atomic video-template store with PNG thumbnails, render-plan builder |
| **P7 template pickers** | Profiles selects saved long/reel templates and persists `video_template_id`/`reel_template_id` with the profile; the full saved-template list lives in the same card; shell-only list/read/delete IPC |
| **P7 export + renders** | Native export through the editor's exporter, chunked to `renders/`, progress/cancel, inline Renders panel with confirmed delete; `vizzy-export` E2E |
| **P7 save + render templates** | One-click “Save template” dialog that writes the whole snapshot and auto-detects every binding; the same dialog can save a **new** template or overwrite an **existing** one in place (id/createdAt kept, whole folder replaced); saved-template rail with preview/render/delete; a saved template renders a real 1080p MP4 with the run audio; `candy-wave` also completed save → render at 640×360/60. **The dialog is tabbed**: “Template” shows live counts for layers, objects, global effects, spectrum nodes + spectrum layers, particles, analyzers, automations (+ groups), media nodes and assets from the snapshot being saved; “Export settings” is a full editor (encoder, resolution, fps, format/codec, bitrate, CRF, x264 preset/profile, audio) sharing the Export rail's option lists. Saving stores that profile in `pipeline.json`, so a template can be tuned and saved in one step; start/end are never written and every render follows the song. The rail resets per composition (`projectRevision`), and the captured aspect is validated against the template kind |
| **P7 merge groundwork** | FFmpeg concat planning (copy/re-encode), escaped list files, timeout/cleanup and long/reel output naming |
| **P7 queue groundwork** | Durable `pipeline_jobs` queue with dedupe/retry, next-item API, and a sequential runner with failure isolation, stop and merge hooks |
| **P7 batch orchestration** | Offscreen Vizzy render host (hidden `BrowserWindow`, dedicated `vizzy-render` partition) shared export session, template→plan→audio+background→export→ffprobe→merge orchestrator, `pipeline_*` IPC, durable batches; **auto-video coordinator** polls Progress every 12 s and starts long/reel branches independently with the generated 16:9/9:16 background; Progress “Video pipeline” table with real Cancel/Retry/Reveal; `pipeline-batch` E2E (no `/vizzy` open); reel 1080×1920 verified |
| **P7 output layout** | Pipeline renders write beside their audio in the downloaded run folder under the configured Suno output directory (`<song>.mp4`, `<song>-reel.mp4`), never the managed `renders/` folder. The merged file is `<album><MMDD>.mp4`; a second merge on the same day becomes `<album><MMDD> (1).mp4`. Editor/manual exports still use `renders/`. Run background/logo bindings clear the template's `assetId`, so the generated image is used instead of the template's bundled texture |
| **P7 render accuracy + speed** | Audio length comes from decoding the track (ffmpeg null muxer), not the container estimate: Suno MP3s carry no Xing header, so ffprobe calls a 4:27 song 4:55. Verified renders end on the real last sample (221.64/261.84/267.24 s tracks → 6649/7855/8017 frames; the 3-track merge is 750.69 s). **The encoder selection is now honoured**: the host export used to hardcode the wasm encoder for every MP4, so WebCodecs never ran and NVENC stayed idle. With WebCodecs actually running, a 252 s 1080p30 song rendered in **58.3 s** (engine `webcodecs`, 4.3x faster than realtime) versus 1,045 s on the old wasm path — ~18x faster. Benchmark on trap-motion: wasm 166 ms/frame vs WebCodecs 41 ms/frame at 1080p (37.8 ms at 720p/360p), with the FFT tick down from 34 ms to 0.3 ms during export. Saved-template looks are preserved; only bound background/logo/palette nodes change. **Decision (2026-11-24): keep 1080p30 for long and reel.** 720p stays available per template through Export + “Use the current Export settings” |
| **Music Simple mode** | Simple mode is prompt-only: no content pools, moods, structures, titles or lyrics are generated locally. Camxora names only the album (needed for run folders); Suno Description mode writes the title and lyrics from the selected description. The callback copies Suno's title/lyrics onto the song before image jobs; retries resubmit the description. Simple batches store no mood id. Covered by `test_batch_service.py` and `test_generation_service.py`. Verified end-to-end on sandbox (2026-11-26): a 3-song description batch produced three distinct Suno tasks and Suno's titles/lyrics landed on the songs with no mood; the batch response and history rows now echo `structure_mode`, and a missed webhook no longer loses the title because the reconciler persists it. **Live on production since commit `47622e8`** |
| **Music channel pairing** | The Primary/Secondary selection is saved in `/settings` (`primaryProfileIds`, `secondaryProfileIds`) on every toggle and restored on launch; a background refresh can no longer re-seed stale channels. `tests/e2e/music.mjs` restores a saved pair, changes it, asserts the PATCH, and reloads |
| **Image previews** | The Image page reads a local output first, then falls back to `GET /image-jobs/{id}/output` (session auth) for AI outputs that only exist on the server/B2. Fetched bytes are cached at the portable run path under the Suno folder, so the auto-video coordinator can reuse them as backgrounds |
| **P8 settings catalogs** | Descriptions, Structures, Moods (workspace defaults + paired structure + user prompt CRUD), Pools (read-only stats/table/pager) and Suno (bounded defaults); save-all covers all writable tabs |
| **P4 downloads** | Main-process coordinator (`download-coordinator.ts` + `download-targets.ts` + `download-io.ts`, `electron/ipc/downloads.ts`): 12 s/4 s polling, bounded concurrency, atomic temp→rename, 3-attempt backoff, dedupe, skip-if-present, cancel/pause/retry/reveal, completion sync; Progress shows live bytes and real actions; unit + `downloads` E2E |
| **Manual YouTube upload** | Ported 1.7.1 flow behind an explicit Progress action: access token → `POST /publish/jobs` → resumable `videos.insert` (chunks, 308 resume, retry) → `/youtube/uploads/report` → `/publish/jobs/{uid}/complete`; playlist, cancel, retry and readable disable reasons. Auto-Upload stays disabled |

### Verification

```text
npm run typecheck      PASS
npm run lint           PASS
npm test               397/397 PASS
python -m pytest platform_api/tests/test_generation_service.py \
  platform_api/tests/test_callbacks_router.py platform_api/tests/test_batch_router.py \
  platform_api/tests/test_batch_preflight_credits_only.py \
  platform_api/tests/test_music_downloads_router.py            PASS (93)
npm run build          PASS (shell bundle unchanged; pages split)
npm run vizzy:parity   PASS (59 decompile files; only 4 intentional patches + 3 host shims)
npm run test:e2e       PASS (18 suites incl. downloads, auto-video, pipeline-batch and youtube-upload)
node tests/e2e/settings.mjs PASS (8 tabs, prompt CRUD, pools pager, Suno bounds, save-all order)
node tests/e2e/youtube-upload.mjs PASS (job, 3 chunks resuming at 308, report, complete, link,
                                      cancel, quota failure + /retry, Auto-Upload disabled)
npm run api:check      PASS
npm audit --omit=dev   0 vulnerabilities
npm run package:win    PASS (`release/Camxora-2.0.0-setup.exe`, 515 MB)
node tests/e2e/packaged-smoke.mjs PASS (packaged app boots with no env overrides:
                                      production API + portal, release build, login page)
```

P8 was merged after the settings suite passed; the branch’s only extra requirement was the
`vizzy-dist` bundle used by the full chain.

E2E screenshots: `desktop-electron/artifacts/` (dashboard/profile success, empty, error; login; auth gates; settings; vizzy shell/editor, library, save dialog, templates, rendered preview; batch progress/complete).

The Vizzy editor bundle is not committed. Build it once with `npm --prefix vizzy ci` then
`npm run vizzy:build` (or `npm run vizzy`); `vizzy-dist/` is required for `test:e2e` and
packaging.

## Brand alignment

The desktop now uses the real camxora.com brand assets and tokens:

- original `camxora-logo.svg` in the title bar and auth frame (no letter tile);
- Inter Variable (bundled) + Niradei for Khmer;
- Font Awesome 6 solid icons (replacing Lucide);
- `#070a13` page / `#0a0d18` sidebar / `#0f1322` panels / `#181f36` controls;
- `#a855f7` accent and the `#7c3aed → #a855f7` brand gradient for the primary CTA and mark;
- camxora.com type scale (11–30 px, 28 px page title) and 34/36/44 control heights;
- 256 px desktop sidebar.

The web's glass/blur treatments are intentionally not copied onto chrome; the gradient is
reserved for the logo and the one primary CTA.

## Open API gap

`/licenses/validate` is **not present in the current `platform_api` OpenAPI**. The account pages
degrade to `null` and fall back to `/users/me` + `/stats/dashboard`; plan expiry will show
“Not provided” until the endpoint exists or the licence fields move to an existing endpoint.
This is a backend contract decision, not a renderer bug.

The music **history** payload (`MusicHistorySong`) exposes output folders and
`downloaded_ok/alt` but **no per-song download URL**, so Music does not get a Download action:
the shell can only reveal a file that already exists. The download queue
(`/music/downloads/pending`) is the only source of download URLs. Completion is acknowledged
through `POST /music/downloads/sync`, which exists in the contract and matches 1.7.1; a
download URL therefore never needs the session token.

## P4 download coordinator

| Concern | Implementation |
|---|---|
| Entry points | `electron/ipc/downloads.ts` (shell-only `list`, `start`, `stop`, `retry`, `cancel`, `reveal`, `downloads:changed`), started at app boot, stopped in `before-quit` |
| Files | `download-targets.ts` (containment + URL guard, pure), `download-coordinator.ts` (state machine), `download-io.ts` (part file → rename) |
| Renderer | `use-download-queue.ts` (5 s visible poll, hidden-aware, single-flight, change events), `download-queue.tsx` (live bytes, retry/cancel/reveal/pause) |
| Output | Device Suno folder, else `<userData>/downloads`; `..`, absolute escapes and folder targets are rejected |
| Concurrency / retry | 2 (max 3); 3 attempts with 0.75 s/2 s backoff; permanent errors for 404/410, 401/403, unsupported URLs |
| Dedupe | `task_id::role`; repeated pending items and existing non-empty files are never re-downloaded |
| Measured (`downloads` E2E) | 4 real files written with exact bytes; repeated item fetched once; 500 retried 3× then manual retry succeeded; cancel left no `.part`; traversal target never fetched; 4 completions synced |

## Merge history

- `10993c2` foundation
- `a7892b3` Vizzy host spike
- `6fdaef8` media range/CORS verification
- Auth merge (`c771a18`) — Google OAuth + bootstrap gates
- Account merge (`ed6a7d5`) — Dashboard + Profile
- `a982e63` brand alignment
- Wave 2: Progress `8d52316`, Music `950ae2b`, Image/Marketplace `4282787`
- `e908a88` Font Awesome sweep + lazy routes
- `e25f67e` mandatory update gate
- `886d82d` window title/build stamp
- Settings merge `9c2b788` (`b568624` on `desktop/settings`)
- `1e70f6a` Settings brand sweep + settings E2E in the chain
- `9f8aac7` shell unsaved-navigation guard
- `b80c649` device-local FFmpeg/Suno paths
- `652e6aa` template library audit
- Vizzy merge `0bd869d` (`df46fe8` … `f999121` on `desktop/vizzy`)
- `c80dabc` …, `3c3f033` 91-template staging + reader
- `0941d40` pipeline contract, `943f027` video-template store, `c32e438` run bindings
- `653a34c` creations-layout staging, `ef60e25` library served to the editor (91 browsable/previewable)
- `2cd7e14` per-profile template pickers, `5d907cd` pipeline render plan
- Export merge `2b0cc7b` (`208da89` + `1291682` on `desktop/pipeline`)
- `8009d68` 91-template import matrix, `8af3ef7` FFmpeg merge groundwork
- `f13aabc` pipeline queue, `1a427ae` sequential runner
- `a5a0afa` real FFmpeg merge test, `a090213` library export matrix
- Templates merge `6881f13` (`e707508` … `581779f` on `desktop/templates`), `ab09985` strip fit
- Batch merge `21b4fe3` (`cdad89e` + `258330f` on `desktop/batch`) — offscreen render host,
  orchestrator, pipeline IPC, Music trigger, Progress table, `pipeline-batch` E2E
- P8 merge `4c7fb96` (`f2bc591` + `56174ae` on `desktop/settings-p8`) — five Settings tabs
- Downloads merge `c83238f` (`dd06f71` on `desktop/downloads`) — coordinator, live Progress,
  `downloads` E2E
- Upload merge `1bfcaae` (`6764b83` … `f08a8e3` on `desktop/youtube-upload`) — manual YouTube
  upload, resumable transfer, cancel/retry, `youtube-upload` E2E

## Remaining

- P1: startup/bootstrap polish only.
- P4: the download coordinator is merged and writes real audio, with live Progress and completion
  sync. Music has no per-song Download action because the history contract exposes no URL (see
  “Open API gap”); folder reveal remains the honest action for existing files.
- P7: editor, library, templates, render, Renders, batch orchestration and the **manual YouTube
  upload** are merged; Auto-Upload stays disabled exactly as 1.7.1.
- Upload risk: the resumable path is verified against a local fake Google endpoint, not real
  Google credentials or a live daily quota. A real-channel smoke test is still required; the UI
  reports provider refusals verbatim and never retries a refusal automatically.
- P8: all eight Settings tabs are merged.
- P9: installer/signing/clean-VM gate, the update install helper, and the 91-template
  bundle-size decision.

### Settings follow-ups

- Diagnostics prepare a local reference; upload is not enabled.
- No IPC yet to measure/clear the analysis cache.
- `PUT /profiles/{id}` treats `null` as “leave unchanged”, so logo/cover and template ids
  cannot be cleared; replacing a template works.
- Prompt CRUD is user-scoped: `/prompts/me/{descriptions|structures|moods}`. The
  `/prompts/{kind}` and `/prompts/{kind}/user-prompts` routes are admin-only (AdminUserDep), so
  the desktop Settings tabs cannot use them. Workspace selectors use
  `/prompts/{kind}/workspace`.
- `/prompts/me/*` writes archive the row; the list refreshes from the server, so the desktop
  never assumes a hard delete.
- `/content-pools/stats` reports only `total`/`unused` per pool. There are no per-user
  ownership counts, so the Pools tab shows “Account-wide” and explains editing is in the Admin
  Portal.
- `/settings` is an untyped key/value map. Suno bounds (version list, timeout, retries, merge
  group) are enforced by the desktop; the server accepts any value the client sends.

## Merged pages

| Page | Status |
|---|---|
| Dashboard | Merged — credits-only KPIs, weekly chart, credit wallet, grouped activity, fixture E2E |
| Profile | Merged, fixture E2E — identity, member since, role, desktop access, credits & usage, profiles, live activity |
| Plan | **Merged** — credit packs, hosted checkout, top-up history |
| Progress | **Merged** - filters, stats, desktop-parity 11-column table with local render/merge progress folded in, right-hand detail, manual recovery, polling, 200-row E2E; render timing is stored per job (`started_at`, `elapsed_ms`, probed `duration_sec`, `frames`) and shown in the Video cell (`Merged · 44m 36s`, `Ready to merge · …`), the Stage timeline (`3/3 rendered · 44m 36s`) and a per-video “Rendered videos” list (`4:27 · 8,017 frames · Rendered in 14m 52s`, live `Rendering 68% · 9m 12s`); the row detail's Stage timeline also folds the local pipeline queue (row badge, stage field, Converter/Merge steps and merged-video path), so an album that is already merged never still reads “Converter · Queued” or “No pipeline stage reported”; the Merge step ranks as `merge` as well as the API's `merger`, and YouTube stays pending until an upload succeeds; full Python-parity row menu: open run/manual folder, copy batch ID/album, retry failed drafts/Suno, retry images, download missing MP3s, change run folder & resume, force regenerate, repair missing/broken MP4s, regenerate one track, continue/cancel/retry video render, reveal rendered video, YouTube upload/URL; the second queue table only appears for orphan renders; **Download queue** driven by the shell coordinator; **manual YouTube upload** (confirm → resumable → report → link, cancel/retry, Auto-Upload still off) |
| Music | **Merged** — composer, draft/polish, channels, automation/cost, generate fan-out, polling, 9-column history; **Simple mode** (Description + Songs per batch only); “Render videos” queues the profile’s saved template for ready songs |
| Image | **Merged** — queue, previews, prompts, retry/clear, 4 s polling |
| Marketplace | **Merged** — catalog, filters/search/paging, install/reinstall, archive safety, legacy policy |
| Settings | **Merged** — all eight tabs: Profiles, Publication, Preferences, Descriptions, Structures, Moods, Pools, Suno; template pickers and deep link |
| Vizzy | **Merged** — real Rea editor in a `WebContentsView`, `camxora-vizzy://`, native open/save, crash recovery, shell strip, templates, native export, renders, offscreen batch rendering |

Branding is aligned to camxora.com: original logo, Inter/Niradei, Font Awesome, #070a13 /
#0f1322 / #a855f7 palette, 28 px page titles, gradient primary CTA. Pages are lazy-loaded; the
shell chunk is ~333 kB (103 kB gzip).

## QA round (2026-11-19)

- Settings uses horizontal tabs instead of the vertical rail; the immediate-action note moved
  below the tab strip.
- Music's **Simple mode** is a checkbox inside Run settings (not a separate page). When it is on,
  only Description and Songs per batch shape the generation; the Song card and the generation
  options are hidden. The batch posts `structure_mode: "suno"` with no structure/mood and default
  language/creativity. Automation stays visible and is honoured in both modes.
- Automation labels/order: Music, Image, Video (16:9), Video (9:16), Merge Video, YouTube Upload
  (disabled). One Generate button; the separate "Render videos" action is gone.
- Primary/secondary channel lists are exclusive in both directions and a single profile is never
  preselected on both sides.
- Vizzy forces a first frame after `did-finish-load`/ready; the strip shows `Starting…` until the
  editor reports ready.
- Music History matches the Python desktop table: No, Album 1, Album 2, Title, Description,
  Structure, Mood, Primary Channel, Secondary Channel, Suno, Run date, grouped under a batch
  separator with channel pair, albums, song count, run date and generated time. Rows still load
  the composer; each channel keeps its folder button.
- All credit displays use at most two decimals (`formatCredits`) instead of raw micro-units or
  three-decimal `toLocaleString` output — footer, dashboard wallet/KPIs, Profile, Plan packs,
  top-up and the QR modal.
- Image parity with the Python app: Clear Filters, Deselect, per-kind source selectors in the
  preview cards, Manual Generation (regenerate the selected job, or create a today row through
  `/image-jobs/manual-generate`), a right-click row menu (Open output/folder, Retry or Regenerate
  background, thumbnail or both), and double-click to open a preview or queue job (failed jobs
  retry instead, like the Python app). Preview headers expose an output-folder button.
- Dashboard is credits-only and compact: six KPIs (balance, spent, songs, images, videos, uploads),
  a credit wallet card (granted/spent/remaining, exports, uploads, last export), a weekly chart
  with a labelled shared axis, and a grouped recent-activity timeline. Plan, song quota and image
  quota are gone.
- Profile matches: Account, Credits & usage (balance, profiles allowance, spend, counters),
  Channel Profiles, Activity at the same compact density.
- Progress is denser (accent stat cards) and shows the selected run's detail in a sticky right
  column from 1600 px; below that it sits under the table so all eleven columns still fit at 1440
  and 1280. The old visible/loaded/downloads summary line is gone.
- Window: 1440×900 by default, minimum 1280×800.
- `npm run dev:sandbox` runs the dev app against the sandbox API
  (`https://api.sandbox.camxora.com/api/v1`) and portal (`https://app.sandbox.camxora.com`).
- Profile is identity + work, not repeated stats: member since, role, desktop access,
  top-up/manage shortcuts, credits & usage, channel profiles, and a live activity feed.
- New **Plan** page (`/plan`, titled “Buy credits.”) matches the production pricing cards:
  credits/price headline, total songs, extra value vs the base pack, 30-day validity, instant
  delivery, “Most popular” on Medium, a “Every pack includes” strip, and one “Buy {pack}” action.
  Billing activity reads `credits/history`, converts micro-units to display credits, hides zero
  rows and humanizes ledger types. Buy opens a compact **in-app ChmabaPay QR modal** (340 px):
  the KHQR payload is rendered natively via Chmaba's SVG renderer inside our Dialog, with no
  provider page and no scrolling; the app polls `/topups/payments/{id}` and closes it when credits
  land. A webview is only a fallback if a provider returns no QR payload.
- Sidebar groups: **Overview** (Dashboard), **Create** (Progress, Music, Image, Vizzy),
  **Discover** (Marketplace), **Account** (Profile, Plan, Settings).
- The header update icon only appears when an update offer exists, matching the Python desktop;
  no manual "check for updates" control.
- Progress table matches the desktop's operational scan: Run Date, Channel, Album, Stage,
  Progress, Music, Image, Video (Render), Merge, YouTube, Updated. The stage percent is shown with
  a bar; status/notes live in the detail panel.
- Notifications: toasts float top-right on an opaque card; the title bar has a bell with
  unread count, history, mark-read and clear, plus an update button.
- Vizzy clears stale load errors when the editor becomes ready and ignores aborted navigations,
  so the red "could not be loaded" banner no longer appears after a successful load.
- Vizzy is embedded as one app: the editor's own topbar/status line is hidden, the canvas sits in
  a bordered frame, and the shell strip uses compact, grouped actions — New / Open / Save project
  (file), Export / Save as template (output), Templates / Renders (rails), Close (stop). Each
  action has a tooltip stating its purpose. The editor UI itself uses Camxora's navy surfaces,
  Inter stack, purple accent, rounded controls and blue/purple timeline tints; its left rail is
  now a horizontal Composition/Analyzers/Effects/Automations/Media/Projects/Lyrics bar directly
  under the Vizzy strip. Notifications on `/vizzy` stay inside the 48 px strip so the native
  editor view cannot cut them off.
- Free accounts land on a full-page native **top-up** surface, not a portal or webview: pack grid,
  one click creates the ChmabaPay KHQR and shows it natively, with “I’ve paid — check access” and
  “Use a different account”. The top-up page and Plan page share the same `CreditPackCard`
  (Most popular, credits/price, songs, extra value, validity, instant delivery), so packs read
  the same everywhere. The login fallback now asks the user to sign in instead of opening the web
  billing page. The sandbox API was hotfixed (auth/desktop_access) and restarted so free accounts
  can authenticate for this flow; generation remains paid-gated.
- Vizzy Export mirrors the editor's own Export dialog field-for-field: encoder (WASM /
  WebCodecs), the full resolution list, 24/30/60 fps, H.264/VP9/VP8, bitrate, CRF, preset,
  profile, audio bitrate, start/end and the estimated size, with the same defaults (60 fps,
  height-based bitrate). It reads the **live** composition duration when it opens, so a loaded
  track exports its full length instead of the 12-second default. The export framebuffer is
  pinned while rendering, so opening a rail/status strip or resizing the window mid-export can no
  longer corrupt a long 1080p file. The validated output lands in Camxora's `renders/` folder.
- Batch/offscreen renders go through the same Vizzy `runExport` with the same defaults (height
  based bitrate, CRF 20, veryfast/high, 192 kbps) and the pinned framebuffer. FFmpeg is used only
  for probing and the final merge — never as a second renderer.
- A Vizzy route change only hides the live editor; unsaved layers, undo history and the loaded
  audio survive when returning. **Close** or window close still stops it, and hidden views are
  throttled and stop preview audio.
- The Spectrum inspector's **Spectrum layers** group and every Layer 1/2/3 row collapse again
  (the group had no click handler and `.layer-controls { display:flex }` overrode `[hidden]`).
- Settings → Profiles owns the saved video templates: long/reel pickers plus the full template
  list with thumbnails, kind and selected state. Templates save with the profile; Publication no
  longer duplicates the pickers.
- Weekly Usage now draws monotone cubic curves (no square steps, no zero overshoot) with the same
  labelled axis and point markers.
- Shared control primitives (`Field`, `Input`, `Select`, `Checkbox`, `Range`) now back Music,
  Settings, Progress, Image and the Vizzy export menu, so heights, focus rings and disabled
  states match everywhere.
- Controls are real library components: `Select` is a Radix listbox, `Checkbox` is a Radix
  checkbox with a check icon, and `DatePicker` is a custom month calendar (no native browser
  picker). Empty dates are allowed for optional filters.
- Onboarding is gone: any confirmed account reaches the app even with zero channel profiles.
  Free/unpaid accounts can authenticate, but the shell stays closed behind a **top-up modal**
  (packs + hosted checkout). "I've paid — check access" refreshes the entitlement; generation
  remains blocked server-side until credits exist.

- Local DB drift: `platform_db` had an `alembic_version` revision from a diverged checkout, so
  migrations 175-211 never ran and `/progress` 500ed on `batches.auto_upload_youtube`. The local
  database was repaired in place (schema + representative pricing seeds) and stamped to `211`.
  This is a local-only repair; a fresh DB should come from `alembic upgrade head`.

- Every effect pass now composites the way the reference does: `getBlendingParams()` gives
  `CustomBlending`, src `ONE`, dst `ONE_MINUS_SRC_ALPHA` (`ONE`/`ONE` for a perspective layer), so
  a pass that writes alpha 0 still contributes RGB. `NormalBlending` multiplied that RGB away and
  cost `abnormal` 81.06 -> 45.2 against its reference; a 20-row A/B across blur/glow/alpha chains
  moved by at most 0.3 (rebecca 32.77 -> 30.27), so nothing regressed. The change lives in
  `scripts/sync-vizzy.mjs` and survives a re-sync.
- Parity note (reference-limited, not renderer): `retro`'s VHS Overlay does render - the audit
  clock 10.909 lands on a dim frame of the clip (Chrome presents 10.875) where the reference's
  10.820 lands on the bright one; at the reference's clock the band matches. `manga-phonk` and the
  rest of the top of the fail table carry the harness's own "ref 3x / stale ref vs capture
  tooling" flag; a 480px shift/scale search finds no registration gain there, so their residual
  is reference capture, not the compositor.

- Simple-mode deploy state (2026-11-26): **production is live on `47622e8`** (one verified commit of `origin/main`; API health and DB schema checks passed, nginx TLS verified, deploy record written). Production now returns `structure_mode` in the batch response and history, routes Simple batches to `execute_simple_batch`, and reconciles Suno's title/lyrics even when a webhook is missed. Sandbox runs the same commit. Two sandbox-only gaps remain, neither affecting production: `musicapi.sandbox.camxora.com` is an older build that rejects description mode (`prompt is required.`) and its redeploy needs the `MUSICAPI_COOKIE_ENCRYPTION_KEY` that encrypted its stored Suno accounts; and the provider callback is rejected there with 403 because `PLATFORM_SUNO_CALLBACK_ALLOWED_IPS` is unset, which the reconciler fallback now covers.

- Particle motion is now frame-rate independent. The reference adds the audio impact to a particle field's `cumMult` once per rendered frame, so a 30 fps pipeline render accumulated half the audio-driven motion of the 60 Hz preview (`Bass Drive`/`Bass Reactor`, 7,195 instances with a `-2.46` impact multiplier): the exported field drifted from what the editor showed. The accumulation (and the impact smoothing) now scale by `delta * 60`, so 60 Hz output is unchanged and a 30 fps frame advances twice; `Particle Lines` spawn probability is per second for the same reason. Verified by replaying the saved Bass Drive template with its song for 2 s at 60 Hz and at 30 fps: the two fields now match. The change lives in `scripts/sync-vizzy.mjs`.


- Desktop release (2026-11-28): **2.0.0 is published as an optional update** in production and
  sandbox (`desktop.software_update.mandatory=false`), and 1.7.1 stays downloadable on both. The
  installers are built by `desktop-electron/scripts/package-release.mjs --env production|sandbox`,
  which bakes the platform endpoints into the main bundle with esbuild `define` (the sandbox
  installer talks to `api.sandbox.camxora.com` with no runtime env). Both uploads were verified by
  remote sha256 against the local build.
- 2.0.0 replaces a 1.7.1 install instead of sitting beside it. `resources/installer.nsh` removes
  the legacy Inno Setup app in `customInit`. The real key is
  `{A7C2E8D1-4F19-4B6A-9C31-CAMXORA2026}}_is1` (Inno only unescapes the opening braces of
  `AppId={{...`), read from HKLM 64/32 and HKCU with a fallback to `%ProgramFiles%\Camxora`. The
  first build used a key that never existed and would have left both apps installed.
- Upgrade verified on Windows without a reinstallable 1.7.1 (UAC cannot be answered from this
  session): a stub uninstall entry under that exact key was registered, the real 2.0.0 installer
  ran silently, followed the `QuietUninstallString`, removed the entry, and installed
  `Camxora 2.0.0` per user (`%LOCALAPPDATA%\Programs\Camxora`) with no `Program Files` copy left.
- The website `/download` page lists the live 2.0.0 plus an "Older version - 1.7.1" block, and is
  deployed on sandbox and production. The production deploy was path-scoped to `website/` (tarball
  + server build + `camxora-website` restart, the same pipeline as the sandbox script) because the
  only non-website diff between the live API (`47622e8`) and `origin/main` is `musicapi/`, which
  must not be touched.

- Template onboarding (2026-11-28, shipped inside the same 2.0.0 installer): installing a
  marketplace item now writes `pipeline.json` into the staging folder before the atomic move, so the
  item appears in the Studio template picker (and auto-video) immediately instead of only on the
  Marketplace page. Delete in Studio removes the marketplace record; the picker accepts
  `preview.*`/`cover.*`/JPEG/WebP thumbnails; native-format bundles still install and stay
  marketplace-only. Two bundled starters (`Neon Spectrum` 16:9, `Neon Reel` 9:16, from
  `desktop-electron/starter-templates`, shipped as an extraResource) are seeded on first launch
  behind a `.starter-templates-seeded` marker, so a fresh install is never an empty picker.
- Because 2.0.0 was re-cut rather than bumped, the version now describes two binaries. The published
  `Camxora-2.0.0.exe` is sha256 `1f0f5f3da9eef3cf28d91016b1ff7a33a9b35332edf0d2fee7dc3e30be35f638`
  (production) and `55c8860a14087eb081045cb75b090548dc641627a57884390a910de9a996e7dc` (sandbox,
  endpoints baked). The live release config was not re-published; installed 2.0.0 builds are not
  offered a rebuild (the updater only offers strictly newer versions), so anyone already on the old
  2.0.0 has to reinstall by hand.

- Production API latency (2026-11-29): the box and the network were healthy (load 1.1 on 6 vCPU, no
  restarts, no OOM, 99.46% Postgres cache hit, 0 nginx upstream timeouts, 46 ms RTT), but API p90 was
  21 s and p95 79 s over 29,476 requests. Cause: two uvicorn workers and `/api/v3/public/streaming/home`
  rebuilding its payload per request - `_decorate_tracks`/`_decorate_album` resolved the storage
  config from the DB and built a new boto3 client for every cover (24 rows), so 12 concurrent
  requests pinned both workers at 100% CPU and queued everything else. Fix: `TTLCache` with
  single-flight now caches the public home/albums/genres payloads for
  `STREAMING_CATALOG_CACHE_TTL_SECONDS` (default 45 s, in-process), the catalog service resolves the
  storage config once per request, and `StorageService` memoises its boto3 client. Workers go from 2
  to 4 (production deploy env `API_WORKERS=4`); the deep `/health` fan-out is unchanged, so uptime
  monitors should watch a cheap route instead.

- 2.0.0 re-cut again (2026-11-29, commit 40b59f0): the boot splash uses the real Camxora mark
  (`src/assets/brand/camxora-logo.svg`, inlined by Vite) instead of a hardcoded "C" tile, and manual
  image-source runs pick a free folder on the desktop (`files:list-dirs`, `2026-11-29`, `_02`, �)
  instead of reusing one. Published installers now hash
  `7e940a2549f9c9627f21065f27137822c5220e909ab916d8310a1074c6f8fe1e` (production) and
  `47feba8580675d255a27d34199243b82e9d3972a6e481c692517e2c82064bbb6` (sandbox), superseding the
  earlier 2.0.0 hashes. Still an optional update and the same URL; installed 2.0.0 builds are not
  offered a rebuild, so this only reaches new downloads.

- Public catalog cold build (2026-11-29, 52fae2a): the cached payload still cost ~0.43 s to build per
  worker (queries 215 ms, cover decoration 298 ms) and every worker paid it on the first request
  after a restart. A background task now builds home/albums/genres ~5 s after startup, and cover
  decoration runs with `asyncio.gather` instead of one presign at a time. Live timings after the
  deploy: `home` 12-21 ms, `albums` 9-24 ms; all four workers log "Public catalog cache warmed".

- Album names kept repeating because the avoid list was always empty: `_recent_album_names` used
  `($2 || ' days')::interval`, asyncpg passed an int, PostgreSQL answered `DataError`, and the
  helper swallowed it and returned `[]` (verified live: 0 names for a real user). The query now uses
  `make_interval(days => $2)` and the generator re-reads recent names itself, so back-to-back
  batches in one submission see each other. Live check after the deploy: 42 recent names returned.
  The offline fallback also drops JSON literals, so a description can no longer become
  "Neon Pulse JSON". `GET /livez` was added as a cheap probe (no providers, no DB) for uptime
  monitors that were timing out on the deep `/health`.

- "Unable to load progress rows ... stale" (2026-11-29): `GET /api/v1/progress` had no index on
  `(user_id, batch_id)` for `songs`, `suno_tasks`, `image_jobs` or `batches`, so every poll ran
  sequential scans (songs alone: 141 ms over 12k rows). With the desktop polling every few seconds
  the endpoint measured p50 1.3 s, p90 6 s, 13 requests over 20 s (max 400 s in the pre-fix spike),
  and slow polls tripped the client's timeout and showed the retained-rows banner. Migration 212
  adds `idx_songs_user_batch`, `idx_suno_tasks_user_batch`, `idx_image_jobs_user_batch` and
  `idx_batches_user_created`; the songs lookup now runs as an index-only scan in ~4 ms (17 ms with
  the batch subquery), suno tasks 6 ms, image jobs 3 ms. Alembic is at 212 on production.

- Sandbox musicapi repaired (2026-11-29): the sandbox platform API was silently pointed at
  **production** musicapi (`PLATFORM_SUNO_API_BASE_URL` unset, so the default applied), and the
  sandbox musicapi itself was an old build without `gpt_description_prompt`. The current musicapi
  (72426b9) is now deployed there (`--api-only`), the service is healthy, its session keep-alive is
  running, and `PLATFORM_SUNO_API_BASE_URL=https://musicapi.sandbox.camxora.com` is set in the
  sandbox platform `.env` (backup kept as `/tmp/platform_api.env.bak.*`); effective config verified.
  The "missing MUSICAPI_COOKIE_ENCRYPTION_KEY" blocker was a deploy-script naming issue: the service
  already had `COOKIE_ENCRYPTION_KEY`, `JWT_SECRET` and a working `DATABASE_URL`, and its DB role
  was fine. Sandbox platform_api still runs an older build (no `/livez`, no catalog cache, no
  album-avoid fix), so a sandbox platform deploy is the next fidelity step if needed.

- Sandbox platform_api now matches production (2026-11-29, f7ef8d9): `/livez` 200 in 29 ms, four
  workers log "Public catalog cache warmed", `_recent_album_names` returns the sandbox history (5
  names), alembic is at 212 with all four progress indexes, and the effective Suno base is
  `https://musicapi.sandbox.camxora.com`. The sandbox deploy template
  (`scripts/deploy/camxora-sandbox-remote.sh`) hardcoded `PLATFORM_SUNO_API_BASE_URL=
  https://musicapi.camxora.com`, which is how the sandbox silently spent production musicapi in the
  first place; it now writes the sandbox host. A future full sandbox deploy no longer re-introduces
  the leak.

- Desktop 2.0.1 published (2026-11-29): first version bump after the 2.0.0 re-cuts, optional in both
  environments. Installer hashes `9e81a20ececc0431a382e6925ad3263cda27f8c775c6ca504ba000aabef94d17`
  (production) and `2db6932474255794d08f9734b97ad16c79b92c60ace7012dff0a65035bd75d0a` (sandbox).
  `CAMXORA_BUILD_ID` is now baked as `version+commit` (esbuild define, logged at startup and returned
  by `app.info`), so support can identify an installer instead of "2.0.0" meaning three binaries.
  2.0.0 and 1.7.1 stay downloadable; the live release is 2.0.1, non-mandatory.

- Desktop 2.0.2 (2026-11-29): 1080p render bitrate default 25 -> 12 Mbps (720p 15 -> 8), because
  the export profile showed `encodeMs: 43` against a 33 ms frame budget - a 3.5-minute track took
  minutes and produced ~700 MB. Templates saved with the old default are capped once on first launch
  (`.export-bitrate-cap-v2` marker; later user choices are kept), and the offscreen render window now
  runs at below-normal priority so the visible window stays draggable. Installer hashes are recorded
  in the release notes at publish time.
- Progress range pickers (2026-11-29, main `11dd7f2`, next bump): "From" was capped at "To", and To
  defaults to today, so every future day in the From calendar was disabled. Both pickers are now
  uncapped and `setRangeEndpoint` drags the other end along, keeping From <= To for the API. Future
  ranges matter because Progress filters on planned run dates.

- Music History was the slow page (2026-11-29): `GET /api/v1/music/history` measured 11-12.3 s p50.
  Two causes, both fixed: it awaited `reconcile_pending_suno_tasks()` (provider polling) on every
  load - now scheduled in the background with a single-flight guard per user - and its songs query
  joins the newest `suno_tasks` / `youtube_upload_jobs` row per song, which had no
  `(song_id, updated_at DESC, created_at DESC)` index (migration 213). Measured after both: 185-218 ms
  (first call 1.1 s). Progress and the public catalog were already fixed the same day; the desktop
  render defaults and process priority shipped in 2.0.2.

- Desktop 2.0.3 (2026-11-29, ca27f9a): Progress date pickers accept future dates (From/To drag each
  other instead of the From calendar disabling every future day), Marketplace cards show "Update"
  when the catalog version is newer than the installed template (desktop schema migration 6 stores
  `templates.marketplace_version`; nothing is replaced without confirmation), and the build id is
  `version+commit`, marked `-dirty` when built from uncommitted code (2.0.2 had baked
  `2.0.2+97b3dd5` while containing f730e3b's changes). Installer hashes: production
  `bedad78e12a9ac1021b3689cca69433849d5ea95de7837786dec9b93272eeb5a`, sandbox
  `3dd22f9efaf3cea08ebce04d08119276f8c37e9f372301de09030e11987d90a9`.

- Desktop 2.0.4 (2026-11-30, 4e3c2e1): Marketplace updates now warn when the installed template was
  edited locally. Installs record the catalog version plus a project sha256/mtime (desktop schema
  migration 7); the mtime check avoids reading multi-MB project files on every list, and the hash is
  only recomputed when the mtime moved. Nothing is replaced without confirmation. Installer hashes:
  production `b194f1f6b41f7c3daa5fcd14a5988062466eeb31f6f532dbab6f51b678226833`, sandbox
  `40d08b39584f96a9824be2bf4dce870c88ad7c91c76ed172e31891ad58ff113a`. Sandbox platform_api was also
  redeployed to e350134 (alembic 213, history 0.8-1.0 s) so both environments match.

- Desktop 2.0.5 (2026-11-30, 3fbd5ca): Marketplace opens with a pinned "Start here" row. The pin is
  server-side (`marketplace_items.is_starter`, migration 214, exposed as `starter` in the catalog
  response) and currently marks Bass Drive, Night Drive and Beattok, so the curation can change
  without a new installer. The row only appears on the unfiltered first page; the rest of the
  catalog stays in the normal grid. Installer hashes: production
  `db25c6a545edc2b374e0e6d50334d93c9e526ad6a0a3698c07d1ac30b06b57b5`, sandbox
  `aad860c8c48f949b63fba82e335f9e5fd37bde6253b7a89f35b02876c4aa807f`.

- Production disk cleanup (2026-11-30): 28 GB -> 149 GB free (86% -> 24% used). Removed 7 old
  1.6.x installers (kept 1.7.0, 1.7.1 and all 2.0.x), deleted all but the 5 newest `repo.bak.*`
  deploy copies (56 existed at ~3 GB each), vacuumed the journal to 500 MB, pruned DB dumps older
  than 7 days, and dropped `audit_logs` rows older than 90 days (4.03 M -> 2.68 M, oldest
  2026-09-01). Retention is now permanent via `scripts/maintenance/camxora_maintenance.sh` +
  `camxora-maintenance.timer` (daily 04:30, Nice 10): audit prune in 50k batches, journal to 500 MB,
  dumps older than 7 days. Installed and active on production.

- Upgrade rehearsal verified for real (2026-11-30): installed 1.7.1 from the published installer (elevated,
  real Inno key `{A7C2E8D1-4F19-4B6A-9C31-CAMXORA2026}}_is1`, `C:\Program Files\Camxora`), then ran the
  2.0.5 installer over it. Result: installer exit 0, `C:\Program Files\Camxora` removed, no HKLM
  Camxora uninstall key left, and `Camxora 2.0.5` registered per user with its exe present. This
  replaces the earlier stub-key verification with the actual Inno uninstaller + NSIS handoff.

- Desktop 2.0.6 (2026-11-30, 8580b13): Progress no longer freezes the window while a video renders.
  `pipeline:list` rebuilt the whole queue on every progress event and resolved each job's template
  name by re-reading the template's multi-megabyte `template.json`; on the reporter's 512-row queue
  that blocked Electron's main process for 5-6.9 s per refresh. The snapshot is now one queue read,
  one `pipeline.json` name lookup and one batch-count pass (median 4.5 ms over real IPC on that
  database); finished history is capped at 200 rows with a **Clear finished** action, table rows are
  memoised, exporter progress is throttled to 10 Hz, and the remote `/progress` poll drops to the
  idle cadence while rendering. Local Windows installer built and smoke-tested (`packaged-smoke`:
  version 2.0.6, production env, sign-in screen); **published to production** (2026-11-30T15:41:33Z; `/api/v1` mandatory for 2.x, `/api/v3` optional for 1.7.1). sha256
  `1290fa15b00217b99aef660329197184172987418dd3d3f54b699f97536689dc`.
  Re-cut from `release/2.0.6`: background updater, interrupted-render resume with a complete-batch merge, and page errors in the notification corner. The Progress row menu also exposes Merge videos again.

- SLAI streaming (2026-11-30, ca9ccd0): SLAI's bridge aborts non-streaming responses after ~5 s
  (504 api_bridge_timeout, detail "after undefinedm"), which is why lyric slots could never complete
  there. The text gateway now requests `stream: true` for the SLAI provider and LlmClient aggregates
  the SSE chunks (it already had the aggregator). Verified through the production GenerationService:
  full lyrics returned in 9.1 s (1,682 chars). The experiment was re-run with streaming and every
  model completed 220 rows / 0 failures (100 titles, 100 lyrics, 20 albums).
- Completed quality matrix (`desktop-electron/artifacts/simple-mode-experiment/`): slai gpt-5.6-sol
  is best overall - 20/20 unique albums, 89/100 unique titles, 0 near-duplicate lyric pairs, 28 lines
  / 202 words, 8.1 s per call; luna 18/20 albums and 84/100 titles at 6.3 s; terra 20/20 and 83/100.
  deepseek-v4-flash 10/20 albums, 54/100 titles, 34 lines / 346 words at 10.8 s; deepseek-v4-pro
  11/20 albums, 76/100 titles, 53 lines / 1,439 words (verbose) at 27 s per call. Recommendation:
  SLAI sol for album+title+lyrics; keep DeepSeek as fallback.

- Routing switched to SLAI gpt-5.6-sol (2026-11-30): album, title and lyric assignments plus the
  text fallback head now point at slai/gpt-5.6-sol on production and sandbox. Probes after the
  switch: album 2.4 s JSON, full lyrics 9.0-9.9 s (777-906 chars). The experiment matrix completed
  every model at 220 rows / 0 failures; SLAI sol is the best on uniqueness (20/20 albums, 89/100
  titles, 0 near-duplicate lyric pairs). Simple mode still hands the description to Suno for the
  title/lyrics; switching it to AI-written lyrics (Suno only singing) is a separate product decision.
