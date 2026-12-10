# Changelog — Desktop app (`camxora_python`)

All notable changes to the **Camxora desktop app** (PySide6 client) are documented here.

This is **not** the changelog for user portal, music portal, admin portal, platform API, or website — see [`docs/CHANGELOG_GUIDE.md`](docs/CHANGELOG_GUIDE.md).

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/).

## [1.7.2] - 2026-12-10

### Fixed

- **Pipelines stuck at Music / Downloading.** The client downloaded four 3–6 MB
  MP3s in parallel with a 30-second timeout, so a slow or busy connection could
  time out every track and retry forever. MP3 downloads now stream to disk, use
  two workers, and allow 180 seconds per track.
- **Download failures were invisible.** The missing-MP3 notice now includes the
  real reason (timeout, HTTP status, unavailable run folder, no free disk
  space) instead of only "download failed".
- **Partial files.** A failed or interrupted download now writes to a temporary
  file and only replaces the target after the payload is a complete MP3.

## [1.7.1] - 2026-11-18

### Fixed

- **Matched background and thumbnail prompt library.** The production prompt
  library was replaced with matched background/thumbnail pairs. The image
  pipeline now:
  - uses all active background prompts instead of the old `jbl_speaker`
    collection filter;
  - falls back to legacy thumbnail prompts when no lockup thumbnail styles are
    active;
  - sends standalone legacy admin-library thumbnail prompts as-is with the
    generated background as the reference image.
- **Thumbnail compatibility.** The thumbnail text library remains available for
  future lockup styles, but no longer blocks generation when the active
  thumbnail styles are all legacy prompts.

The generation fix is server-side; 1.7.1 is published as a forced desktop
update so clients are on the current release.

## [1.7.0] - 2026-11-17

### Added

- **Admin prompt library on the desktop.** Background and Thumbnail use one
  source dropdown: Category or Prompt only, combined with My prompt or Admin
  prompt library. The server picks a different active style per channel from the
  user's current rotation cycle.
- **Thumbnail text on the background.** New AI text-on-background mode sends the
  generated background to the image model with the exact text, instead of
  compositing a black text layer onto it. Composite remains available as a
  legacy mode.
- **Prompt-library preflight.** The Image page shows active style counts and
  blocks generation when the selected admin library is empty.
- **Import prompts in admin.** CSV/XLS/XLSX/JSON uploads with duplicate prompt
  detection and no overwrites.
- **Thumbnail text library.** Admin → Thumbnail Texts stores Title / Subtitle /
  Subline separately, with placement and alignment. One text is picked per user
  cycle without repeating until the cycle is exhausted. Admin-library thumbnails
  use a strict text lockup and clean text-free typography styles instead of
  hardcoded words in the prompt.
- **Background collections.** Admin → Settings → Image Generation can restrict
  background rotation to a tagged collection. The production setting now uses
  the 127 JBL portable-speaker backgrounds, with JBL-style branding added to all
  portable-speaker prompts.

### Changed

- **One source dropdown per image kind.** Choose **Prompt only**, **Category**,
  or **Admin library**. The separate Prompt source dropdown is gone from the
  Image page and Settings.
- **Manual prompts lock automatically.** Selecting an Admin library option locks
  the prompt boxes; the admin can force library-only globally so the app prompt
  editors are hidden and users cannot override it.
- **Longer prompts.** The prompt limit is now 20,000 characters for admin prompt
  styles, the admin editor, and composed image prompts.
- Image jobs now persist `prompt_style_id`, `source_mode`, and `thumbnail_mode`
  so retries keep the selected prompt and mode.
- Normal Retry preserves the selected admin prompt; Force Regenerate picks the
  next prompt in the user's cycle.
- Prompt rotation is now a per-user cycle: every active prompt is used once in
  random order before the cycle wraps.

### Fixed

- Stale image jobs left running by a crashed worker are swept and their wallet
  holds refunded before requeue/failure.
- Provider fallback for AI thumbnail text is restricted to reference-capable,
  text-capable models.

## [1.6.8] - 2026-11-11

### Added

- **Wrong-channel warning.** Settings → Profiles now compares the connected channel title with the
  profile name and shows an amber warning when they do not match (case and spacing ignored). This is
  the failure that sent Bass Gravity's videos to the Bass Prime channel; it is now visible before an
  upload instead of after one.

## [1.6.7] - 2026-11-11

### Added

- **Create a playlist from Settings** — Publication has a name field and *Create playlist*; the new
  playlist is created on the connected channel and selected immediately (needs `youtube.force-ssl`).
- **Per-upload playlist choice** — Progress → right-click → *Upload to YouTube (choose playlist)…*
  offers the profile default, no playlist, or any playlist on the channel for that one video.

### Fixed

- The Publication **Playlist** dropdown saved the playlist title instead of its id, so every upload
  sent a name where YouTube expects an id and `playlistItems.insert` could never match. It now stores
  the id, keeps it selected while the channel's playlists load, and restores it by id.
- Saving a playlist that no longer exists on the channel is refused with a clear message instead of
  failing silently at upload time.

### Notes

- The playlist is **per profile**: every upload from that profile uses the selected playlist unless a
  single upload overrides it.

## [1.6.6] - 2026-11-09

### Fixed

- **ROW DETAIL follows a live YouTube upload.** The inspector read only the
  server row, which does not exist until the transfer finishes, so a row that
  the table showed as `Sending 73%` said `YouTube: Not started` on the right.
  The inspector now reads the same live activity registry as the row and footer
  and re-binds on every poll/upload tick.
- **Stage stays `Completed` after publishing**, and `Published` is green in the
  YouTube column. Publishing is the delivery step, not a separate `Done` stage.

## [1.6.5] - 2026-11-09

### Fixed

- **Progress now reports the real YouTube, Export, Merge and completion state.**
  A single channel upload no longer marks its sibling row Published, quota
  failures are recorded as Failed instead of disappearing, finished rows report
  Export/Merge as Completed, Completed rows report 100%, and Active Runs no
  longer counts finished pipelines. The API side is live; this build adds the
  desktop label, failure-reporting and Active-count changes. See
  `docs/changelog/2026-11-09-progress-status-truth.md`.

## [1.6.4] - 2026-11-09

### Added

- **"Save diagnostics file" on the sign-in screen.** The upload path needs a
  session, which is exactly what is gone after an "Unauthenticated" sign-out.
  This writes the same redacted log snapshot to
  `~/Downloads/Camxora-diagnostics-<timestamp>.txt` (and opens the folder) so
  support can get evidence while signed out. See
  `docs/changelog/2026-11-09-desktop-save-diagnostics.md`.

## [1.6.3] - 2026-11-08

### Fixed

- **A dropped or slow session refresh no longer signs the user out.** The desktop
  used to clear the saved tokens on any refresh failure — including timeouts,
  connection drops and 5xx gateway errors — then showed `Unauthenticated` on every
  poll while the footer still showed cached credits. Production refreshes were
  observed taking 17–146s (with 499/502 replies); only a real server `401` for the
  refresh token now clears the session. A second studio window also adopts the pair
  rotated by the first instead of clearing itself. See
  `docs/changelog/2026-11-08-desktop-session-refresh-resilience.md`.

## [1.6.2] - 2026-11-07

### Fixed

- **Opening the Diagnostics route no longer crashes.** `app/router.py` imported
  `features.logs.views.log_view`, which did not exist, so navigating to `/app/log` (and the
  route smoke test) raised `ModuleNotFoundError`. The support-only console is now implemented, and
  `.gitignore`'s bare `logs` rule no longer hides the `features/logs` package.
- **The audio-analysis cache no longer grows without limit.** Entries are now float16 (no derived
  arrays, roughly half the size), unused entries expire after 30 days, and the directory is
  LRU-trimmed to 2 GB (`CAMXORA_AUDIO_CACHE_MAX_MB` overrides it). Settings → Preferences → Storage
  shows the current size and can clear it.
- Leftover update installers (`CamxoraSetup-update.exe` reached 417 MB) are removed after a
  successful install and swept after 24 hours, and the unbounded `audio-load-diag.log` /
  `preview-gl-diag.log` diagnostics now rotate at 8 MB.

### Changed

- `CACHE_VERSION` is 4, so existing audio-analysis caches are discarded on first launch and tracks
  are re-analyzed once. The saved data is otherwise identical.

## [1.6.1] - 2026-11-07

### Fixed

- A native upload now reports **100%** when the last chunk lands; the row used to stop at the last
  partial tick (e.g. `8 / 10`) before switching to `Publishing`.
- Recording a finished upload retries transient failures twice, so a video already live on YouTube is
  never left unrecorded or uncharged because of a network blip.

## [1.6.0] - 2026-11-07

### Added

- **YouTube publishing runs on CAMXORA's own Google client.** Settings → Profiles → Connect /
  Reconnect / Refresh / Disconnect use the native OAuth flow, the publication Playlist dropdown
  lists the channel's real playlists, and uploads go **straight from the desktop to YouTube** with a
  one-hour brokered token — no storage copy, no third-party publisher.
- **Uploads honour the Publication panel**: title and description templates, category, visibility,
  scheduled time, AI-use disclosure, the run folder's 16:9 thumbnail, and the playlist.
- **Resumable transfers** with live per-row percentage, cancel, and automatic resume from the byte
  offset YouTube reports.
- **Accounts can supply their own Google OAuth client** (Settings → YouTube) for their own quota;
  credentials are validated against Google and stored encrypted.

### Changed

- The legacy provider path remains only as a fallback for profiles that are not connected natively.
- `scripts/youtube_direct_upload.py` is the standalone CLI equivalent (`--dry-run` prints the
  resolved publication settings without uploading).
- Video tags are **not sent** for now: YouTube rejects the whole upload when any keyword is invalid,
  and the Publication keyword list is free text. Tags return once they can be validated per channel.

### Fixed

- **Scheduled uploads** were rejected with HTTP 400: YouTube does not accept `scheduled` as a privacy
  status, so they upload as private with `publishAt`.
- **Connect / Reconnect** in Settings no longer aborts with an `AttributeError` before opening Google.
- **Playlist dropdown** is a real, non-editable list and loads when the tab opens; it was previously an
  editable combo that looked like an empty text field, and a stale auth-failure flag blocked loading
  permanently.
- Connection polling stops once a channel is connected instead of refreshing every two seconds.

## [1.5.23] - 2026-11-06

### Fixed

- **YouTube uploads failed without ever reaching YouTube.** The client built the publish request with the
  hosted media URL but the request model had no such field, so it was dropped before sending. The server
  then asked for a second, presigned upload of the same 2.6-2.8 GB file, which exceeded the upload-link TTL
  and failed as `UPLOAD_EXPIRED` — no post was ever created. The field is now declared (pinned by a test),
  and the upload-link lifetime is 6 hours so a slow connection cannot expire mid-transfer.

## [1.5.22] - 2026-11-06

### Changed

- **Clearer upload state per row**: `Sending 42%` while the file is still leaving this computer,
  `Publishing 3m` once YouTube is processing it, `Published` when it is live. Tooltips explain which side is
  working; no internal provider name is shown anywhere in the UI.
- **Progress messages are floating**: status and error text appears in the footer badge instead of an inline
  banner, so the table never shifts while an upload is running.
- **The footer follows the selected row**: picking a row shows that row's stage and delivery state.

## [1.5.21] - 2026-11-06

### Fixed

- **Videos uploading again even though storage already had them.** The app now asks the server whether it
  still hosts the original for that batch/channel (same size) before transferring anything, and reuses it.
  This works after a re-merge, a cache reset, or on another PC - cases the local cache could not cover.

### Added

- **Per-row upload status**, including uploads started by the pipeline: the YouTube cell shows
  `Storage 42%` (measured bytes) and then `Uploading 3m` (provider time), with the file name in the tooltip.
- **Cancel is per row**: it stops that row's transfer, whether the pipeline or the menu started it.
- **One upload at a time**: merges that finish together are queued instead of sending several multi-GB
  originals simultaneously.

## [1.5.20] - 2026-11-06

### Fixed

- **Uploading the same video twice** is no longer possible. The server returns the job already stored for
  that batch/channel/role (queued, processing, or already published) instead of opening a second transfer,
  charge, and YouTube post; the app stops with "already uploading" instead of starting again. A re-merged
  file (different size) is still publishable.
- **Rows stuck on "Uploading"**: the upload-expiry sweep now runs when Progress is polled, not only when
  publish jobs are listed. Dead upload links from older clients are retired instead of being reported as an
  upload that never finishes.

### Changed

- The YouTube column shows **elapsed time** while publishing (`Uploading 12m`) and the tooltip names the
  provider (Post for Me) and explains that it reports no percentage. The row menu shows a disabled
  *YouTube upload in progress…* / *Already on YouTube* item rather than offering a second upload.

## [1.5.19] - 2026-11-06

### Added

- **Resumable uploads**: an interrupted transfer (crash, closed app, dropped connection) continues at the
  first missing 16 MB part instead of restarting the whole file. Part ETags are remembered per file version
  for 24 hours.
- **Storage cleanup**: the hosted original is deleted 7 days after a publish, once the signed media URL the
  provider used has expired (server side).

### Fixed

- **Auto-publish honours the batch's choice** on automated runs. Two bugs made it fall back to live app
  settings: the coordinator read the settings toggle directly, and the merge context used the database column
  name while the decision read the settings key. Progress rows now carry the stored flag end to end, and runs
  created before the choice existed keep following the app setting instead of being treated as "off".

## [1.5.18] - 2026-11-06

### Changed

- Auto-publish now follows the **batch's stored choice** rather than the app setting at merge time: a run
  created with YouTube Upload enabled still publishes if the toggle is later turned off (and a run
  created without it stays unpublished). The flag travels batch → history API → pipeline context.

## [1.5.17] - 2026-11-06

### Added

- Publishing retries transient failures automatically: a busy or unavailable provider is retried twice
  (2 s, then 6 s) instead of failing the upload outright. Validation and auth errors still fail fast.

## [1.5.16] - 2026-11-06

### Fixed

- The Progress row repaints while an upload runs, so the percentage advances there and not only in
  the footer status line. The row's YouTube state is updated on every 5% step instead of once when
  the transfer starts.

## [1.5.15] - 2026-11-05

### Added

- **Cancel YouTube upload** in the Progress row menu: stops the running transfer and aborts the
  multipart upload on storage.
- **Upload reuse**: a file already pushed to storage (same path, size and mtime) skips the transfer
  and goes straight to publishing, so a retry or a second click no longer re-sends several GB.

## [1.5.14] - 2026-11-05

### Changed

- A Progress row shows the live upload state while a video is being sent to storage
  (`uploading 42%`) instead of keeping its old "Not started" label, and restores the server state when
  the transfer finishes. Previously the row looked idle for the whole multi-GB upload because the
  publish job is only created after the file lands.

## [1.5.13] - 2026-11-05

### Fixed

- The plan total now matches the server's credit check: drafts are priced as lyric + title per song
  plus one album per batch (the panel used to count a single op per song, under-quoting a
  5-batch/50-song plan by 110 credits: 940 vs 1,050).
- The YouTube Upload toggle explains why it is unavailable (missing channel connection or
  publication defaults per profile) instead of staying greyed out silently.

## [1.5.12] - 2026-11-05

### Added

- **Resumable uploads for large videos.** Files of 200 MB or more are uploaded to CAMXORA storage
  in 16 MB parts with per-part retries, then the publisher fetches the file from a signed URL.
  A 6 GB merge no longer depends on one long PUT: a dropped part retries alone and progress is
  reported per part.

### Removed

- The 1080p upload copy added in 1.5.11. CAMXORA never re-encodes the user's video.

## [1.5.11] - 2026-11-05

### Added

- **Upload-friendly copy for large merges.** Above 2 GiB the upload worker transcodes a 1080p
  ~6 Mbps copy (about 0.9 GB per hour) with the bundled FFmpeg, uploads that, and deletes it
  afterwards; the original file stays on disk. A 6 GB merge now uploads ~900 MB instead of timing
  out on a single 6 GB PUT.

### Changed

- Upload timeout raised to 30 minutes end-to-end with the copy step included; failures still name
  the step and exception.

## [1.5.10] - 2026-11-05

### Fixed

- YouTube uploads no longer fail with `OverflowError` on videos larger than 2 GiB. The upload worker's
  progress signal was typed Qt `int` (32-bit), so the first progress emit overflowed and the transfer
  aborted before a single byte was sent — leaving the job `pending_upload` and the row "Uploading 0/1".
  The signal now carries Python objects.
- The Progress notice shows upload percentage and MB sent, so a long transfer is visible.

## [1.5.9] - 2026-11-05

### Changed

- YouTube upload failures now name the step that failed (quote / create job / upload video /
  upload thumbnail / finalize) and the exception class, instead of a bare "Publishing failed."
  Upload timeouts report how many megabytes were sent, and interrupted transfers report the
  connection error. The upload timeout is 30 minutes.

## [1.5.8] - 2026-11-05

### Fixed

- Progress right-click works again. `discover_merged_path` used `Path` without importing it, so the
  new Upload-to-YouTube block raised `NameError` while the menu was being built and no menu appeared
  at all. The menu block is also wrapped so a future error there can never remove the other actions.

## [1.5.7] - 2026-11-04

### Fixed

- **Upload to YouTube** now appears for every Progress row that has a channel profile. It was
  gated on a manual-inspection merged path, which is empty unless the manual panel had scanned that
  run, so finished rows showed no action. The action resolves the newest `MERGED_*.mp4` in the run
  folder (long form, reel excluded) when no inspection exists, and says so clearly when the video
  has not been merged yet.

## [1.5.6] - 2026-11-04

### Fixed

- The profile list repaints as soon as publish accounts load, so a freshly connected channel shows
  its badge immediately instead of after selecting another profile.

### Changed

- The connected-channel badge uses the same lucide YouTube glyph, 14 px size and muted navigation
  colour as the left menu, replacing the bright red mark.
- The post-connect browser page draws the CAMXORA mark inline (the previous `<img>` pointed at a
  URL that answered 502, so the logo was broken).

## [1.5.5] - 2026-11-04

### Fixed

- Connecting a channel now completes on **our** callback page and links the account to the
  profile immediately. The connect request passes `redirect_url_override` to Post for Me, which
  previously redirected to its own page — so our backend never learned about the new account and
  the panel stayed "Not connected" until a manual sync. The waiting poll also re-listens from the
  database after each sync, so a provider response that omits the account cannot hide it.

### Changed

- After consent the browser lands on a CAMXORA-branded page ("YouTube connected" / failed) with the
  account count and a "close this tab" hint, instead of the provider's generic page.

## [1.5.4] - 2026-11-04

### Fixed

- Connecting a channel updates as soon as the browser sign-in finishes. The waiting poll now
  calls `POST /publish/accounts/sync` instead of only listing accounts: Post for Me announces
  uploads by webhook but not account linking, so the account never appeared until something
  synced it (which is why pressing Connect again looked like a refresh).

## [1.5.3] - 2026-11-04

### Changed

- Connecting a channel keeps a waiting card visible while the browser sign-in is open:
  **Open browser again**, **Copy link** (paste it into another browser or Chrome profile that
  holds the right Google account) and **Cancel**. Connect is disabled while waiting, and the
  panel polls for up to ~10 minutes (3 s, then 10 s) instead of two.

## [1.5.2] - 2026-11-04

### Fixed

- Connecting a YouTube channel now refreshes by itself: the Settings panel polls for up to
  two minutes instead of waiting a single 8-second refresh, so finishing the browser sign-in
  at any pace shows the connected channel without pressing Refresh.

## [1.5.1] - 2026-11-04

### Added

- **YouTube upload credits are now part of the plan estimate.** The automation panel prices every operation live from the database (routed provider for AI ops, `local` for export/merge, `postforme` for uploads) and shows a dedicated **YouTube** credit column, so a plan's total includes what publishing will actually cost.
- **Upload to YouTube** from a completed Progress row (right-click), and automatic publishing after a merge when the toggle is on — both report progress and reuse the same credit quote.
- Completed rows now state their delivery status: `uploading 1/2`, `uploaded 2/2`, `upload failed · retry`, `upload blocked`.

### Changed

- The automation toggle is labelled **YouTube Upload** with a tooltip explaining Post for Me and per-video billing.
- The server preflight counts upload credits too (`publish_ops` / `publish_wallet_cost`), so the button total and the API's required total agree.

### Fixed

- Disabling the upload toggle no longer clears the saved preference.
- The same merged file can no longer be published (and charged) twice when both finishing paths complete a merge.

## [1.5.0] - 2026-11-03

### Added

- **Continue with Google on the sign-in card.** Desktop sign-in now works with a Google account instead of a password. The system browser performs consent and hands the code back to the app through a one-shot loopback listener on `127.0.0.1:41580`; only the app ever receives tokens. It reuses the same Google OAuth client and redirect URI as music.camxora.com, so no extra Google Cloud configuration is needed. See `docs/changelog/2026-11-03-desktop-google-signin.md`.

### Changed

- Google sign-in goes through the same desktop paid-entitlement gate as the password path: an account without live pack credits gets the existing "Desktop studio requires a paid plan" message and the pack dialog, not a broken session.
- A cancelled consent, a busy loopback port (another CAMXORA window signing in), a closed browser and a 5-minute timeout each show a specific message.

### Fixed

- The app no longer hangs on the sign-in screen when it talks to a platform API that predates the desktop Google hand-off; it reports that the server needs updating.

## [1.4.9] - 2026-10-22

### Added

- **Create channel profiles directly in Settings → Profiles.** "New Profile" opens a blank draft; only the name is required. Logo, cover, folder, templates, and resolution can be filled in now or later and sync on save. No portal redirect or onboarding step.
- **Buy Credits dialog** for accounts without live pack credits: the four web-music packs (Small/Medium/Pro/Large), credits, songs equivalent, and the 30-day validity copy.

### Changed

- Desktop Studio access is now gated by **live credit-pack credits** (`desktop_access` from `/users/me`) instead of a subscription plan. Access ends when the pack's 30-day term lapses or the credit balance reaches zero. Legacy paid plans still qualify.
- Profile and membership copy no longer says "Monthly plan"; the workspace shows "Credit pack" / "Profile slots".

### Fixed

- Profile creation is no longer blocked by the retired per-plan channel allowance (`Profile limit exceeded`). Name uniqueness and the 100-character name limit still apply.

## [1.4.8] - 2026-10-18

### Added

- Progress now recovers MP3s that are missing **on this PC** without a right-click. The account-wide pending-download sync is driven by server flags (`downloaded_ok` / `pipeline_complete`), so a track the server already recorded as downloaded — but whose file is absent locally (deleted, moved, or pulled on another device) — was never re-fetched automatically. The Progress page now runs the same per-batch recovery as the row right-click, one channel per 60s tick, with a 10-minute per-channel cooldown. Manual right-click is unchanged. See `docs/changelog/2026-10-18-desktop-auto-missing-mp3.md`.

## [1.4.7] - 2026-10-05

### Changed

- Music Generate now always creates the batch(es) you ask for: a day/channel pair that already has a batch is no longer skipped by default. A visible, persisted **"Skip days with batches"** checkbox (off by default) opts into the old skip-existing behavior for re-filling a multi-day plan without creating duplicates. This replaces the 1.4.6 "Regenerate anyway" button.

## [1.4.6] - 2026-10-05

### Added

- Music Generate no longer dead-ends on a day/channel-pair slot that already exists: when a batch is already planned for the requested date and Primary ↔ Secondary pair, the app names that slot, reveals it in History, and offers a one-click "Regenerate anyway" that creates a fresh batch without deleting the completed one.

### Fixed

- Music generate no longer fails silently: a bad merge had reverted the batch-create result handling, so clicking Generate showed "Creating 1 batch run…" and then nothing (no success toast, progress polling, or refresh) even though the batch was often created server-side. The client now reports created/already-existed counts, surfaces exact per-slot errors, and always shows an error instead of doing nothing.
- History date filtering no longer hides the batch that is blocking Generate: the conflicting slot is revealed automatically.
- This build also includes the desktop-hardening fixes from PR #303 (non-blocking startup/network work, secure-store quarantine, WebSocket token header auth, surfaced previously-silent failures, design-system fonts, and pool teardown).

## [1.4.5] - 2026-10-05

### Fixed

- Music workspace now reliably uses the description/structure/mood you selected: the last valid selection is restored on load, the picker is the single source of truth for batch creation, and a missing description/structure blocks generation instead of silently falling back to a generic style. This is independent of the Suno provider (musicapi vs sunoapi.org).

## [1.4.4] - 2026-09-25

### Fixed

- Video-export telemetry and client-log uploads now report the real app version via `get_app_version()` instead of the literal string `camxora_python`, and the manual export path no longer relies on the frozen-build-unreliable `importlib.metadata.version("camxora")`. Ops can now verify which build a user runs (e.g. confirming a forced update landed).

## [Unreleased]

### Added

- Studio Create page now runs the real web-music generate / history / download
  flow (DB history, Version 1/2 files table, right-click downloads). See
  `docs/changelog/2026-08-28-desktop-create-logic-on-studio-ui.md`.
- Native **Create** workspace in the desktop shell (sidebar item after Music).
  Same form, Files table, and player as the studio Create page. See
  `docs/changelog/2026-08-27-desktop-native-create-page.md`.
- Desktop login again opens the native **Choose Your Plan** popup when the
  account is not Starter, Creator, or Studio. Catalog loads from `/api/v3`.
  See `docs/changelog/2026-08-25-desktop-restore-plans-popup.md`.

### Changed

- Music plan preflight now prices **video export + merge** (not just draft/Suno/image), so a plan cannot start and then stall at the export stage for lack of credits. The Automation card shows `N export · M merge` and real credits instead of `Later`. Create Auto Video/Merge is now gated and billed. See `docs/changelog/2026-09-24-preflight-video-merge-credits.md`.
- Desktop Video now uses Create studio chrome (header, navy cards, purple tabs and primary actions). Preview, save, and export are unchanged. See `docs/changelog/2026-08-29-desktop-video-studio-ui.md`.
- Desktop Settings now uses Create studio chrome (header, navy cards, purple tab chips). Save, profiles, YouTube, pools, and Suno are unchanged. See `docs/changelog/2026-08-29-desktop-settings-studio-ui.md`.
- Desktop Marketplace now uses Create studio chrome (header, navy cards, purple All/Video/Reel chips). Catalog, search, and install are unchanged. See `docs/changelog/2026-08-29-desktop-marketplace-studio-ui.md`.
- Desktop Dashboard now uses the Create studio design system, with purple selected rows on Daily Channel Limits and Recent Activity. See `docs/changelog/2026-08-28-desktop-dashboard-studio-ui.md`.
- Desktop Music keeps the same card layout and now uses Create studio chrome. Credit labels hide float noise. See `docs/changelog/2026-08-28-desktop-music-studio-ui.md`.
- Desktop Workflow now uses Create studio chrome for run lanes and the stage board. See `docs/changelog/2026-08-28-desktop-workflow-studio-ui.md`.
- Desktop Image queue uses Create studio chrome: status cards first, then Controls & Queue, then the table. Job and workspace errors go to the app footer. See `docs/changelog/2026-08-28-desktop-image-queue-summary-cards.md`.
- Desktop Progress selected rows use brand purple, Stage is plain wider text, and Row Detail is a compact pipeline inspector. See `docs/changelog/2026-08-28-desktop-progress-row-detail-polish.md`.
- Desktop Profile page now uses the Create-page studio design system (same panels, 28px controls, purple buttons, table chrome) for Profile content. Card sections sit on the darker `#071426` canvas so each frame is visible. See `docs/changelog/2026-08-28-desktop-profile-page-restyle.md`.
- Native Create dropdowns, date fields, radios, checkboxes, and Simple/Advanced tabs now match the studio screenshot chrome. The form/Files split is 60/40 and fills the workspace without a leftover navy frame. See `docs/changelog/2026-08-27-desktop-create-controls-match.md`.
- Desktop login screen now matches the studio card (waveform, icon fields, recent accounts). No social buttons. See `docs/changelog/2026-08-27-desktop-login-page-restyle.md`.
- Desktop shell header, sidebar, and footer now match the Create screenshot chrome (navy, purple selected nav, initials avatar, compact footer). See `docs/changelog/2026-08-27-desktop-shell-chrome-restyle.md`.
- Choose Your Plan song hints are ×2 (one generate = two songs) and use Admin feature lines when the catalog sends them. See `docs/changelog/2026-08-26-pricing-two-songs-and-admin-feature-list.md`.
- Sandbox desktop env now points at `/api/v3` (`camxora_python/.env.sandbox`). See `docs/changelog/2026-08-26-api-v3-cutover-emitted-urls.md`.
- All API calls now target `/api/v3` exclusively. Default base URL, env examples, sandbox/production shortcuts, WebSocket helper, health-URL extractor, and marketplace asset resolver all updated. See `docs/changelog/2026-08-25-clients-api-v3-only.md`.
- Desktop login shows a clear paid-plan message when a Free account tries to sign in (`X-Camxora-Client: desktop`). See `docs/changelog/2026-08-23-desktop-paid-gate-and-website-pricing.md`.
- Desktop Generate chrome is credits-only (no Plan quota label). Website, user portal, and Web Music advertise Starter / Creator / Studio. Dual-channel is a bullet. Unpublished $5/$10 profile packs stay off public pricing.

### Fixed

- Desktop 401 on a still-valid access token now rotates refresh instead of
  wiping the new login. Pipeline helper and auto-video skip polls when signed
  out. See `docs/changelog/2026-08-28-desktop-create-logic-on-studio-ui.md`.
- Continue Progress no longer retries image jobs that already succeeded, and
  will not start video export until a local background PNG is ready (`long_ready`).
- Sandbox API payload audit: `/api/v3/subscriptions/plans` omitted real `daily_credits` (Free showed 0). See `docs/changelog/2026-08-25-fix-v3-daily-grant-and-likes.md`.
- **Music Automation showed "An unexpected error occurred." and disabled Generate** for accounts whose credit balance is fractional. The API's `/batches/preflight` and `/credits/quota-status` returned 500 (Pydantic rejected a fractional `wallet_balance` typed as `int`). The desktop `MusicPlanPreflightResponse.wallet_balance` is now `float` to match the corrected API schema. Requires the server fix plus this build.

## [1.4.2] - 2026-09-23

Desktop-only production installer `CamxoraSetup-1.4.2.exe` from `release/1.4.2`.
Ships the Suno V6 desktop options (V6 / V6 Mini / V6 Wild + V5.5 / V5), hides the
Studio sidebar item, and fixes the video export duration. Does **not** include the
Create page.

### Fixed

- **Video export no longer produces a short MP4.** `soundfile`/libsndfile
  under-decoded some 48 kHz VBR MP3s, and a stale analysis cache then reused the
  short duration, so the render matched the wrong length and the export gate
  rejected it ("video export did not produce a usable output"), stalling the
  pipeline before merge. The decoder now falls back to ffmpeg and the cache is
  invalidated on upgrade. See
  `docs/changelog/2026-09-23-desktop-1.4.2-video-export-duration.md`.
- **Merge only runs when the MP4 matches the audio length** — the source-audio
  truncation check is kept even when the rendered length is known.
- **Downloaded MP3s now carry a Xing/Info header** (re-muxed on download), so MP3
  and MP4 report the same duration in players and `ffprobe`.
- Studio is hidden from the desktop sidebar, and ffmpeg console popups during
  export/merge are suppressed.

## [1.3.1] - 2026-08-17

Desktop-only production installer `CamxoraSetup-1.3.1.exe` from `main`
(through PR #57). Does **not** include music-web, admin portal, DistroKid,
or a YouTube Done historical backfill.

### Added

- **Dashboard / Profile used/quota:** Usage This Month and Membership show
  used / allowance (for example `200 / 300`) and scale add-on channel caps.
  See `docs/changelog/2026-08-16-desktop-dashboard-used-quota.md`.

### Fixed

- **Video prewarm no longer decodes preview audio** until the Video page is
  opened. Shell startup still builds the page; the last MP3 is analyzed on
  first visit. See `docs/changelog/2026-08-17-progress-p2-prewarm-and-pipeline-latch.md`.

- **Finished albums latch `pipeline_complete`** when Progress sees a local
  `MERGED_*.mp4` or an idle Long completed row that never saved the flag.
  After restart those rows stay frozen without another folder walk.
  See `docs/changelog/2026-08-17-progress-p2-prewarm-and-pipeline-latch.md`.

- **Progress stays responsive on Long completed rows:** idle albums are not
  re-listed or re-stat'd on every poll, and the row context menu no longer
  walks the run folder on the UI thread. Right-click should open immediately.
  Active only hides those idle rows (YouTube/Error stay). Unfinished folders
  reuse a listing while the directory mtime is unchanged.
  See `docs/changelog/2026-08-17-progress-skip-idle-disk-scans.md`.

- **Auto-video no longer redoes Long completed runs** when the user deletes
  per-track MP4s or moves the folder. A known long merge (`pipeline_complete`,
  `MERGED_*.mp4`, or a Long completed / Long merged label) is treated as
  archived, not unfinished. Explicit Rebuild / Repair / Force still regenerate.
  See `docs/changelog/2026-08-17-freeze-auto-video-after-long-completed.md`.

### Changed

- Desktop version stamp **1.3.1** / installer `CamxoraSetup-1.3.1.exe`.
  Publish with **Force update** so **1.3.0** clients upgrade.
  Detail: `docs/changelog/2026-08-17-desktop-1.3.1.md`.

## [1.3.0] - 2026-08-14

Installer rebuilt **2026-08-15** (same **1.3.0** stamp): real Suno MP3 downloads
and Opus-in-MP4 export no longer hang the queue.

### Added

- **Regenerate missing/broken MP4s:** Progress can re-export only tracks whose
  MP4 is missing, tiny, corrupt, or truncated — without restarting music or
  images. **Regenerate one track** targets a specific MP3. Start Merging and
  Continue Progress repair those files first, then concat. Billing charges the
  repaired tracks only. See `docs/changelog/2026-08-14-regenerate-broken-mp4.md`.
- Progress Long `N/N` no longer counts stub MP4s under 50KB as finished.
  Auto-video re-exports only unhealthy tracks; nested run folders are used for
  repair the same way as merge.

### Fixed

- **Suno `.m4a` downloads saved as `.mp3`:** Suno’s CDN often returns
  `{id}.m4a` (Opus) while `{id}.mp3` is the real MPEG file. Downloads now use
  the `.mp3` URL, refuse to save non-MPEG bytes, and retry later instead of
  keeping a fake MP3. See `docs/changelog/2026-08-15-suno-prefer-real-mp3.md`.
- **Opus-in-MP4 named `.mp3` hung the whole export queue:** Some Suno files are
  real audio (Opus in an MP4 container) saved with a `.mp3` name. Windows plays
  them; mpg123/librosa could hang forever and block every other Start Export.
  Export now decodes those files with ffmpeg, retries a track 3 times, then
  skips it and continues the album / next run. See
  `docs/changelog/2026-08-15-opus-mp4-export-hang.md`.
- **Progress Merge wrote no file:** Start Merging could show “Merging…” and finish
  without a `MERGED_*.mp4`. Skip is now a real error, merge-only no longer
  requires today’s export FPS/48 kHz, and a successful merge marks the row
  complete. See `docs/changelog/2026-08-14-progress-merge-no-output.md`.
- **Suno folder reset after installer:** A Preferences Suno directory (for
  example `D:\Suno Generated`) could revert to AppData `Media\Suno` on first
  launch after a new build. Saved device paths are no longer overwritten by
  startup self-heal, and a leftover root `device-workspace-paths.json` is
  merged into the signed-in account folder. See
  `docs/changelog/2026-08-14-suno-dir-reset-on-upgrade.md`.
- **Merge + Suno path hardening:** Merge succeeds only with a real
  `MERGED_*.mp4` on disk, nested run folders are found, stale merged files are
  rebuilt, and a device-path backup recovers a custom Suno folder if the
  primary store was reset. See
  `docs/changelog/2026-08-14-merge-and-suno-path-hardening.md`.
- **Software update gate:** Includes latest `main` fixes so a leftover draft or
  missing installer file does not keep blocking the app after the live release
  is restored. See `docs/changelog/2026-08-13-force-update-draft-restore.md`.

### Changed

- Desktop version stamp **1.3.0** / installer `CamxoraSetup-1.3.0.exe`. Publish
  with **Force update** so **1.2.6** clients upgrade. **1.2.7 was not published.**
  Detail: `docs/changelog/2026-08-14-desktop-1.3.0.md`.

## [1.2.6] - 2026-08-13

### Fixed

- **Force update after draft/delete:** On app open the client rechecks the live
  public release. If that version was moved back to draft, unpublished, or
  deleted, the blocking gate clears (404/non-mandatory live). A network error
  still keeps a persisted required update. See
  `docs/changelog/2026-08-13-force-update-draft-restore.md`.

- **Spectrum ring color seam:** Full-circle gradients melt across the first/last
  stop (no hard cyan|magenta cut at 12-o'clock). Applies to preview, Manual
  Export, and Auto-Video. See
  `docs/changelog/2026-08-13-spectrum-ring-color-melt.md`.
- **Pipeline Auto-Video vs Manual Export:** Saved-template auto-export no longer
  drops multi-bolt lightning / spectrum instances (or silent Draft 720p encode).
  Headless pipeline now builds the same renderer domains as Manual Export and
  uses Standard encode defaults so spectrum glow melt and lightning density
  match. See `docs/changelog/2026-08-12-pipeline-export-wysiwyg.md`.
- **Export Workers on Quality / Best Quality:** Spinning Workers no longer
  fights a hard lock of 1 via publish→rebind→clamp (could crash the app).
  Workers are capped by GPU tier (low=1, mid=3, high=5) and ask for
  confirmation before using more than 1. See
  `docs/changelog/2026-08-12-quality-workers-spin-crash.md`.

### Changed

- Desktop version stamp **1.2.6** / installer `CamxoraSetup-1.2.6.exe`. Publish
  with **Force update** so **1.2.5** clients upgrade. Detail:
  `docs/changelog/2026-08-13-desktop-1.2.6.md`.

## [1.2.5] - 2026-08-11

### Fixed

- **Frozen Manual Export:** `ImportError: numpy._core.multiarray failed to
  import` when SciPy 1.17 loaded in the PyInstaller build (NumPy 1.26’s
  `_core` compat package was omitted). Bundle `numpy`/`scipy` fully and add a
  NumPy-only STFT fallback. See
  `docs/changelog/2026-08-11-frozen-numpy-core-export.md`.

### Changed

- Desktop version stamp **1.2.5** / installer `CamxoraSetup-1.2.5.exe`. Publish
  with **Force update** so **1.2.4** clients upgrade.
- **Software update gate UI:** Simplified centered card with Camxora logo and
  compact Install CTA (no What’s new section). Preview with
  `CAMXORA_PREVIEW_UPDATE_GATE=1`. See
  `docs/changelog/2026-08-11-software-update-gate-ui.md`.
- **Software update copy:** Professional installer-focused wording across gate,
  progress, and failure states.

## [1.2.4] - 2026-08-11

### Fixed

- **Lightning export timing:** Restore per-layer flash floors from the
  preview-export-parity work so each bolt keeps its own strike timing.
  1.2.3’s global floor made all layers visible but synchronized them.
  Visibility still uses the corrected floor math (no double-scale) so
  mid-interval peaks stay drawable. See
  `docs/changelog/2026-08-11-lightning-export-timing.md`.

### Changed

- Desktop version stamp **1.2.4** / installer `CamxoraSetup-1.2.4.exe`.

## [1.2.3] - 2026-08-11

### Fixed

- **Multi-bolt lightning export:** Manual Export again raises all enabled
  lightning layers when any bolt peaks in the encode window (restores pre-1.2.2
  multi-bolt density). Sparse per-layer floors in 1.2.2 often left only one
  bolt visible. Flash floor no longer double-scales sampler peaks. Lightning
  Add/Dup/position updates schedule a live preview refresh. See
  `docs/changelog/2026-08-11-lightning-multibolt-export.md`.

### Changed

- Desktop version stamp **1.2.3** / installer `CamxoraSetup-1.2.3.exe`. Publish
  with **Force update** so **1.2.2** clients upgrade. Detail:
  `docs/changelog/2026-08-11-desktop-1.2.3.md`.

## [1.2.2] - 2026-08-11

### Added

- Manual export hard-gates on live preview vs export renderer JSON (focus keys);
  mismatch blocks the track, notifies, and writes a parity report under client
  logs. Lightning export samples ~60 Hz per-layer peaks so encode FPS timing
  matches preview. See `docs/changelog/2026-08-11-preview-export-parity-gate.md`.
- Music Automation Structure dropdown includes **Suno Structure** (native free section layout) alongside AI Structure and Music Structure templates. Structure Shuffle is locked off for AI/Suno Structure (settings restore and saved `shuffleStructure` cannot resurrect it). See `docs/changelog/2026-08-10-suno-structure-mode.md`.

### Changed

- Desktop version stamp **1.2.2** / installer `CamxoraSetup-1.2.2.exe`. Publish with
  **Force update** (mandatory) in Admin → Software Updates so **1.2.1** clients upgrade.
  Requires matching `platform_api` with `structure_mode=suno`. Detail:
  `docs/changelog/2026-08-11-desktop-1.2.2.md`.
- Sandbox desktop single-instance lock is env-scoped so sandbox can run alongside production; production keeps `Camxora.DesktopStudio.SingleInstance.v1`. See `docs/changelog/2026-08-10-sandbox-dual-instance-lock.md`.
- Lightning layer stack capped at **10 bolts** (Add/Dup disabled at the cap;
  templates normalize to at most 10). Preview and export both keep every layer
  up to that limit. See `docs/changelog/2026-08-09-lightning-max-10-layers.md`.

### Fixed

- Video export Resolution / FPS / Speed / Workers no longer crash with
  `PatchSettingsWorker` destroyed while running; saves are coalesced and also
  mirrored to local prefs. See
  `docs/changelog/2026-08-11-video-export-settings-patch-harden.md`.
- Live preview now applies layer **Raise Scroll** (`frequencyScroll`) and **Row Width**
  (`linearSpan`) from renderer JSON — previously only export honored them.
  See spectrum UI↔JSON audit below.
- Preview FFT envelope now matches export: catch up on seek, and do **not** keep
  re-smoothing the same analysis frame while paused (that made scrubbed 0:24 look
  colder/tighter than export). Shared `fft_to_log_bins` + `smooth_and_mirror`.
- Export spectrum reactivity now uses **60 Hz** audio analysis like live preview
  (was 30 Hz). See `docs/changelog/2026-08-11-export-spectrum-60hz-analysis.md`.
- Fast/Balance export now draws the same dual spectrum **glow** passes as live
  preview (was skipped for speed), so Bass Drive wings match the stage.
  See `docs/changelog/2026-08-11-export-spectrum-glow-wysiwyg.md`.
- Spectrum **Glow Strength / Softness** export used full `ONE,ONE` additive
  blending while preview used alpha-weighted additive — export wings looked
  much larger with glow on. Export now matches preview blend + shared pass
  specs. See `docs/changelog/2026-08-11-spectrum-glow-blend-parity.md`.
- Export no longer injects factory default spectrum rings when an instance has
  empty layers (uses top-level `layers` only). See
  `docs/changelog/2026-08-11-preview-export-parity-gate.md`.

## [1.2.1] - 2026-08-08

### Added

- Image page Background / Thumbnail prompts show a live `current / 5000` counter and hard-cap input at 5000 characters (matches API image prompt gate). See `docs/changelog/2026-08-08-image-prompt-ui-char-cap.md`.

### Changed

- Desktop version stamp **1.2.1** / installer `CamxoraSetup-1.2.1.exe`. Publish with
  **Force update** (mandatory) in Admin → Software Updates so **1.2.0** clients upgrade.
  Detail: `docs/changelog/2026-08-08-desktop-1.2.1.md`.
- **Force update runs only at app open** — before login, relogin, or entering the studio.
  The client reads `GET /public/desktop-release` and blocks with the update gate when the
  published release is newer and mandatory. Mid-session publish shows a green
  **arrow-up-circle** header icon (left of notifications, tooltip “Update available”)
  so users can update when ready — without a blocking overlay. See
  `docs/changelog/2026-08-08-force-update-on-app-open.md`.
- Preferences **Local Paths** keeps FFmpeg + **Suno output dir** only (this PC). Downloads /
  Merged / optional Image output fields removed from the UI (auto-defaults; batch assets
  still land under the Suno tree).

### Fixed

- Image page **Regenerate Background / Thumbnail** now replaces the previous local PNG
  instead of keeping the old file when the server reuses the same output path. See
  `docs/changelog/2026-08-08-image-regenerate-stale-local.md`.
- Startup splash no longer flashes as if Camxora closed/reopened when Video
  workspace prewarm mounts the GPU preview (`QOpenGLWidget` HWND recreate).
  OpenGL is configured before `QApplication` and primed on `RootWindow` before
  the first `show()`. See `docs/changelog/2026-08-08-startup-opengl-window-prime.md`.
- Preferences save no longer overwrites the local Suno root with a stale AppData path from
  account settings. Device store is written from the draft the user saved; absolute media
  roots are not PATCHed to the cloud. Leftover `%LOCALAPPDATA%\...\Media\Suno` folders no
  longer win when Suno output dir is elsewhere (e.g. `E:\SUNO`). See
  `docs/changelog/2026-08-08-suno-device-path-preference-fix.md`.

## [1.2.0] - 2026-08-06

### Added

- Progress right-click **Download missing MP3s (N)** for the selected channel role:
  fetches existing Suno/Backblaze URLs for tracks not present on disk (no re-draft /
  re-Suno). See `docs/changelog/2026-08-06-app-owned-run-paths-and-missing-mp3.md`.
- **Track list Remove:** After Select MP3 Folder, remove songs from TRACK LIST via the × on each row (or Delete/Backspace) without deleting files. Select MP3 Folder again reloads the full folder.

### Changed

- Desktop version stamp **1.2.0** / installer `CamxoraSetup-1.2.0.exe`. Publish with
  **Force update** (mandatory) in Admin → Software Updates. Detail:
  `docs/changelog/2026-08-06-desktop-1.2.0.md`.
- Desktop owns local Suno drop paths: Progress overlays, Open Run Folder, and missing
  MP3 downloads always resolve API absolute `run_dir` values under this PC's Suno root
  via the relative `channel/date_album` key.
- Desktop no longer PATCHes absolute `sunoOutputDir` / media roots into account settings
  (stops cross-machine path thrash). Local device store remains the drop-root authority.
- Progress **Done / Completed / YouTube** rows hide Continue / Stop / Cancel / Start
  Export / Merge / retries; keep Open Run Folder, Change Run Folder, and explicit
  Force Regenerate / Rebuild MP4.
- Change Run Folder sets `persist_batch_run_dir` so the API rewrites that role's
  batch run key; background Progress sync and missing-MP3 download do not.
- Progress Music **% / X/Y** use landed role MP3 files on disk when the run folder
  is present — not API `downloaded_ok` / `downloaded_alt` flags (those can flip
  before files exist).
- **Manual export Resolution:** Actions panel replaces Tier (Draft/Standard/Master) with **Resolution**, using the same `OUTPUT_RESOLUTION_OPTIONS` list as the preview Output resolution (no custom/Master). Selection syncs `outputResolution` so batch exports and Auto merge stay on one WxH.
- **Export Speed Quality:** Actions Speed adds **Quality** (preview-parity: full-color pipe + spectrum glow; slower encode).
- **Export Speed Best Quality:** Speed order is Best Quality → Quality → Balance → Fast → Very Fast. Best Quality uses a slower/higher-fidelity encode (NVENC p7) and always keeps the full-color pipe.
- **Export Recommended bitrate:** Encode switches from CQ/constqp to CapCut-inspired VBR bitrate scaled by Resolution × FPS × Speed (2K@30 Quality ≈ 12 Mbps). Per-track export + lossless merge unchanged.
- **Export worker safety:** Quality / Best Quality force 1 worker; QHD+ Balance caps at 2. Waiting on a full export gate shows status / times out instead of hanging at 0%.
- Background/Thumbnail source UI shows only **Category** and **Prompt only**;
  **User reference** is hidden until portal personal refs (P2). Saved
  `personal_reference` coerces to Category. See
  `docs/changelog/2026-08-06-connect-error-and-null-sample-path.md`.

### Fixed

- Release ConnectError / API-unreachable banners no longer leak `uvicorn` / port 8000
  (local/dev builds still show the start hint). See
  `docs/changelog/2026-08-06-connect-error-and-null-sample-path.md`.
- Progress filters: Active only and Stage now apply **before** Limit (after desktop overlays). Active only + Limit 10 means up to 10 active rows. See `docs/changelog/2026-08-06-progress-filters-composition.md`.
- **Manual export merge path:** Manual batch outputs now use `{stem}.mp4` (and pass `--output` to the visualizer) so Auto merge finds the files that were actually written, instead of looking for missing `*_CAMXORA_*` stamps.
- **Pipeline merge quality gate:** Export skip/success and merge inputs require a usable MP4 (video stream + duration, and not truncated vs source audio when ffprobe is available). Incomplete or broken exports are no longer treated as merge-ready just because they are larger than 50KB.
- **Merge input rebuild:** Merge rebuilds its file list from verified on-disk outputs (with a run-folder scan fallback) and keeps the Auto merge toggle after merge completes.
- **Merge encode parity:** Merge is **lossless stream-copy only** (same quality as exports). Before join, inputs are probed for matching resolution/FPS/codec/color_range/audio; mismatches fail with a clear error instead of re-encoding. New exports force AAC 48 kHz stereo so audio layout stays concat-safe. Early-skip rejects stale leftovers that don't match the current batch specs.
- **Export usable-MP4 false negative:** ffprobe success (`returncode == 0`) was treated as failure (`0 or 1`), so valid exports were marked failed and Auto merge never ran.
- **Merge progress percent:** Merge status uses a determinate 0–100% bar (FFmpeg `-progress`) instead of an indeterminate busy spinner.
- **Export Speed Quality CLI:** Visualizer `--speedMode` accepts `quality` / `master` (UI was sending `quality`, argparse only allowed `balanced|fast|very_fast`).

### Notes

- Includes **1.1.1** image prompt modes / Manual Generation and **1.1.0** ship-safe preview.
- Production API for album-lock, Alt CDN heal, relative run keys, and null sample-path
  guard is already deployed — no extra API ship required for this installer.
- Not in this release: theme categories (P1), personal reference library (P2), Progress
  Replace/Export (P3), DistroKid.

## [1.1.1] - 2026-08-05

### Added

- **Image source modes (P0):** Under Preferences → AI Generated, Background and Thumbnail each choose **Category**, **User reference**, or **Prompt only**. Overlay UI is hidden. User Provided media hides those source controls. Prompt only generates from your prompts with no Category sample image.
- **Image page controls:** Source-mode combos above Background/Thumbnail previews (synced with Preferences), **Manual Generation** under each prompt, clearer **Retry** vs **Regenerate** (force) menus, and credit/quota-aware error messaging.
- **Manual Generation queue rows:** With no song selected, Manual Generation creates a today-dated Image queue row labeled **Not available**, selects it, and runs the normal billed image-job path (Background and/or Thumbnail).
- **Quieter Image poll:** Background refresh (~12s) no longer resets source/prompt controls, flashes status chrome, or reloads previews unless the selected job output actually changed.
- **Queue regenerate:** Image queue supports **Regenerate Background + Thumbnail** (force reset of successful jobs).

### Changed

- Desktop version stamp **1.1.1** / installer `CamxoraSetup-1.1.1.exe`.
- Deselected Manual Generation no longer uses the preview-only `/generation/image` playground; it always creates or selects a queue row.
- Requires matching **production API** (prompt-only modes, force regenerate, `POST /image-jobs/manual-generate`, migration `082`) and restarted image workers after API deploy.

### Notes

- Includes prior **1.1.0** ship-safe preview (HDR bloom off by default) and windowed click hit-test fix.
- Not in this release: theme categories (P1), personal reference library (P2), Progress Replace/Export (P3).
- Detail: `docs/changelog/2026-08-05-desktop-1.1.1-image-prompt-modes.md`.

## [1.2.0-interim] - 2026-08-04

Historical short-lived stamp (window click hit-test) later folded into the **1.1.0** /
**1.1.1** line. Superseded by production **[1.2.0] - 2026-08-06** above.

### Fixed

- **Windowed shell clicks land on the painted control again.** Dropped
  translucent HWND + setMask() rounding that offset hit-testing on some
  Windows DPI setups (maximized already worked). Rounded look kept via DWM +
  QSS on the opaque surface (REQ-P3.2). See
  docs/changelog/2026-08-04-window-chrome-click-hit-test.md.

### Changed

- Interim desktop stamp **1.2.0** / CamxoraSetup-1.2.0.exe (Aug 4). Includes
  everything from **1.1.0** (HDR bloom, export WYSIWYG, preview P0–P4.3 stack).

## [1.1.0] - 2026-08-05

### Changed

- **Ship-safe installer:** Preview HDR bloom is **off by default** (legacy glow).
  Set `CAMXORA_PREVIEW_HDR_BLOOM=1` to opt in. Default-on bloom wiped particles/
  logo and stacked spectrum/lightning haze. See
  `docs/changelog/2026-08-05-desktop-1.1.0-hdr-off-ship.md`.
- Installer: `CamxoraSetup-1.1.0.exe` (includes windowed click hit-test fix).

### Added

- **HDR bloom path (opt-in).** Preview and export can use HDR bloom/tonemap when
  `CAMXORA_PREVIEW_HDR_BLOOM=1`. See
  `docs/changelog/2026-08-04-desktop-1.1.0.md`.
- **Export HDR bloom parity.** Same bloom/tonemap path as live preview. See
  `docs/changelog/2026-08-04-preview-p4-export-parity.md`.
- **Preview HDR bloom path.** Offscreen threshold / blur pyramid / tonemap into
  the Qt preview FBO with opaque alpha. See
  `docs/changelog/2026-08-04-preview-p4-hdr-bloom.md`.

### Fixed

- **Export not WYSIWYG vs Video preview.** Spectrum instances (style/position/
  attach), live draft style tweaks, and lightning flash undersampling now flow
  into export; Logo **Reset Center** restored. See
  `docs/changelog/2026-08-04-export-wysiwyg-spectrum-logo-parity.md`.
- **Black live Video preview after P0 Alpha_Lock.** End-of-frame alpha force used
  `moderngl.Context.clear` with a color mask; ModernGL ignores the mask and wiped
  RGB to black every frame (textures still uploaded). Now uses raw GL
  `glColorMask`+`glClear`. See
  `docs/changelog/2026-08-04-preview-black-moderngl-alpha-clear.md`.
- **Video export GLSL `noise2` crash on some GPUs.** Smoke shader helper renamed
  to `smoke_hash_noise2` so driver-reserved `noise2` overloads no longer abort
  compile. Failed-export refunds clamp `reason` to 500 chars (desktop + API) so
  traceback dumps no longer block allowance restore. Music preflight skips the
  API when From/To dates are inverted. See
  `docs/changelog/2026-08-04-export-glsl-noise2-and-refund-clamp.md`.
- **Preview see-through on some GPUs.** Soft glow / additive spectrum, particle,
  and lightning draws no longer punch alpha holes in the Qt OpenGL framebuffer
  under the frameless translucent window. Standalone Alpha_Lock hotfix — playlist
  glass is **not** included. See
  `docs/changelog/2026-08-04-preview-opaque-alpha-p0.md`.
- **Preview GL diagnostics were invisible on user machines.** OpenGL init /
  background / logo upload breadcrumbs now write to
  `%LOCALAPPDATA%\Camxora\logs\preview-gl-diag.log` and important lines also
  appear in the daily `camxora-*.log` as `[preview-gl]`. Copy Diagnostics
  includes `glReady` / `lastGlError` / GPU info. Init/FBO failures show an
  opaque error panel (no desktop hole). See
  `docs/changelog/2026-08-03-preview-gl-diag-logging.md` and
  `docs/changelog/2026-08-04-preview-p1-diag-failure-ux.md`.
- **Video inspector scrub felt laggy with live preview.** Allowlisted glow /
  opacity / barWidth / particle size-opacity updates patch the live preview
  template without a full normalize each tick; scrub runs at 20 FPS and
  canonical-flushes when idle. See
  `docs/changelog/2026-08-04-preview-p2-interactive-perf.md`.
- **Frameless rounded chrome keeps `WA_TranslucentBackground` by design.**
  Audit confirms `#window_surface` is the opaque backplate; preview
  see-through is handled by P0 Alpha_Lock, not by removing window
  translucency. Safer DWM-only corners deferred. See
  `docs/changelog/2026-08-04-preview-p3-chrome-audit.md`.

## [1.0.20] - 2026-08-04

### Fixed

- **GPU export crashed with `NameError: scroll_spectrum_heights is not defined`.**
  The 1.0.19 ship-cut dropped the Raise Scroll import while leaving call sites.
  Import restored; regression test + P5 ship-safety gate added so P0–P4 merges
  cannot lose it again. See
  `docs/changelog/2026-08-04-scroll-spectrum-heights-import.md`.

## [1.0.19] - 2026-08-04

### Fixed

- **Export crashed on older NVIDIA drivers.** Bundled FFmpeg NVENC needs driver
  570+ (API 13.0). When the installed driver is older, export now probes NVENC
  first and falls back to software encode (libx264) instead of failing with
  `BrokenPipeError` / “nvenc API version”. See
  `docs/changelog/2026-08-04-export-nvenc-driver-fallback.md`.

### Changed

- Ship cut: **DistroKid / WAV automation** and **playlist glass polish** are
  excluded from this installer (not ready). Same per-device path + spectrum
  fixes as 1.0.18. See `docs/changelog/2026-08-04-desktop-1.0.19-ship-cut.md`.

## [1.0.18] - 2026-08-04

### Fixed

- **MP3 downloads / Progress / Auto-Video no longer need an app restart** after
  per-device Suno path setup. Download polls hydrate and push this PC's Suno
  root mid-session; Progress and Auto-Video disk checks use the remapped local
  run folder instead of a stale cloud AppData path. See
  `docs/changelog/2026-08-03-per-device-workspace-paths.md`.
- Includes everything from **1.0.17** (per-device media folder roots + Spectrum
  Save / Row Width / Raise Scroll + 1.0.16 force-update).

## [1.0.17] - 2026-08-03

### Fixed

- **Same account on two PCs keeps separate media folder roots.**
  `sunoOutputDir`, `downloadsDir`, `mergedDir`, and image sample/output dirs are
  stored per-machine under
  `%LOCALAPPDATA%\Camxora\users\{userId}\device-workspace-paths.json` and win
  over stale cloud paths on login. The active desktop still pushes its roots so
  server run-dir planning matches this PC. Pending Suno MP3 downloads planned
  under another machine's path are remapped onto the local Suno root
  (`channel/date_album` preserved). See
  `docs/changelog/2026-08-03-per-device-workspace-paths.md`.
- Spectrum Save overwrite no longer reloads the stale Orbit Spikes / original look; live `spectrumInstances` are flushed into the save patch (existing + new templates).
- Linear spectrum **Row Width** restored (full preview span at 1.0); geometry no longer hard-capped at 80% frame width.
- Spectrum **Raise Scroll** helpers/UI restored (`frequencyScroll`) so preview/export imports stay consistent.
- Includes everything from **1.0.16** (force-update visible Setup progress +
  mid-install reopen handling).

## [1.0.16] - 2026-08-03

### Fixed

- **Force update looked finished when Setup was still installing.** After
  download, Camxora claimed “Install ready” and quit while Inno could still
  take minutes. Reopening the desktop icon mid-install showed the old
  version (e.g. 1.0.14). Force update now launches Setup with a **visible
  progress window** (`/SILENT`, not `/VERYSILENT`), tells users to wait for
  that window, verifies `app-version.txt` before relaunch, and persists a
  mandatory update so a mid-Setup reopen shows “Finishing update…” / Try
  again instead of a silent old build. See
  `docs/changelog/2026-08-03-force-update-visible-install.md`.

## [1.0.15] - 2026-08-03

### Fixed

- **Same account on two Windows machines no longer floods
  `PermissionError` for the other PC's profile paths.** Account-synced
  folders like `C:\Users\<other>\AppData\Local\Camxora\...` are rejected
  *before* any `mkdir` (workspace defaults, filesystem helpers, pending
  music downloads), replaced with this machine's local defaults, and logged
  once as a quiet warning. Shared drives (`D:\`, `E:\SUNO`, etc.) stay as-is
  when usable. See `docs/changelog/2026-08-03-cross-machine-path-locality.md`.
- **Flaky pydantic import crash on startup could exhaust a single retry.**
  Launcher now retries up to 4 times with growing backoff, clears partial
  imports between attempts, writes a recovery line when a later attempt
  succeeds, and falls back to extra crash-log locations if `%LOCALAPPDATA%`
  is unwritable.
- **Spectrum / logo / lightning preview drag left a ~6% gap at the top and
  bottom.** Drag clamp `margin_frac` was still `0.06` on the release line;
  the flush-edge fix (`0.0`) from `feat/lightning-layers` never landed here.
  Centers can now sit flush on the preview edges. See
  `docs/changelog/2026-08-03-preview-drag-flush-edges.md`.
- Includes everything from **1.0.14** (Continue → Merge no longer re-gated
  on export background PNG / catalog template).

## [1.0.14] - 2026-08-02

### Fixed

- **Continue → Merge re-gated on export readiness** (background PNG + catalog
  template), so merge failed with a vague “missing MP4s, image assets, or a
  catalog template” even when MP4s were ready. Merge now uses a merge-only
  candidate (run folder + branch). Export still reports the specific readiness
  failure; API-recovery toasts no longer claim “resuming” when nothing starts.
  See `docs/changelog/2026-08-02-merge-skip-export-readiness.md`.

## [1.0.13] - 2026-08-01

### Fixed

- **Login screen always showed a "Production API"/"Sandbox API"/etc. badge,
  even in production installers.** The main app shell already hid this badge
  for production builds, but the login screen had its own fallback label that
  unconditionally displayed the resolved environment — including the literal
  text "Production API" — to every end user. The login footer badge is now
  hidden outright for production builds (matching the rest of the app) and is
  only shown for sandbox/dev/local builds, for internal testers. See
  `docs/changelog/2026-08-01-hide-login-env-badge-production.md`.

## [1.0.12] - 2026-08-01

### Fixed

- **"Change Run Folder & Resume" wrote files flat into the picked folder
  instead of recreating the channel/date-album structure.** The picked
  folder is now treated as a base directory: the row's existing
  `{channel}/{date}_{album}` subfolder names are recreated underneath it
  before any MP3s or images are re-downloaded, matching exactly what the
  normal Generate pipeline creates for a new batch. See
  `docs/changelog/2026-08-01-run-folder-recovery-missing-subfolders.md`.

## [1.0.11] - 2026-08-01

### Fixed

- **"Change Run Folder & Resume" left already-submitted songs stuck retrying
  the old (full) folder forever.** Any song already sent to Suno before the
  folder change kept its original snapshotted download path even after the
  row was moved, so the background download sync spammed
  `Not enough free disk space to download MP3, skipping: <old path>` every
  ~5 seconds indefinitely — once per still-pending song in that album, on
  every poll — with no new folder or files ever created for those songs at
  the new location. The recovery flow now repoints each song's tracked
  download state (`output_dir`/`downloaded`) to the new folder as part of
  the move, whether its own re-download succeeded or failed, so the
  background sync stops targeting the dead path. See
  `docs/changelog/2026-08-01-run-folder-recovery-stale-output-dir.md`.

## [1.0.10] - 2026-08-01

Rebuild of 1.0.9 with no desktop code changes — pairs the client with a
same-day **backend** hotfix (`platform_api`) for a production incident: with
2 API workers, every worker independently ran `alembic upgrade heads` on
startup, racing DDL against the other worker's connections and causing a
~30 minute burst of `500` errors across nearly every screen right after a
deploy. Fixed server-side with a Postgres advisory lock serializing startup
migrations across workers; already deployed to sandbox and production. See
`docs/changelog/2026-08-01-migration-worker-race-incident.md` (platform API
repo). Desktop version bumped for release tracking/support purposes only.

## [1.0.9] - 2026-08-01

### Added

- **Change Run Folder & Resume**: right-click a Progress row → "Change Run
  Folder & Resume…" to move a batch/channel to a new folder (e.g. off a
  full/bad drive) and re-download already-successful MP3s (Suno URL first,
  Backblaze fallback) and images there, without re-drafting lyrics/title/album
  or re-requesting Suno generation. Auto-continues the pipeline from where it
  left off after the move completes.
- Disk-space guard (`shared/lib/disk_space.py`, 200MB floor): workspace path
  defaults self-heal off a low-space drive, and MP3 downloads pre-check free
  space, verify written file size against content length, and clean up 0-byte
  leftovers instead of silently producing empty files.
- Async `ProfileMediaCacheWorker` for Settings profile-media downloads —
  removed UI-blocking synchronous network calls that could hang the Settings
  page.
- Bounded one-attempt retry on `PlatformClient.request_bytes()` GET requests
  for transport-level errors ("peer closed connection", timeouts).

### Fixed

- Cross-machine `PermissionError`/`FileNotFoundError`: account-level settings
  no longer propagate one machine's absolute local paths to another — invalid
  synced paths self-heal to the current machine's own defaults.
  `ensure_directory()` caches known-uncreatable paths to avoid repeated
  blocking syscalls on the UI thread (previously caused Settings-page hangs).
- Startup hardening: global exception hooks and a bounded import-retry (with
  module cache clearing) for transient `TypeError: 'NoneType' object is not
  subscriptable`-style failures during early boot.
- Redundant "Saving music defaults..." status flashing fixed to a single
  message per save cycle.

### Changed

- Ported the visualizer/spectrum GPU-rendering overhaul (session presets,
  particle styles, encode pipeline hardening for low-VRAM GPUs) onto the
  current release line.

## [1.0.0] - 2026-07-26

First official production release of the Camxora desktop studio.

### Added

- Music workspace: batch automation (drafts, Suno, album images), History, and Progress export/merge pipeline
- Video studio with GPU visualizer export for long and reel outputs
- Preferences, diagnostics sync, and software-update support
- Production API endpoint (`https://api.camxora.com/api/v1`) and portal (`https://app.camxora.com`)

### Notes

- Sandbox builds remain separate; this installer does not talk to sandbox
- GPU export audio-analysis hardening for low-VRAM / dual-Xeon PCs is documented under `docs/FOLLOWUPS_DESKTOP_GPU_EXPORT.md` (validation held)

## [0.4.3] - 2026-07-25

### Fixed

- **Export stuck on Analyzing audio (1050 Ti / dual Xeon):** cap OpenBLAS/MKL threads during librosa analysis, analyze at 22.05 kHz, reuse onset envelope for beat detection, and emit Loading/Spectrum/Onset/Beats progress so the UI moves
- **Low-GPU parallel export:** GTX 1050 Ti-class (`low` tier) forces pipeline Export workers to 1 even if Preferences is higher

## [0.4.2] - 2026-07-25

### Added

- **Export failure diagnostics:** pipeline/manual export failures persist renderer crash tails (traceback / OpenGL / ffmpeg) into the app log ring buffer so Settings → Send diagnostics captures the real exit-code-1 cause, not only the short summary
- **Export milestone logging:** analyzing audio / cache / encoder stage messages are written to `[export]` logs to diagnose hangs on low-VRAM GPUs (e.g. GTX 1050 Ti)

## [0.4.1] - 2026-07-25

### Changed

- **Force update install + restart:** after download, the same update dialog shows install progress, then Camxora quits so a background helper can finish the silent Setup and relaunch the app (fixes installers dying with the old process / Setup.exe being deleted too early)
- **Update dialog progress:** transparent track + brand purple gradient fill (`#7466F1` → `#A259FF`) instead of cyan on a dark bar

## [0.4.0] - 2026-07-25

### Added

- **Music Mood:** Automation Mood dropdown + Shuffle (persists `defaultMoodId` / `shuffleMood`); batch create sends `mood_id` / `shuffle_mood`; History Mood column; Settings → Moods library (Camxora + user-owned prompts)
- **History Rewrite album 1 / album 2 / title:** right-click regenerates Primary/Secondary album or a song title even after Suno success (bills one album/title draft slot; does not change lyrics or song status). On `suno_failed` / `draft_ready`, **Rewrite title** auto-queues Suno with the new title
- **History batch Rewrite lyrics:** right-click **Rewrite lyrics (N songs)** runs polish→Suno for failed songs with usable lyrics (skips corrupt); optional **Rewrite this song**
- **History status multi-select:** Status filter is a checkable menu (Success / Failed / Pending); pick any combination (OR). Empty selection = All statuses
- **Delete failed batch:** History right-click **Delete failed batch** removes eligible batches (no Suno success/pending audio) after confirm so you can recreate with the correct description
- **Progress right-click Cancel:** Operational rows context menu includes **Cancel Active Export/Merge** to stop the single local pipeline job (or clear stuck busy state) so another **Start Export** can run
- **Music History filters:** Status + Batch dropdown; calendar filter; Show all; fetches up to history window (API max 100)
- **Pipeline Recover failed:** History button scans loaded failures — retry drafts, rewrite→Suno on content-policy rejects, retry other Suno fails
- **Pipeline helper agent (background):** shell coordinator auto-scans history and recovers failed drafts/Suno (cooldown + per-session caps)
- **REQ-2.3 / 2.4 / 2.5 / 3.5 export stack:** GPU spectrum bars, pipelined encode writer, ExportCoordinator, NativeEncodeBridge NVENC, GPU tier helper, shell app thread registry, encode throughput Phase 2a–2e
- Manual export billing (`video_manual`) with refunds on technical fail; Dashboard remaining card + weekly usage chart

### Changed

- **Native NVENC (pipelined NV12):** API v2 `camxora_eb_submit_nv12` + OpenCV pack on writer thread; `CAMXORA_NATIVE_ENCODE=1` selects native export
- **Dashboard weekly chart:** QPainter chart (replaces Qt Charts) for smoother scrolling
- Encode throughput Phase 2c–2e speed-mode tradeoffs; KPI labels: Studio Exports, Manual Exports, YouTube Uploads
- **Rebuild / Force Regenerate MP4:** honor Music → **Auto Merge** after export (same as auto-video)

### Fixed

- **Music plan Image total overcount:** album image estimate is per batch/channel (BG+TH), not N jobs × every song
- **Music plan summary UI:** compact framed estimate under Generate
- **Quit disconnect warnings / quit-safe auto-video:** coordinators disconnect cleanly; no empty-name QThread destroy on close
- **History date filter:** inverted From>To auto-swaps; client-side filter; strict planned-run or created day (no `updated_at` reopen); Last batch ignores date range
- **Calendar arrow changing month:** shell date pickers open calendar popup only (no month step)
- **Lyric rewrite quality gate + mood align:** trim corrupt tails; mood+title+structure context; pipeline helper smart recovery
- **History scroll jump:** poll refresh no longer jumps selection
- **Daemon export cancel / hang / Stop Exporting / Start Merging queue:** cancel kills daemon+ffmpeg tree; cooperative cancel; Stop pauses auto until manual start; Start Merging queues over settings/auto-export; Continue Progress prefers merge when MP4s exist
- **Settings path Open:** `path_row` ignores `clicked(bool)` so Open no longer passes False
- **Video template save / Music Suno retry / export quit teardown / GPU spectrum / visualizer daemon argv** (see prior unreleased notes)

## [0.3.0] - 2026-07-19

### Added

- **Phase 1 export performance:** audio analysis disk cache, warm visualizer daemon, export quality tiers (Draft / Standard / Master), NV12 pipe for fast exports, async double-buffered framebuffer readback
- Export footer shows active codec (NVENC vs CPU x264) and pipe format during encode
- **Tier** control on Video export panel; pipeline auto-export defaults to **Draft** (720p, very fast)

### Changed

- Pipeline and export defaults use **fast** speed mode; manual single export skips spawn throttle
- Export path removes redundant FFmpeg CPU vflip and disables MSAA on export (preview unchanged)

### Fixed

- GPU export progress is monotonic through init (no reset after encoder start)
- Second export of the same MP3 reuses cached STFT analysis instead of re-running librosa

## [0.2.5] - 2026-07-19

### Fixed

- GPU video export progress no longer sits at 0% with a frozen "Initializing GPU renderer..." message; the Progress workspace shows live status (OpenGL, assets, audio analysis, encoder prep) and overall percent advances during multi-track exports

## [0.2.4] - 2026-07-19

### Fixed

- Progress table no longer shows stale text in empty rows after refresh (clearContents + 
emoveCellWidget in operational rows card)
- Packaged builds read `resources/app-version.txt` when frozen so the footer version badge matches the installer (not stale metadata)
## [0.2.3] - 2026-07-19

### Added

- Footer version badge (`v0.2.3`) next to the Sandbox API badge so testers can confirm which build is running
- Bidirectional progress sync: local run-folder truth for export start + background push to `POST /progress/sync-local` after images/export
- Progress export readiness checklist in the footer (run folder PNGs, MP3s, profile template, catalog, auth, `/progress` load)
- **Start Export** button on pending export rows (same path as Rebuild MP4)
- MP3 on-disk naming helpers (`_OK.mp3` / `_Alt.mp3`) in validation messages

### Fixed

- Stale video export state no longer blocks Force Regenerate / Rebuild MP4 with “pipeline already running” when no worker is alive
- Auto-video uses local disk readiness instead of stale API metadata; orchestration poll failures surface in the footer

## [0.2.2] - 2026-07-19

### Added

- Suno sanitize metadata on history, learned-term cache, and online lyrics scan merge
- Desktop distribution: public release API, website `/download` + `/changelog`, admin installer upload

### Fixed

- Progress page Stage / Progress % / Export / Merge alignment when merged MP4s exist on disk (incl. long-only beattok runs) and when export workspace state is stale
- Stuck `suno_pending` reconciliation and one-pass auto-sanitize / auto-retry on sensitive Suno failures

### Changed

- Progress pipeline vocabulary standardized to Not started, Pending, In Progress, Completed; stage label **Converter → Export**, **Merger → Merge**
- Video pipeline automation / channel asset path handling improvements

## [0.2.1] - 2026-07-19

### Added

- Daily quota bank and credit-bypass billing controls (API + admin)
- Suno lyrics blocklist registry with admin UI and client highlighting
- Music genre catalog support for descriptions / streaming metadata
- Desktop single-instance guard (second launch focuses the existing window)
- Diagnostics opt-in sync from Settings (Log page hidden by default)
- First-launch install date for setup notifications
- Website home / features / services copy aligned to the desktop product

### Fixed

- Video template preview background now persists across save/reload
- Music preview duration shows correctly on first play
- Progress page no longer shows the Desktop Download Queue card
- Workflow / Progress polling quieter by default (manual refresh still logs)
- SpinBox up/down arrows visible again in the deep-blue theme
- Sample-pack URL import and streaming metadata sync for admin catalog
- SLAI gpt-5.6 text models and sandbox lyric probing

### Changed

- Channel pricing / plan-tier cost estimates and pricing keys
- Desktop packaging still ships FFmpeg + VC++ via Inno Setup

## [0.2.0] - 2026-07-16

### Added

- Initial sandbox desktop installer pipeline (PyInstaller + Inno Setup)
- Bundled FFmpeg and Visual C++ redistributable bootstrap
