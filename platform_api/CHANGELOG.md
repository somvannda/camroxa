# Changelog â€” Platform API

Backend REST/WebSocket API â€” generation, billing, streaming, image jobs, admin routes, public endpoints.

**Code:** `platform_api/`  
**Policy:** [`docs/CHANGELOG_GUIDE.md`](../docs/CHANGELOG_GUIDE.md)

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
## [2026-12-27] - Pro AI image relay (gpt-image-2.6 / gpt-image-2.6-flare)

### Added

- `proai` image provider (Pro AI relay, OpenAI-compatible images API) with
  `gpt-image-2.6` (background) and `gpt-image-2.6-flare` (thumbnail), both at
  `quality=high`; reference-image support through `/v1/images/edits`.
- Migration `226_proai_image_models_pricing`: seeds credit pricing at $0.02
  sell / $0.015 cost per image (4 / 3 credits at the $0.005 GCV) for every
  image operation, plus matching `ai_model_costs` rows.
- AI Routing accepts `proai`; Key Pool UI, balance panel (`/v1/usage`, CNY),
  health endpoint and capability catalog include the provider.

## [2026-11-17] - Removed CALA provider

### Added

- Admin image-prompt import from CSV/XLS/XLSX/JSON, with duplicate prompt text
  skipped and no overwrites.
- Per-user prompt rotation cycles (`image_prompt_rotation`): every active prompt
  is used once per cycle in random order, then wraps.
- Image-job hold recovery: `hold_units`, `hold_state`, and `provider_invoked`
  on `image_jobs`; the worker now requeues/fails stale `RUNNING` jobs and stale
  dependent thumbnails, refunding the exact hold by `job.id`.
- FAL `flux-2/edit` thumbnail pricing (10 credits, 100% markup over FAL's
  $0.012/MP rate) and `flux-2-pro/edit` (18 credits). Flux.1 image-to-image
  pricing/model was removed because it did not render requested text.

### Removed

- Deleted the CALA HTTP client and removed CALA from image routing, the provider
  gateway, config, dependency wiring, health checks, key-pool/admin provider
  lists, provider enums, and routing validation. CALA is no longer selectable or
  routable. Historical credit/usage rows are intentionally left for audit.

## [2026-11-16] - Admin image prompt library and AI thumbnail text

### Added

- `image_prompt_styles` + admin CRUD at `/api/v3/admin/image-prompts`.
- Desktop prompt source (`custom` / `admin_library`) with per-channel random
  selection from the admin library, least-used rotation, and `last_batch_id`
  avoidance.
- Thumbnail `background_text` mode: the image model receives the generated
  background and renders the exact stored text; the composite path remains as a
  legacy option.
- Migration `205` persists `prompt_style_id`, `source_mode`, and
  `thumbnail_mode` on image jobs. See
  [`docs/changelog/2026-11-16-image-prompt-library-ai-thumbnail.md`](../docs/changelog/2026-11-16-image-prompt-library-ai-thumbnail.md).

## [2026-11-15] - Web Create: retry a failed song instead of only deleting it

### Added

- `POST /api/v3/web-music/generations/{id}/retry` re-runs one failed Simple-mode
  song from the description saved on the row (new charge, queue cap enforced), so
  the web matches the desktop's long-standing "Retry this song". Migration 204
  adds `suno_tasks.lyrics_brief`; failed rows also stop showing after 7 days. See
  [`docs/changelog/2026-11-15-web-music-failed-song-retry.md`](../docs/changelog/2026-11-15-web-music-failed-song-retry.md).

### Fixed

- A retryable lyrics failure refunded the song on the first attempt even though
  the job queue had attempts left, so a slow provider cost the listener their
  song. The row now stays queued until the last attempt; only a content refusal
  (or exhaustion) fails and refunds it.

## [2026-11-15] - Web Create: a refused lyrics prompt says why, and is retried

### Fixed

- A Suno lyrics refusal ("Your prompt contains producer tag ...") reached the
  listener as "This song could not be written", because `musicapi` reported the
  rejected task as `SUCCESS` with an empty body. `write_queued_lyrics()` now
  stores the provider's reason, mapped to something actionable for the artist /
  producer-reference case, and keeps any other detail verbatim. See
  [`docs/changelog/2026-11-15-web-music-lyrics-refusal-message.md`](../docs/changelog/2026-11-15-web-music-lyrics-refusal-message.md).

### Changed

- `_write_simple_song()` retries once without the content-pool opening line when
  the lyrics call fails, so a decorative seed that trips Suno's artist filter no
  longer costs the listener a song (production lost 4 of 5 that way: `low-light`
  was read as the producer tag `lowlight`).

## [2026-11-15] - Web Create: Simple-mode batches survive the edge timeout

### Fixed

- `POST /api/v3/web-music/generate` wrote Simple-mode lyrics inside the request
  by polling Suno for up to 120s, past Cloudflare's ~100s origin limit, so every
  batch after the first song died with HTTP 524 while holding a credit
  reservation. The endpoint now queues the row and returns immediately; the
  worker writes the title and lyrics in `write_queued_lyrics()` (before it takes
  the Suno submit lock) and refunds the song if that fails. See
  [`docs/changelog/2026-11-15-web-music-simple-batch-524.md`](../docs/changelog/2026-11-15-web-music-simple-batch-524.md).

### Changed

- Suno's lyrics poll budget drops from 120s to 45s, so a slow lyrics task fails
  retryably with a real message instead of surfacing as a bare 524.
- The web Create screens treat a 524/gateway timeout as "unknown", explain that
  the song may be queued, and reload the library instead of inviting a retry
  that would charge twice.

## [2026-11-13] - Web Create: distinct titles and lyrics per batch

### Added

- `POST /api/v3/web-music/song-plan` plans a batch of distinct song ideas
  (title, theme, section layout) in one text-LLM call, so one description no
  longer yields ten clones.
- `/web-music/generate` accepts optional `theme` and `structure` from that plan;
  Simple mode uses them to write lyrics for that specific angle while the shared
  description still drives the Suno style.

### Changed

- Simple mode no longer forwards the whole production description to Suno's
  lyrics endpoint, which truncates at 200 characters and therefore returned the
  same lyrics and title for every song in a batch. It now sends a compact prompt
  built from the theme, a content-pool opening line, the section layout and the
  listener's recent titles.
- Generations claim `title_pool` / `openings` seeds when the client did not
  supply a title, finalize them on submit and release them on failure; recent
  titles are passed as an avoid list. Pools stay optional — an empty pool never
  blocks a paid generation.

## [2026-11-10] - Creator Program: publishing, royalties, payouts and tax

### Added

- `POST /api/v3/creator/releases/quick-publish` creates the artist profile on
  first use and publishes a generation in one call. Publishing never requires an
  application.
- Royalty periods with a 10% reserve, creator earnings with a holdback that
  releases hourly, and reserve release after a 90-day dispute window (daily job).
- Payouts in KHR or USD with `gross_micros`, `withheld_micros`, `fx_rate` and
  `payout_amount_minor`; the ledger stays in USD micros.
- 30% US royalty withholding (Cambodia has no treaty), annual statements, and a
  worker-checked `creator_money_audit` trail that rejects UPDATE and DELETE.
- KYC documents encrypted at rest with a purpose-scoped key and served only
  through an authenticated endpoint.

### Fixed

- Payout reconciliation compares earnings against payout gross, so withheld tax
  is no longer reported as drift.
- Reserve release uses the ledger's permitted `release` entry type; it previously
  wrote an entry type the check constraint rejected, failing every release.

See `docs/changelog/2026-11-10-creator-program.md`.

## [2026-11-09] - YouTube quota counts retries on the day they happen

### Fixed

- `quota_status()` counted upload jobs by `created_at` only. Each `(batch, profile, role)` slot keeps one row (`record_upload_result` updates it), so re-uploading an older slot did not count toward the daily cap and Google rejected the transfer with `uploadLimitExceeded`. The query now counts a row when either its creation or its latest attempt (`updated_at`) falls inside the Pacific quota day. No schema change.

## [2026-11-09] - Progress reports the real stage, export, merge, and YouTube state

### Fixed

- Progress mixed a `(batch, profile, role)` upload slot with a **batch-wide** YouTube aggregate, so one channel's successful upload marked its sibling Published and forced the stage to `Done`. Each slot now collapses to its newest attempt, a stale success URL is cleared on a later failure, and the batch fallback is limited to legacy rows with no slot. Terminal rows report Export and Merge as `Completed` instead of `Waiting for image assets`/`—`, a successful upload keeps the row at stage/status `Completed` (the YouTube column carries `Published`), and a failed upload becomes stage `YouTube` / status `Failed`. `record_upload_result` never downgrades a published slot. See `docs/changelog/2026-11-09-progress-status-truth.md`.

## [2026-11-09] - Startup maintenance waits for the restart burst

### Changed

- The studio sweeper, streaming auto-retry and credit-grant maintenance ran immediately at startup, competing with every reconnecting client; the pool looked saturated for 8 minutes after the 2026-11-08 restart. They now start after a 60s grace. See `docs/changelog/2026-11-09-startup-background-grace.md`.

## [2026-11-09] - LRC background tasks no longer log shutdown tracebacks

### Fixed

- Restarts logged `Task exception was never retrieved` / `InterfaceError('pool is closing')` from the fire-and-forget `_upload_web_music_lrc` task. A done-callback now consumes cancelled/successful tasks and downgrades the expected pool-closing case to debug, while still warning on real failures. See `docs/changelog/2026-11-09-lrc-task-hygiene.md`.

## [2026-11-09] - Suno polls remember the owning key

### Changed

- Suno's record-info endpoint is account-scoped, so every poll used to try all 3 active keys (two guaranteed 403s). Polls now read `suno_tasks.suno_key_id` (migration `185`) and try that key first, falling back to a scan and re-pinning if it was rotated. Best-effort: lookup/update failures fall back to the old scan. See `docs/changelog/2026-11-09-suno-owner-key-pinning.md`.

## [2026-11-08] - DB pool acquire timeout + saturation warnings

### Fixed

- Each worker's `asyncpg` pool had **no acquire timeout**, so when all 8 connections were busy a request waited indefinitely. Production `POST /auth/refresh` was seen at 13–90s during the web-music polling incident — the desktop then treated a slow refresh as a dead session. Connections now time out after **10s** (`PLATFORM_DB_POOL_ACQUIRE_TIMEOUT_SECONDS`) with `503 DATABASE_BUSY` + `Retry-After: 2`, and a monitor warns when the pool stays saturated for 30s. See `docs/changelog/2026-11-08-db-pool-backpressure.md`.

## [2026-11-08] - Web-music read path coalesces Suno polls

### Fixed

- `GET /api/v3/web-music/generations/{id}` polled Suno inline across every pool key (30s each), up to three times per request, and the browser calls that route every few seconds. In production those requests reached **215s** and 681 of them exceeded 5s in two hours, queueing unrelated work including `POST /api/v3/auth/refresh` (p95 **13.5s**, max **89.7s**). Read-path polls are now coalesced process-wide: one bounded poll per task per 5s (12s cap), shared across request instances, with the cached row served while another poll runs. See `docs/changelog/2026-11-08-web-music-poll-coalescing.md`.

## [2026-11-08] - Refresh retries after a dropped/slow response

### Fixed

- `POST /api/v3/auth/refresh` treated a rotated-token retry after **15 seconds** as credential theft. Production refreshes take 17–146s under load, so a client whose response was lost (nginx 499/502) retried too late and was forced to sign in again — the desktop showed `Unauthenticated` until it did. The reuse grace is now configurable (`PLATFORM_REFRESH_REUSE_GRACE_SECONDS`, default **180s**) and still rejects genuinely stale tokens beyond it. See `docs/changelog/2026-11-08-desktop-session-refresh-resilience.md`.

## [2026-11-06] — SLAI image model `cx/gpt-6-sol-image`

### Added

- Registered **`cx/gpt-6-sol-image`** as an SLAI image model in `ai/registry.py`, so it appears in AI Routing and the Credits forms. Migration `184_slai_gpt_6_sol_image` clones the `cx/gpt-image-2.5` `credit_pricing` / `ai_model_costs` rows (6 credits background, 8 thumbnail; ~$0.0067/img) and adds the model to the stored image fallback chain after `cx/gpt-image-2.5`, before `fal`. See `docs/changelog/2026-11-06-slai-gpt-6-sol-image.md`.

## [2026-11-05] — Assert the lot tag constraint too

### Added

- `verify_schema_assertions()` also checks that the `credit_wallet_lots` tag CHECK still accepts `admin`. Migration `174` rebuilds tables from `*_archive` snapshots; a rebuild that restored an older definition would drop `admin` and break every comp insert while `alembic_version` looked fine. Comparisons now stringify, so integer-returning assertions work alongside the text ones. See `docs/changelog/2026-11-05-schema-assertion-lots-tag.md`.
## [2026-11-05] — Schema assertions surface on /health

### Added

- `GET /health` returns a `schema` object (`checked`/`ok`/`failures`) and reports `degraded` when a post-migration assertion fails. Production spent days at `alembic_version = 178` with `credit_transactions.reason` still `varchar(100)` while `/health` said `healthy`; the CRITICAL log existed and nobody read it. New `services/schema_status.py` holds the in-process result, written by `runner.verify_schema_assertions()`. It never reports `unhealthy` — the API is still serving. See `docs/changelog/2026-11-05-health-schema-assertions.md`.
## [2026-11-03] — 178 was recorded but never applied; 179 re-asserts it

### Fixed

- Production reached `alembic_version = 178` with `credit_transactions.reason` still `character varying(100)`, so the long-admin-reason fix was not live. Migration `179` re-asserts `TEXT` (a type change to the current type is a no-op in PostgreSQL, and the `178 -> 179` gate guarantees execution). `174` rebuilds tables from `*_archive` snapshots and that deploy logged `DEPLOY_LOCK_NOT_OWNER`, so overlapping runners most likely restored the pre-178 shape.
- `runner.verify_schema_assertions()` now runs after every upgrade and logs CRITICAL (never raises) when a recorded revision's schema fact is missing — starting with `credit_transactions.reason = text`. See `docs/changelog/2026-11-03-migration-178-not-applied.md`.

## [2026-11-03] â€” v3 image charges follow AI Routing again

### Fixed

- `image` still priced from a provider-blind chain (`fal` then `openai`), unlike `music` since 2026-10-05. Production routes background/thumbnail images to `slai / cx/gpt-image-2.5`, so neither named row matched and `_scan_pricing_units()` charged the first `background_image` row in `get_all()` order â€” a stale FAL row â€” producing a **60-credit** debit against the routed **6-credit** SLAI row. The routed provider/model is now tried first, the scan is provider-aware and logs when it takes a foreign row, and `background_image` / `thumbnail_image` bill their own assignment via an optional `operation` on quote/charge/refund. See `docs/changelog/2026-11-03-v3-image-routed-price.md`.

## [2026-11-03] â€” A full deploy can no longer finish HTTP-only

### Fixed

- deploy_production.py reported success while camxora-production-remote.sh left production on its HTTP-only nginx bootstrap: the HTTPS apply was a silent conditional (/tmp config + certificate both present), so pi./dmin. served a certificate that did not match the hostname. The remote script now fails loudly instead of skipping, asserts ssl_certificate is present and probes https://api.camxora.com/health. deploy_production.py re-applies the committed template, reads it back, and fails with DEPLOY_VERIFY_FAILED if any required host lacks TLS â€” even when the remote script itself fails. New scripts/deploy/nginx_guard.py holds the check. See `docs/changelog/2026-11-03-deploy-nginx-tls-guard.md`.

## [2026-11-03] â€” Admin adjust reasons no longer overflow the ledger column

### Fixed

- `credit_transactions.reason` was `VARCHAR(100)` from the initial schema, but `POST /credits/adjust` accepts 255 characters and stores them prefixed with `admin_adjustment: `. A reason longer than ~81 characters failed inside `add_credits` *after* the balance check, so the operator got a 500 and the adjustment silently did not apply. Migration `178_credit_txn_reason_text` widens the column to `TEXT` (binary-compatible in PostgreSQL, no rewrite), matching `credit_grant_claims` and `admin_pending_ops`. See `docs/changelog/2026-11-03-credit-txn-reason-width.md`.

## [2026-11-03] â€” Admin comps expire and unlock the studio

### Fixed

- `CreditService.admin_adjust` already minted an `admin` lot stamped 30 days out, but `expired_lots()` only swept grant/daily_grant/pack/referral, so admin credit was the only wallet credit that never burned. `'admin'` is now in the sweep.
- `LicenseRepository.has_paid_desktop_access()` required `tag = 'pack'`, so a comped licence-less user got a spendable balance the studio gate rejected. The gate now accepts `tag IN ('pack', 'admin')`.

### Changed

- `has_completed_topup_this_month()` and the Telegram ops snapshot also match a positive `admin_adjustment:` ledger entry this month, so a comped Free user keeps V6-Pro / V6-Wild until month end and is badged **PAID**. No synthetic `topup_purchases` row is written â€” revenue, receipts, refunds and referral rewards stay purchase-only, and `subtract_web_topup()` is deliberately not mirrored. See `docs/changelog/2026-11-03-admin-topup-30-day-expiry.md`.

## [2026-10-29] â€” Batch generation is a credit-pack feature

### Changed

- `GET /api/v3/web-music/quota` now always returns `premium_unlocked`, including the legacy (pre-v3) credit path via `_legacy_pack_unlocked()` (pack `topup_balance` or a grandfathered paid subscription). Batch generation is gated on it: the Free plan's 50 monthly credits are single-song only, while a pack purchase unlocks 5 / 10 / 20-song batches. The v3 path already computed it through `WebMusicChargeBridge.premium_unlocked()`.
- `WEB_MUSIC_GENERATE_QUEUE_CAP_FREE` is now **20** (was 2). The unsubscribed cap applied to every packs-only user, so a pack buyer's 5-song batch was rejected at song 3 with *"You already have 2 songs waiting"* before the Suno queue could drain. Both tiers share one number; credits bound the wallet. See `docs/changelog/2026-10-29-web-batch-pack-only.md`.

## [2026-10-29] â€” Streaming report stops counting on-demand WAVs

### Fixed

- `_WEB_MUSIC_MISSING_ASSETS_PREDICATE` still treated an absent `b2_wav_storage_key_*` as a missing companion asset after web-music WAVs became on-demand-only (2026-10-28, never written back to B2). Production paged `web music missing assets: 122` on 2026-10-29 while missing MP3s were `0` â€” the number was tracking generation volume, and the on-demand download path only sets `wav_status_* = 'success'` (never a B2 key), so downloading a WAV also kept the task flagged. The WAV clause is removed from the shared predicate, which also stops the asset recovery pass from spending its 8-task-per-pass budget on WAV gaps it no longer recovers. Package (`package_status <> 'ready'`) and LRC gaps still alert. See `docs/changelog/2026-10-29-streaming-health-ignore-lazy-wav.md`.


## [2026-10-28] â€” Thumbnails are no longer charged before their background exists

### Fixed

- `claim_image_jobs_for_run` selected chained image jobs on `status = 'pending'` alone, and `_run_one_job` placed the wallet hold (`reserve_and_hold_before_provider` Ã¢â€ â€™ `atomic_deduct`) **before** checking whether the job's `source_job_id` had produced an artefact. A thumbnail therefore charged first, waited 10s (`_wait_for_source_job_output`), raised `DependencyPendingError`, and refunded as `image_generation_deferred` â€” to be charged and refunded again on the next sweep. Production on 2026-10-28 showed 21 `v3_image` debits against 14 refunds (67%) for that loop. Chained jobs are now only claimable when their source row is `success` or `failed` (terminal-inclusive, so a failed source still fails fast with a clear message), and `_ensure_dependency_ready` re-checks readiness before the hold, so a not-ready dependency writes no debit and no refund. See `docs/changelog/2026-10-28-image-dependency-gate.md`.

## [Unreleased] - Packs-only billing: 30-day pack credits

### Added

- Free-plan web music is now **V6-Mini-only**. `WebMusicChargeBridge.charge()` receives the requested model and rejects V6-Pro / V6-Wild for Free-plan users until a credit pack is purchased in the same calendar month (or the wallet holds more than the monthly grant). Paid plans are unrestricted. Enforced in the V3 charge path before the wallet debit, so every existing Telegram spend report still fires. See `docs/changelog/2026-10-21-web-music-free-model-scope.md`.
- Free-plan **V6 Pro / V6 Wild previews** on `music.camxora.com`: one 60-second preview per model per billing month, play-only (no MP3/WAV/LRC/SRT), with an Extend-preview upsell. Buying a pack restores full-length tracks. Migration `144_web_music_free_previews`. See `docs/changelog/2026-10-21-web-music-free-previews.md`.
- `desktop_access` on `GET/PATCH /users/me`: true when the wallet has credits and a live `credit_wallet_lots` pack lot (`remaining_units > 0`, unexpired), or a grandfathered paid license/web subscription. `LicenseRepository.has_paid_desktop_access()` backs the same check for the desktop request gate.
- `V3BillingStore.expired_lots()` and `V3BillingStore.restamp_live_lots()`; `PACK_CREDIT_VALIDITY` (30 days) in `wallet_sync`. A pack purchase stamps its own lot and re-stamps every other live lot to one shared expiry date (Option B). See `docs/changelog/2026-10-15-packs-only-billing.md`.

### Changed

- Pack credits now **expire 30 days from purchase**, and lapsed pack lots are clawed back like grants. `expire_unused_grants` is now `expire_lapsed_lots`, and `expired_grant_lots` is now `expired_lots`. The re-stamp only ever extends an expiry, so a prepaid yearly term is never shortened; `daily_grant` lots are excluded. Existing lot expiries are untouched, so grandfathered subscribers keep the term they paid for.
- Web-music packs re-priced to the retired plan ladder: $5 to 1,000, $10 to 2,300, $20 to 5,500 (new tier), $30 to 8,800. Migration `136_packs_only_billing`.
- `ProfileService.create_profile()` no longer enforces the retired per-plan channel allowance; `ensure_profile_capacity()` is a no-op. Name uniqueness and the 100-character limit still apply. See `docs/changelog/2026-10-22-desktop-packs-only-gate.md`.

### Removed

- `POST /api/v3/subscriptions/purchase` and `POST /api/v3/subscriptions/renewal` now return **410 Gone** (`SubscriptionRetiredError`) instead of opening a CutLuy checkout. `GET /subscriptions/my-subscription` and `POST /subscriptions/cancel` stay live for grandfathered subscribers.
- The `User must have active subscription to purchase top-ups` gate in `TopupService.purchase_topup`, which would otherwise have blocked every buyer once subscriptions stopped being sold.

### Fixed

- Telegram spend reports badge a Free-plan user who bought a credit pack this month as **PAID**, not **FREE**. A pack unlocks V6-Pro / V6-Wild for the calendar month, so those generations are paid usage; `_user_snapshot()` now treats a completed `topup_purchases` row like a subscription or studio licence. See `docs/changelog/2026-10-25-telegram-paid-pack-badge.md`.

## [2026-10-18] â€” Pending-downloads poll stays under the desktop 30s timeout

### Fixed

- `GET /music/downloads/pending` ran Suno reconcile and per-batch image-job healing inline (plus a sequential B2 `HEAD` per archived track), pushing the route past the desktop's 30s httpx timeout â€” clients never received the pending list and runs froze at 2â€“4 of 15 tracks. Reconcile and image-job healing now run debounced (60s, per user) in the background, and B2 URL resolution fans out concurrently (8) under an 8s cap that returns partial results. Separately, the reseller's `audiostream.api.box` host now answers `200 audio/mpeg` with a **0-byte body**, so stored/stream URLs are rewritten to the working `tempfile.aiquickdraw.com/r/<id>.mp3` sibling and the dead host is blocklisted. No desktop rebuild required. See `docs/changelog/2026-10-02-pending-downloads-poll-latency.md`.

## [2026-10-14] â€” Admin quota "Used" for songs now matches enforcement

### Fixed

- The admin "Plan quota (this period)" card and the user-facing quota display read the incremental `usage_tracking` counter, which the credits-only v3 charge path no longer increments â€” so every user showed **Used = 0 / full Remaining** while the monthly song cap was still enforced from the real `songs` table. `QuotaTopupService._used_for_kind("music")` and `quota_display_service.get_monthly_quota_status("songs")` now use `count_generated_songs_for_period` (real generations), matching `_enforce_plan_quotas`. No migration. See `docs/changelog/2026-10-14-admin-quota-used-authoritative-songs.md`.

## [2026-10-08] â€” Batch status counts songs, not Suno task rows

### Fixed

- `get_batch_status_counters` counted `suno_tasks` **rows** by status, so a batch whose songs all completed stayed `partial`: a superseded `failed` row made `suno_failed > 0`, and duplicate `success` rows made `suno_completed != drafts_completed`. 19 production batches (all songs `suno_success`) were stuck `partial`. The counters are now **per song**: `suno_submitted = COUNT(DISTINCT song_id)`, `suno_completed`/`suno_failed` from `songs.status`. Finished batches self-heal on the next `refresh_batch_status`. See `docs/changelog/2026-10-08-platform-batch-status-per-song.md`.

## [2026-10-08] â€” Stuck Suno tasks no longer hang `pending` when the provider returns 404

### Fixed

- `reconcile_pending_suno_tasks` caught every poll error with `except Exception: â€¦ continue`, so a task the provider no longer knows (`check_status` Ã¢â€ â€™ HTTP 404) stayed `pending` forever â€” the song never finished and the wallet debit was never refunded (23 stale rows in production, 17 of them one user's). An aged (>30 min) 404 is now treated as terminal: it is reconciled as a failure via the existing `update_status` + `handle_suno_task_update` path, which refunds (`suno_generation_failed`) and refreshes the batch. A fresh 404 (propagation lag) and transient errors keep the old skip. See `docs/changelog/2026-10-08-platform-reconcile-suno-404-terminal.md`.

## [2026-10-08] â€” Retrying a failed Suno song no longer charge-refunds forever

### Fixed

- `suno_tasks` is `UNIQUE(user_id, request_hash)`, and after the #372 change `find_by_hash` skips `failed` rows so a retry regenerates â€” but `create_suno_task` still did a plain `INSERT`, so it collided with the still-present failed row (`duplicate key value violates unique constraint "suno_tasks_user_id_request_hash_key"`). The batch retry path caught that as a failure and refunded, producing a `v3_music` charge Ã¢â€ â€™ `suno_generation_failed` refund on every retry, so a failed song could never regenerate. `create_suno_task` is now an upsert that revives the failed row in place (`WHERE suno_tasks.status = 'failed'`) and reuses its id; a live/successful row is never clobbered. See `docs/changelog/2026-10-08-platform-suno-retry-unique-constraint.md`.

## [2026-10-08] â€” Version 2 no longer stranded by a first-clip success

### Fixed

- `parse_suno_generate_poll` still returned `success` when the upstream status was non-terminal (`FIRST_SUCCESS` / `TEXT_SUCCESS` / `PENDING` / `RUNNING`) but one of the generation's two clips already had an audio URL. `musicapi` holds `FIRST_SUCCESS` while it finishes B2-ingesting the second clip, so a poll during that window marked the task `SUCCESS` with `audio_url_alt` empty; because the task was no longer pending it was never polled again, and Version 2 stayed on "Waiting"/"Loadingâ€¦" forever (Version 1 played and downloaded). A non-terminal status now wins over partial audio and the poll keeps waiting for the terminal `SUCCESS`. See `docs/changelog/2026-10-08-version2-first-success-still-pending.md`.

## [2026-10-07] â€” Partial generation no longer reported as success

### Fixed

- `parse_suno_generate_poll` returned `success` as soon as any clip had an audio URL, before checking the upstream status. A music generation that failed after storing only one of its two clips (`GENERATE_AUDIO_FAILED`) was reported as success with `audio_url_alt` empty â€” Version 1 played while Version 2 stayed stuck. The failure status is now checked first. Part of the both-versions fix; see `docs/changelog/2026-10-07-musicapi-both-versions-complete.md`.

## [2026-10-05] â€” Music provider is a real AI Routing switch

### Added

- `camxora_music_api` is selectable for the `music` operation in AI Routing (provider pattern updated); migration `131_camxora_music_api_music_default` seeds the provider-wide `camxora_music_api / music` price row (10 credits) the no-sub-model lookup needs.

### Fixed

- Web Create on `music.camxora.com` charged 15 credits even when the music pool was switched to musicapi. `music` pricing was hard-coded to `suno`; it now resolves the routed provider (`suno` = 15, `camxora_music_api` = 10) for quote, charge, refund, plan pages, and the create-button label. Generation submit/poll and the worker/callback resolver follow the same switch. See `docs/changelog/2026-10-05-music-provider-ai-routing.md`.

## [2026-10-05] â€” Free monthly grant reset (stop daily restacking)

### Fixed

- A license-less **Free** account was minted a `v3_period_grant` every day instead of once per month: `ensure_period_grant()` anchored the monthly allowance to `billing_today()` when no active subscription context existed, and each lot stayed valid for the full billing cycle (30 days), so grants stacked (~50 credits/day). It now anchors to `billing_month_start()` and expires the lot at the next month start. Licensed plans keep their activation anchor. See `docs/changelog/2026-10-05-free-monthly-grant-reset.md`.

## [2026-10-02] â€” SLAI image model `cx/gpt-image-2.5`

### Changed

- SLAI image generation now uses the provider's renamed model id **`cx/gpt-image-2.5`** (was `slai/gpt-image-2`) in the registry, SLAI client default, and image fallback defaults. Migration `125_slai_image_model_cx_gpt_image_2_5` rewrites existing `ai_routing_assignments` / `ai_routing_image_fallback_chain` settings and renames `credit_pricing` / `ai_model_costs` rows. Cost unchanged (~$0.0067/img). See `docs/changelog/2026-10-02-slai-image-model-cx-gpt-image-2-5.md`.

## [2026-10-02] â€” Paid plan fulfillment connection fix

### Fixed

- Paid plan checkouts were marked `paid` but never fulfilled: `_fulfill_paid_payment()` passed an acquired `asyncpg.Connection` to `CreditRepository`, whose `add_credits`/`atomic_deduct`/`refund` called `pool.acquire()`. The new `ensure_period_grant()` step raised `AttributeError` Ã¢â€ â€™ billing webhook 500 Ã¢â€ â€™ license never activated Ã¢â€ â€™ desktop "Upgrade required". `CreditRepository` now reuses an injected connection. See `docs/changelog/2026-10-02-billing-fulfillment-connection-period-grant.md`.

## [2026-09-22] â€” API v3 production cutover (executed)

### Changed

- `/api/v3` is the live API surface on production; `/api/v1` remains dual-mounted for rollback. Alembic applied through `121_upload_job_permanent_failed`; `credits_only_v3_charge` is **On**.
- Production `admin_portal` and `music_web` rebuilt from the v3 cutover RC; nginx production routes stream/WS under `/api/v3`.
- Executed the credits-only leftover conversion: web-subscription leftover (2 users, 827 credits) and desktop plan quota (`leftover packages Ãƒâ€” 10`; 3 users, 2,200 credits) minted as non-expiring `quota_conversion` credits. Plan per-op credit fields seeded and the `Free` plan row created.
- Added the `kie` provider to production (key pool + last-resort image fallback); draft pricing rows created for review.

### Fixed

- AI routing request schema hardcoded providers as a fixed pattern, excluding `kie`, so saving a kie routing/fallback entry returned 422. Pattern now includes `kie` (PR #142).

### Docs

- Added `docs/API_V3_CUTOVER_RUNBOOK.md` (deploy + rollback).

## [2026-08-05] â€” Desktop 1.1.1 image modes (production)

### Added

- Image **prompt-only** source modes (P0): prefs `imageBackgroundSourceMode` / `imageThumbnailSourceMode` (`prompt_only` | `category` | `personal_reference`). API skips sample/style references for prompt-only BG/TH; thumbnail composite no longer requires a style sample; User reference returns a clear not-ready error until P2. See `docs/changelog/2026-08-05-image-prompt-only-p0.md`.
- `POST /image-jobs/retry` with `force=true` resets successful image jobs for regenerate. See `docs/changelog/2026-08-05-image-prefs-ux-and-force-regen.md`.
- `POST /image-jobs/manual-generate`: today-dated **Not available** batch (`status=manual_image`, `song_count=0`) + BG/TH jobs; runs the clicked kind with normal image-job billing. Migration `082`. See `docs/changelog/2026-08-05-manual-gen-queue-row.md`.
- Pairs with desktop installer **1.1.1** (`CamxoraSetup-1.1.1.exe`). After deploy, **restart image workers** so they load the new code. See `docs/changelog/2026-08-05-desktop-1.1.1-image-prompt-modes.md`.

## [Unreleased]

### Added

- `GET /users` accepts `search` (email / display name / id, `ILIKE`), `role`, `email_confirmed`, `plan_name`, and `is_free` query params, alongside the existing `status` / `date_from` / `date_to`. Plan matching covers active licenses **and** active web subscriptions; `is_free` matches users with neither. See `docs/changelog/2026-09-29-admin-users-search-filters.md`.

### Removed

- Retired the legacy web-music free-daily settings. `web_music_free_daily_limit` (084) and `web_music_free_daily_credits` (095) are no longer read: the active **Free** plan row's `daily_credits` is the single source of truth (a missing row means 0). Alembic `123` deletes the residual `system_settings` rows. See `docs/changelog/2026-09-27-retire-web-music-free-daily-settings.md`.

### Fixed

- Web Create charged for a song that failed to start at Suno but never refunded it: the v3 charge lived in the API process's in-memory `_open_charges`, which the worker (running the submit) never had, so `_release_daily_slot` silently no-oped despite the "Credits were refunded" message. The worker now reverses the recorded `v3_music` debit by reference, idempotently (`CreditRepository.refund_once`), so retried submits cannot double-credit. See `docs/changelog/2026-10-04-web-music-credit-display-and-refund.md`.
- `POST /web-music/generate` was capped at 5 songs/day **per IP** regardless of plan or credit balance, so paid users behind a shared network got 429 `IP_DAILY_LIMIT`. Generation is now gated by credits: users who can pay for a song (paid web subscription, desktop Pro license, or positive spendable balance) are exempt from the per-IP daily cap; signup-farm caps are unchanged. See `docs/changelog/2026-09-27-web-music-credit-gated-generation.md`.

### Added

- Plans store `pricing_features` (one line per /pricing bullet) and `pricing_credit_lines` (captions under the credit number). Admin can patch both. Public catalog returns them. See `docs/changelog/2026-08-26-pricing-two-songs-and-admin-feature-list.md`.

### Changed

- Reconciled production-only hotfixes into `main` for the v3 cutover (streaming/B2 capture + WAV upload, Suno 409/recovery, batch preflight, monthly free reset, tz-aware quota reset, Suno title cap 80, play-lane select, free downloads, Telegram download alerts). Dropped prod-only features never merged or intentionally reverted (quota renewal, DistroKid, signup domain guard, streaming progress/publish gate, waive billing, public subscription terms, genre catalog). Adds Alembic `120`/`121`. See `docs/changelog/2026-09-18-api-v3-hotfix-reconciliation.md`.
- Suno downloads prefer callback/record-info `audio_url` (`audioUrl`) over unsigned `cdn1.suno.ai` `source_audio_url`. See `docs/changelog/2026-08-29-suno-prefer-callback-audio-url.md`.
- Generate quote/charge always uses the Credits page list price. Plan per-op fields are ignored. Public catalogs send `credits_per_generate` from that music rate. See `docs/changelog/2026-08-28-credit-pricing-single-source.md`.
- Song hints use 10 credits = 1 generate = 2 songs (Free 50 Ã¢â€ â€™ 10 songs/day). See `docs/changelog/2026-08-26-pricing-two-songs-and-admin-feature-list.md`.

### Fixed

- Archived and served MP3s now carry a Xing/Info header. Header-less Suno CDN MP3s made ffprobe/players over-report the duration, so an exported MP4 with the real audio length looked shorter than the MP3. MP3s are re-muxed losslessly (`ffmpeg -c copy -write_xing 1`) before every B2 upload and when serving web/admin downloads; a dry-run-first script backfills existing B2 objects. See `docs/changelog/2026-09-24-mp3-duration-header-normalization.md`.
- Desktop MP3 download URLs now append the current object ETag (`get_signed_get_url(..., cache_bust=True)`) so Cloudflare (`media.camxora.com`, 1-year TTL) fetches re-uploaded objects instead of serving stale bytes. Fixes downloads still returning header-less MP3s after the B2 backfill. See `docs/changelog/2026-09-24-mp3-duration-header-normalization.md`.
- `GET`/`PATCH /users/me` now resolve `plan_name` and `onboarding_paid` from an active paid `web_subscriptions` row when there is no license, so paid web subscribers no longer see the desktop **Choose Your Plan** popup after login. See `docs/changelog/2026-10-01-desktop-entitlement-web-subscription.md`.
- `/me/credits` now returns the resolved Free/paid plan and `reset_label` (daily vs monthly). Monthly Free plans are granted on that poll. See `docs/changelog/2026-08-28-credit-reset-label-period.md`.
- Free daily mint no longer stacks 50 credits on every `/me/credits` poll. Lot insert happens first; sandbox `duke@test.com` 4,150 was 83 stacked daily grants. Cutover now snapshots every wallet before/after leftover apply. See `docs/changelog/2026-08-25-daily-grant-idempotent-and-cutover-snapshot.md`.
- `POST /generation/draft` no longer 500s: the router-local `DraftGenerationRequest` was missing `mood_id`/`structure_mode`. See `docs/changelog/2026-09-22-api-v3-rc-test-reconciliation.md`.
- `services/stream_playback_guard.py` imported a non-existent `PLAY_CHUNK_BYTES` (actual `_PLAY_CHUNK_BYTES`), so the module could not be imported at all. See `docs/changelog/2026-09-22-api-v3-rc-test-reconciliation.md`.
- `platform_api` test suite reconciled to current v3 behavior: 2946 passed, 0 failed, 0 collection errors (was 78 failed + 3 broken collectors). See `docs/changelog/2026-09-22-api-v3-rc-test-reconciliation.md`.
- `POST /batches/preflight` and `GET /credits/quota-status` no longer return 500 for accounts whose display credit balance is fractional (e.g. `1970.4442`). `MusicPlanPreflightResponse` and `QuotaStatusResponse` declared `wallet_balance: int`, but `units_to_credits()` returns a float, so Pydantic v2 rejected the value. Both are now `float`, matching `/licenses` and admin user responses. For backward compatibility, `/batches/preflight` emits a whole-number `wallet_balance` so desktop clients <= 1.3.2 (typed `int`) still parse it; the field is informational and unused by the UI.

### Changed

- Cutover: JSON media URLs, Suno callbacks, YouTube OAuth, desktop-release links, geo/auth, and nginx stream/WS are `/api/v3` only. See `docs/changelog/2026-08-26-api-v3-cutover-emitted-urls.md`.
- `/api/v3` is the full canonical API surface (dual-mount of former v1 routers + CutLuy billing + webhooks + wallet). `/api/v1` and `/api/v2` remain temporary. See `docs/changelog/2026-08-25-api-v3-superset-dual-mount.md`.
- Sandbox credits-only billing cutover: plan grants locked (incl. hidden $79 Ã¢â€ â€™ 3000 monthly credits), leftover mint idempotent, `credits_only_v3_charge` On. See `docs/changelog/2026-08-25-sandbox-billing-cutover-v3.md`.
- Fix Free daily mint (`daily_grant` lot tag) and streaming likes wiring that caused music web `/me/credits`, `/web-music/quota`, and `/streaming/library/likes/ids` 500s. See `docs/changelog/2026-08-25-fix-v3-daily-grant-and-likes.md`.
- `GET /api/v3/subscriptions/plans` includes `daily_credits` from DB (was always `0` for Free). Same incomplete-payload class as admin credits-only.
- Admin user-spend uses the unified plan resolver only (no separate Music-tag web-sub path). Sandbox 500 fixed. See `docs/changelog/2026-08-23-wallet-api-audit-e2e.md`.
- Admin user list/detail resolve Plan from license then CutLuy web sub. License list includes web subscriptions. User-spent plan filter matches that resolver. See `docs/changelog/2026-08-23-admin-users-licenses-wallet.md`.
- CutLuy plan fulfill / renew and top-up write the shared wallet (period grant + pack lot). Web leftover conversion is a separate one-shot. Generate and web chrome no longer spend or add v2 remaining. See `docs/changelog/2026-08-23-one-wallet-web-ledger.md`.
- `GET /api/v3/me/credits` mints the Free daily grant so web chrome can show the shared wallet after login. See `docs/changelog/2026-08-23-web-credits-v3-balance.md`.
- Admin usage/finance summaries count v3 period/daily grants and group `v3_music` with music. See `docs/changelog/2026-08-23-admin-v3-plans-and-reports.md`.
- When `credits_only_v3_charge` is On, Web Create uses the same charge model as desktop: plan amounts, no Pro skip, lyrics = `lyric`, Free daily via a v3 lot. CutLuy / `web_subscriptions` still debit v2 for the quoted amount. See `docs/changelog/2026-08-23-web-create-v3-charge.md`.
- Desktop login/refresh with `X-Camxora-Client: desktop` and desktop generate doors require a paid plan. Free accounts get `403 DESKTOP_PLAN_REQUIRED`. See `docs/changelog/2026-08-23-desktop-paid-gate-and-website-pricing.md`.
- Public profile-addon quotes require `is_public`. Addon slots no longer scale monthly song meters. See `docs/changelog/2026-08-22-credits-only-public-cards-and-addon-skus.md`.
- Web Music free daily limit reads the **Free** plan `daily_credits` first. Sandbox deleted `web_music_free_daily_credits`. See `docs/changelog/2026-08-23-credits-only-sandbox-cutover.md`.
- Sandbox Credits-page music price is **10** (was 7.5). `credits_only_v3_charge` is **On** on sandbox only after leftover mint + period grant on a dedicated test license.

### Added

- Credits-only **`/api/v3`** billing (quote/charge/refund, public plans that honor
  `is_public`, leftover conversion dry-run). Uses the same Admin Credits/Plans
  wallet tables as v1. Existing `/api/v1` generate and `/plans/public` are
  unchanged. See `docs/changelog/2026-08-22-credits-only-api-v3.md`.
- Flagged Generate debit via v3 (`credits_only_v3_charge`, default off). When on,
  music/draft/image/video/merge charge the shared wallet and skip quota-first.
  See `docs/changelog/2026-08-22-credits-only-admin-plans-and-generate-flag.md`.
- `GET /api/v1/plans/public` requires `is_active AND is_public`. Hidden $79 /
  channel rows no longer leak onto the website. See
  `docs/changelog/2026-08-22-v1-plans-public-is-public.md`.

### Fixed

- After the email confirmation code, `POST /auth/verify-email` sets login cookies and already-verified emails return success so music-web can open Create. Dual-mounted at `/api/v1` and `/api/v3`. See `docs/changelog/2026-08-25-verify-email-redirect-create.md`.
- Create play Ready with Chrome â€œno supported sourceâ€: concurrent packaging
  left `content_key_id` pointing at an older key than the CXA1 file. Lock +
  skip-if-ready, then repair DB keys from the package header. See
  `docs/changelog/2026-08-25-web-music-play-key-mismatch.md`.
- Library likes 500: `StreamingCatalogService` now accepts the `redis=`
  kwarg `wire_dependencies` already passes. API restart after the ingest
  hotfix loaded the mismatch. See `docs/changelog/2026-08-25-web-music-finishing-b2-ingest.md`.
- Web Create SUCCESS now starts Backblaze ingest. The Suno callback had skipped
  `web_music`, so clips could stay on Finishing forever. Create poll retries
  unready SUCCESS clips. See `docs/changelog/2026-08-25-web-music-finishing-b2-ingest.md`.
- v3 wallet / period-grant SQL no longer selects ambiguous `id` when joining
  `plans` to `licenses`. Sandbox `credit_wallet_lots` / `billing_conversion_runs`
  are owned by the API role.

### Security

- Artist royalty stream accounting: server-validated heartbeats, self-play exclusion, fraud scoring, and catalog geo parity for `/public/streaming`. See `docs/changelog/2026-08-20-artist-royalty-program.md`.
- Protected catalog/Create playback: AES-256-GCM packages, License API sessions, owner-only watermarked downloads, and no Suno/B2 origin URLs in the browser. Unconfirmed users cannot play or export. Theft-vector suite (`test_protected_playback_theft_vectors.py`) covers 1000+ Range-stitch and save-as cases. Production leftover encrypt now also seals the original MP3 object and owner WAV/LRC sidecars (SRT is derived from LRC). See `docs/changelog/2026-08-20-protected-playback.md`.
- Admin blog CRUD (`/api/v1/admin/blog-posts`) now requires `Depends(require_admin)`.
  Unauthenticated list/create/update/delete previously skipped auth. See
  `docs/changelog/2026-08-19-admin-blog-require-admin.md`.
- Unconfirmed accounts can only call session/profile routing endpoints until they
  verify email. Other authenticated routes return 403. See
  `docs/changelog/2026-08-17-email-confirm-gate.md`.
- Music web is Cambodia-only (`CF-IPCountry=KH`; Tor/unknown/missing country blocked). Attack-like generate/auth patterns freeze Create for 6 hours (admin can set 1/6/24/72h). Signup farm caps stay 3/hour and 5/day; freeze is extra. See `docs/changelog/2026-08-18-music-web-geo-gen-freeze.md`.
- Music Web free-credit farm protection: required Turnstile on web register, per-IP signup caps, and a shared 5-song/day network cap. Public music signup stays open. See `docs/changelog/2026-08-18-music-web-signup-farm-protection.md`.

### Added

- AES-128 HLS lane for iOS Safari: ffmpeg packaging at ingest, session-bound `index.m3u8` + key routes, admin HLS backfill. See `docs/changelog/2026-08-21-ios-hls-aes128-playback.md`.
- `GET /api/v1/web-music/licenses/play/{token}` â€” session-bound clamped MP3 stream (server-side CXA1 decrypt, 90s cache) for iOS native HTML audio playback. See `docs/changelog/2026-08-21-ios-native-html-playback.md`.
- `GET /api/v1/web-music/playlists/memberships` â€” owner clip-to-playlist map for Create-page chips. Packaged clips can be added to playlists (ready check matches playback). See `docs/changelog/2026-08-21-playlist-add-packaged-ux.md`.
- Music web play traces: `POST /api/v1/web-music/licenses/client-trace` logs `music_web_play_trace` and stores `playback_events.detail` (migration `114`). See `docs/changelog/2026-08-21-ios-safari-play-trace.md`.
- Overview (`/api/v1/web-music/studio/*`) owner APIs, versioned royalty policy, settle worker, and admin payout/fraud/origin endpoints. Studio tracks are per version (ok/alt), with public = on a public playlist or published catalog. See `docs/changelog/2026-08-20-artist-royalty-program.md`.
- Opt-in artist pages (`/api/v1/web-music/artist-pages`, public list/detail). Multi-page schema with admin `artist_page_limit` (default 1). Create/publish require name, location, country, and at least one genre. Cover crop, contact email, and Facebook/TikTok/Instagram/YouTube links are optional. Typed genres (up to 10) from an expanded music catalog including Khmer/SEA labels. Owners can attach tracks and playlists to a page. See `docs/changelog/2026-08-20-artist-pages.md` and `docs/changelog/2026-08-20-artist-page-attach.md`.
- Telegram ops feed posts signup, login, paid checkout, credit spend, plan-quota
  use, and refunds to a group chat. `/stats` and `/burncredit` reply in-chat;
  burn tables also post at 10:00 PM Asia/Phnom_Penh. See
  `docs/changelog/2026-08-18-telegram-ops-activity-feed.md`.
- Admin user detail lists Camxora Music generations with prompt/settings and
  authenticated MP3 playback. See
  `docs/changelog/2026-08-19-admin-user-generated-songs.md`.

### Changed

- Admin Users keeps live avatar/freeze fields and infers Music **Free** daily
  credits on the list (sandbox table sync). See
  `docs/changelog/2026-08-19-sandbox-admin-users-table-sync.md`.
- Admin Users infers Music **Free** (50 daily credits) for `music_web` users
  without a paid `web_subscriptions` row. Credits show today's used / limit;
  Burned is lifetime `web_music_daily_usage` so midnight reset does not wipe
  the column. Studio debit sums use absolute micro-units. See
  `docs/changelog/2026-08-19-admin-users-lifetime-burn.md` and
  `docs/changelog/2026-08-18-admin-music-free-daily-display.md`.
- Admin `GET /users` includes Camxora Music plan + remaining/limit/burned credits
  from `web_subscriptions` (desktop licenses alone showed "No plan" / leftover
  studio wallet). See `docs/changelog/2026-08-18-admin-users-music-credits.md`.
- Admin `GET /users` includes `products` (Music / Studio tags) from `users.products`.
  See `docs/changelog/2026-08-18-admin-users-product-tag.md`.
- Startup Alembic runner skips leftover sibling heads (retired `084_*` files) and time-boxes upgrades so a hung migration cannot leave the catalog on `Database pool not initialized`. See `docs/changelog/2026-08-17-alembic-skip-leftover-heads.md`.

### Fixed

- Packaged web-music clips can be added to playlists (`add_playlist_item` uses the playback ready check, not origin URLs). See `docs/changelog/2026-08-21-playlist-add-packaged-ux.md`.
- `GET /v2/credits/balance` no longer 500s when a paid subscription is missing `last_credit_reset`. See `docs/changelog/2026-08-20-artist-pages.md`.
- Stream play no longer one-shots a full MP3: `Range: bytes=0-` (and missing Range) is clamped to 256 KiB 206, and the proxy truncates origin bodies that ignore Range. See `docs/changelog/2026-08-19-web-music-stream-range-cap.md`.
- Music-web play no longer kicks a logged-in session to login: geo gate is pure ASGI (does not wrap Range audio), `/stream/ok` and `/stream/alt` are trusted play URLs, and unconfirmed users can still listen. See `docs/changelog/2026-08-18-music-web-geo-gen-freeze.md`.
- Settings ignore unknown `PLATFORM_*` env vars (Telegram ops keys on production must not crash boot). Audio proxy keeps `is_missing_range` for production stream routers.
- `GET /v2/subscriptions/my-subscription` still returns an active web-music subscription when the plan row is missing (LEFT JOIN). Credit balance includes `current_period_end` for the profile next-billing date. See `docs/changelog/2026-08-18-music-web-profile-current-plan.md`.
- Web Music Create: validate title and admin Suno blocklist **before** charging; reject blocked lyrics instead of submitting them; allow Khmer titles; refund if Suno later rejects. See `docs/changelog/2026-08-18-web-music-blocklist-precheck.md`.
- Create workspace `clips[].ready` waits until origin audio actually serves bytes (or B2 has our file). Suno SUCCESS+URL alone is not enough. See `docs/changelog/2026-08-18-music-web-stream-ready.md`.
- Web-music WAV download no longer runs WAV bytes through the MP3-only Suno downloader (RIFF was rejected). WAV URLs mislabelled as `audio/mp4` are accepted; a previous failed conversion is retried; unexpected errors return a retryable 422 instead of a blank 500. Owner play URLs `/stream/ok` and `/stream/alt` are routed again (query-param stream still works). Clip titles can be renamed per Version via `title_ok` / `title_alt`. See `docs/changelog/2026-08-18-music-web-workspace-follow-playing.md`.
- Login no longer 500s on invalid credentials or lockout: import `AccountLockedError` in the auth router. See `docs/changelog/2026-08-17-sandbox-login-alembic-hang.md`.
- Web music lyric/style assist: accept full 5000-character lyrics on `generate-styles`, and return a clear retryable 502 when the text LLM is down. See `docs/changelog/2026-08-17-music-web-generate-assist.md`.
- Create playback: return stored vocal/slider settings and clip durations; proxy play through the API with HTTP Range (do not 302 to Suno/B2). See `docs/changelog/2026-08-17-music-web-create-playback.md`.
- Catalog play-url no longer returns a signed B2 URL; `/public/streaming/tracks/{id}/stream` proxies Range audio the same way. See `docs/changelog/2026-08-17-catalog-playback-proxy.md`.
- Public streaming catalog JSON omits origin audio fields (`storage_key`, `suno_audio_id`). See `docs/changelog/2026-08-17-music-web-no-origin-audio-urls.md`.
- Startup Alembic runner skips leftover sibling heads and time-boxes upgrade so sandbox cannot hang on broken merge stubs.

### Changed

- Web-music Simple `prompt` max is **5000** (Suno V5 custom lyrics); empty Simple style falls back to the description (1000-char style cap). See `docs/changelog/2026-08-18-web-music-simple-prompt-suno-limits.md`.
- Web-music generation clips include `duration_seconds` from stored Suno durations (`104_suno_task_durations`). See `docs/changelog/2026-08-17-web-music-clip-duration.md`.
- Unconfirmed users cannot call authenticated product APIs (including web-music generate) until they verify email. See `docs/changelog/2026-08-17-music-web-email-confirm-lock.md`.
- Web-music checkout/top-up fulfill only the bound CutLuy payment, allowlist return/checkout URLs, and rate-limit purchase + status poll. See `docs/changelog/2026-08-17-music-web-checkout-security.md`.
- Web-music CutLuy payments no longer attach the portal `payment_link_id`. Status poll endpoints fulfill subscription and top-up credits if the webhook has not already run. See `docs/changelog/2026-08-17-music-web-owned-checkout.md`.

### Added

- `suno_tasks.stream_ready_ok` / `stream_ready_alt` (migration `106`) so Create Ready means the file actually streams. See `docs/changelog/2026-08-18-music-web-stream-ready.md`.
- `PATCH /api/v1/web-music/generations/{id}` updates a Create-workspace song title. See `docs/changelog/2026-08-18-music-web-workspace-follow-playing.md`.
- Web music public discovery endpoints: `/web-music/public/playlists`, `/web-music/public/artists`, `/web-music/public/artists/{user_id}`. See `docs/changelog/2026-08-17-web-music-explore-public-playlists.md`.
- Public recent tracks endpoint `/web-music/public/tracks/recent` and public playlist streaming access for explore playback.

### Changed

- `get_user_subscription` returns only active paid subscriptions (fixes pending checkout showing as Starter on profile).
- User profile photo upload and avatar media route; web music generation likes for player heart button.
- Streaming public artist list includes `avatar_url` for uploaded profile photos. See `docs/changelog/2026-08-17-streaming-artist-list-avatars.md`.
- Web music download hardening: MP3-only Suno fetch, play tokens, download rate limits, B2 backfill on fallback. See `docs/changelog/2026-08-17-web-music-download-hardening.md`.
- Web music LRC cached on Backblaze (`101_web_music_b2_lrc_storage`); playback and streaming play-url require login (free users can play). See `docs/changelog/2026-08-17-web-music-lrc-b2-login-playback.md`.
- Web music credit hardening (P0): async Suno failure refunds, subscription period enforcement, 15-min maintenance loop, removed public `/v2/credits/consume`. See `docs/changelog/2026-08-17-web-music-credit-hardening-p0.md`.
- Web music credit hardening (P1): refund to monthly/top-up pools from debit metadata, reservationÃ¢â€ â€™task debit linking, refund idempotency index, removed v2 `credit_wallets` updates. See `docs/changelog/2026-08-17-web-music-credit-hardening-p1.md`.
- Web music credit billing polish: simple-mode Suno lyrics included in song charge (credits reserved first); yearly plans refresh monthly credits every 30 days. See `docs/changelog/2026-08-17-web-music-credit-billing-polish.md`.

See `docs/changelog/2026-08-17-music-web-profile-likes-avatar.md`.

### Changed

See `docs/changelog/2026-08-17-web-music-lrc-srt-pro-gate.md`.

### Added

- `PATCH /api/v1/web-music/workspaces/{workspace_id}` to rename a user's workspace.

See `docs/changelog/2026-08-17-web-music-workspace-rename.md`.

### Added

- Web music playlists API and migration `096_web_music_playlists`.

See `docs/changelog/2026-08-17-music-web-downloads-playlists-cutluy.md`.

### Changed

- Web music generation clips expose Suno cover URLs; advanced create settings persist on `suno_tasks`; timed lyrics download (LRC/SRT) via Suno alignments; migration `098_web_music_suno_cover_urls`.

See `docs/changelog/2026-08-17-web-music-workspace-track-ui.md`.

- Web music downloads require paid subscription (free users can still stream/play).
- CutLuy v2 subscription/top-up checkout uses `/v1/payments` with admin DB credentials (KHQR checkout URL).

See `docs/changelog/2026-08-17-music-web-downloads-playlists-cutluy.md`.

- Web music billing is fully credit-based: free users get 50 daily credits (5 songs), subscribers use monthly + top-up pools.

See `docs/changelog/2026-08-17-web-music-unified-daily-credits.md`.

- Web music style AI prompt expands user Styles field into Suno-ready production text.

See `docs/changelog/2026-08-17-web-music-style-prompt-enhancement.md`.

- Auto-generate lyrics draft prompt limit raised to **5000** characters (was 500).

See `docs/changelog/2026-08-17-web-music-lyrics-prompt-5000-char-counts.md`.

### Added

- `web_music_lyrics` credit-priced operation; migration `094_web_music_lyrics_pricing` fixes style pricing units.

See `docs/changelog/2026-08-17-web-music-section-errors-lyrics-billing.md`.

- Web music workspaces API and migration `092_web_music_workspaces`.

See `docs/changelog/2026-08-17-web-music-create-ui-workspaces.md`.

- Web music v2 subscriptions/top-ups: CutLuy checkout, webhook routing, credit balance API.
- Email verification page (`/verify-email`) with resend; register redirects after signup.
- Shared compact auth form shell for login/register.
- Admin `/plans` web music section: manage music subscriptions and top-up packs separately from desktop.

See `docs/changelog/2026-08-16-admin-web-music-plans.md`.

### Fixed

- CutLuy credentials load from `PLATFORM_CUTLUY_*` settings; v2 DB adapter and plan queries use `monthly_song_limit`.
- Subscription plans API parses JSONB `features` correctly.
- Register no longer 500s when Turnstile token is omitted: removed inner `get_settings` import that shadowed module scope.

### Added

- Automatic Backblaze B2 upload for web music MP3s and WAVs (permanent storage)
- Migration `087_web_music_b2_storage` adds B2 storage keys for both MP3 and WAV files
- Web music download/stream endpoints now serve from Backblaze when available, fall back to Suno CDN
- WAV downloads are now free (no credit cost) and permanently stored
- Simplified storage structure for web music: `web-music/{user_id}/{song_slug}-{variant}.{mp3|wav}`
- See `docs/changelog/2026-08-16-web-music-backblaze-auto-upload.md`

- Music-web product tag (`users.products`) and `/api/v1/web-music` generate /
  list / status / MP3 download. Auth-only (no desktop license or channel
  profile); **5 free songs** then Upgrade to Pro (`web_music_free_daily_limit`,
  default 5, lifetime). Create polls sunoapi.org record-info if the callback
  is slow. See `docs/changelog/2026-08-15-music-web-suno-create.md`.
- Music-web Suno advanced options: V5/V5.5 model selector, negative tags, vocal
  gender, style weight, weirdness constraint, audio weight. Added
  `POST /api/v1/web-music/generate-draft` for auto-generating lyrics and title.
- Music-web WAV downloads: `/api/v1/web-music/generations/{id}/download-wav`
  with on-demand Suno WAV conversion. Tracks WAV task IDs and URLs in
  `suno_tasks` (migration `085`). Polls Suno for conversion status (up to 3
  attempts). See `docs/changelog/2026-08-16-music-web-wav-downloads.md`.
  See `docs/changelog/2026-08-15-music-web-suno-advanced-options.md`.
- Music-web security hardening: IP-based abuse detection, rate limiting on all
  endpoints, strict input validation, atomic quota enforcement, comprehensive
  logging. Prevents account cycling, quota bypass, and API key theft.
  See `docs/changelog/2026-08-15-music-web-security-hardening.md`.
- Music-web geo-restrictions & daily limits: Changed to 5 songs **per day**
  (was lifetime), added per-IP daily limits (5/day), Cambodia-only access,
  VPN/proxy blocking. Enforces daily reset, prevents multi-account abuse.
  See `docs/changelog/2026-08-15-music-web-geo-vpn-daily-limits.md`.


### Fixed

- Production admin user-detail 500 for studio accounts with channel profiles: `upload_path_exists` was used after the import was replaced by avatar helpers. See `docs/changelog/2026-08-18-admin-user-details-upload-path-import.md`.
- Desktop Progress no longer stays on **Image / background still in progress**
  after image jobs succeed. Generation-complete (job success) is separate from
  export-ready (local PNG). `long_ready` is not faked from Windows paths the
  API host cannot open, so desktop export/automation is unchanged. See
  `docs/changelog/2026-08-16-progress-trust-image-job-success.md`.
- Admin period quota top-ups (image/song/draft/etc.) are now honored by
  subscription coverage. Previously the admin UI showed remaining allowance
  but generation still demanded wallet credits. See
  `docs/changelog/2026-08-16-image-topup-plan-cover.md`.

- Admin User Spent Song chip (`S`) was always 0% because usage is stored as
  `music` and the page reads `song`. Also fold `video_manual` into the Video
  meter. See `docs/changelog/2026-08-16-user-spent-song-meter.md`.

- Pipeline Ops no longer treats leftover streaming-archive 403s (expired
  `cdn1.suno.ai` MP3 URLs) as a live pipeline Error. Those stay on the
  streaming chip; music+image complete rows promote to Done. Desktop Progress
  sync no longer bumps `batches.updated_at` when status is unchanged. See
  `docs/changelog/2026-08-16-pipeline-stale-streaming-error.md`.

- Suno CDN `{id}.m4a` (Opus-in-MP4) URLs are rewritten to `{id}.mp3` before
  persist / pending download / streaming fetch. Non-MPEG bodies are not stored
  as MP3. See `docs/changelog/2026-08-15-suno-prefer-real-mp3.md`.
- Opening Software Updates clears a leftover draft when its installer file is
  gone (e.g. 1.2.6 settings after `Camxora-1.2.6.exe` was deleted). Draft
  resets to the live release instead of showing a download URL with no row in
  Uploaded installers. See
  `docs/changelog/2026-08-13-stale-draft-missing-installer.md`.
- Draft / Unpublish / delete of a desktop release no longer leave that version
  public. Live snapshot is separate from draft; rollback restores the previous
  live version and unpublishes matching Release notes. See
  `docs/changelog/2026-08-13-force-update-draft-restore.md`.

### Added

- Admin Job Queue ops board APIs: list durable jobs with user/error/worker, recent `image_jobs` failures, and enriched busy-worker metrics. Worker ids include stage label (`CAMXORA_WORKER_NAME`). See `docs/changelog/2026-08-11-job-queue-ops-board.md`.

### Fixed

- Batch create with `structure_mode` `ai_free`/`suno` no longer resurrects Structure Shuffle from saved `shuffleStructure` settings after the request clears it. See `docs/changelog/2026-08-10-suno-structure-mode.md`.
- Image prompt over the **5000**-char allowance is rejected before wallet hold / provider calls (exact API error, no truncation) and does not burn fail-absorb retries. Image-only gate (text/LLM limits unchanged). Image jobs + ledger record routed vs executed provider; profile `image_config.provider` ignored. Migration `083` drops unused OpenAI image fallback hop. See `docs/changelog/2026-08-08-image-provider-truth-prompt-limit.md`.

### Changed

- AI Structure lyric mode uses genre-aware viral layout seeds + batch avoid-list so section sequences vary (still no production-description text in lyric prompts). Seed pool expanded with extra EDM/electronic/dance families. See `docs/changelog/2026-08-08-ai-structure-viral-diversity.md`.

### Added

- Provider credit cards show **today used / remaining** from UTC day-start balance drop (`used_today` on `/admin/provider-key-balances`). See `docs/changelog/2026-08-07-admin-provider-today-usage.md`.
- Admin usage summary includes `credit_pack_revenue_cents` / `credit_pack_payment_count` (fulfilled credit-pack checkout cash) for the dashboard money glance. See `docs/changelog/2026-08-07-admin-dashboard-live-ops.md`.
- `GET /api/v1/health` alias of root `/health` so same-origin admin portals can
  reach health via nginx `/api/` proxy. See
  `docs/changelog/2026-08-06-admin-health-via-api-proxy.md`.
- `GET /health` includes `environment` and `environment_label` (stagingÃ¢â€ â€™Sandbox,
  productionÃ¢â€ â€™Production) for admin API Health Ã‚Â· System Status. See
  `docs/changelog/2026-08-06-admin-api-health-env-label.md`.

### Changed

- Batch run directories are portable relative keys (`channel\date_album`) only â€” API no
  longer stores machine absolute `C:\Users\...` / `D:\...` paths for new planning,
  download sync, or local progress sync. Legacy absolute rows are stripped to the
  trailing key on write/heal. Desktop joins its local Suno root. Image job
  `output_image_path` values use the same portable join (no Linux-cwd resolve).
  See `docs/changelog/2026-08-06-app-owned-run-paths-and-missing-mp3.md`.
- Category image samples use **admin VPS packs only** â€” no fallback to desktop
  `imageBackgroundSamplesDir` / `imageBgSamples` on the API host. Empty packs return
  a clear ValidationError (switch to Prompt only or upload packs).
- `POST /progress/sync-local` rewrites `batches.ok_run_dir` / `alt_run_dir` only when
  `persist_batch_run_dir=true` (Change Run Folder). Background sync updates channel
  assets only and leaves legacy absolute batch paths untouched.

### Fixed

- Image force-regen / NULL `input_image_path`: runtime no longer treats `None` as
  path literal `"None"` (Image reference file does not exist). Falls through to
  Category sample rotation. See
  `docs/changelog/2026-08-06-connect-error-and-null-sample-path.md`.
- Suno success with `audio_id_alt` but empty `audio_url_alt`: synthesize
  `https://cdn1.suno.ai/{id}.mp3`, persist on redownload/reconcile/callback, and
  include those rows in reconcilable polls (previously only healed when *both*
  URLs were missing).

### Added

- SLAI remaining balance on Admin key balances: live credits via `availableUnits / 1_000_000` from `GET https://slai-api.slai.shop/v1/balance`. See `docs/changelog/2026-08-05-slai-provider-key-balance.md`.
- Fail/retry absorb daily budget can be set from Admin Settings (`system_settings.daily_fail_absorb_budget` overrides `PLATFORM_DAILY_FAIL_ABSORB_BUDGET`). See `docs/changelog/2026-08-04-admin-fail-absorb-ui.md`.
- Admin `GET /admin/user-spend`: multi-user est. COGS rollup (wallet + plan-included list value), plan meters, soft-overage / margin-risk alerts, and per-COG breakdown for the User Spent page. See `docs/changelog/2026-08-04-admin-user-spent.md`.
- Admin period quota top-ups: `user_period_quota_topups` migration `081`, `POST /users/{id}/quota-topups`, details `quota_period` snapshot; dual-control credit adjust default off (`PLATFORM_ADMIN_ADJUST_DUAL_CONTROL_CREDITS=0`). See `docs/changelog/2026-08-04-admin-user-quota-topup.md`.
- Pipeline stuck-batch housekeeping: scheduled in-process scan (PipelineStuckAlertService) detects batches with no draft/Suno/image/asset activity for 15+ min (configurable) that aren't fully complete on every configured channel role, and pushes a throttled admin:pipeline_stuck_alert WebSocket alert to every admin (same fan-out as admin:abuse_alert). New GET /admin/pipeline/stuck for an on-demand view of the same detection. See docs/changelog/2026-08-01-pipeline-stuck-batch-alerting.md.
- Restored admin Pipeline Ops API (`/admin/pipeline/board`, batch detail, owner-charged retries via job_queue). See `docs/changelog/2026-08-02-admin-restore-pipeline-ops.md`.
- Pipeline Ops board no longer requires desktop filesystem paths for stage/status; promotes Image Ã¢â€ â€™ Converter/Streaming/Done from image jobs + stream uploads.
- Admin `GET /admin/provider-key-balances`: remaining credits/money per key-pool label (Suno/DeepSeek/Fal/SLAI live; OpenAI marked unsupported). See `docs/changelog/2026-08-02-admin-provider-key-balances.md` and `docs/changelog/2026-08-05-slai-provider-key-balance.md`.

### Changed

- Phase 1c: `execute_batch` priority 25 (above draft/Suno) + stage multi-workers (`draft`/`suno`/`images` Ãƒâ€”2) via `CAMXORA_WORKER_JOB_TYPES` claim filter; shared key pools handle rate-limit failover. See `docs/changelog/2026-08-02-api-phase1c-stage-workers.md`.
- Phase 1b queue follow-ons: image drains + YouTube uploads move to `job_queue`/`camxora-worker`; `execute_batch` fans out per-song `draft`/`suno_submit`; admin `GET /admin/job-queue/metrics` (queue depth, busy workers, `/progress` p95 alerts). See `docs/changelog/2026-08-02-api-phase1b-queue-followons.md`.
- Phase 1 job queue: `POST /batches` and song draft/Suno retries enqueue durable `job_queue` rows; `platform_api.worker` drains them outside uvicorn. Migration `080_job_queue`. See `docs/changelog/2026-08-02-api-phase1-job-queue.md`.
- Phase 0 API capacity: DB pool `min_size=4` / `max_size=8`; `/progress` only ensures image jobs for batches missing rows (skips the previous every-poll heal loop). Pair with uvicorn `--workers 4` on the host. See `docs/changelog/2026-08-02-api-phase0-capacity.md`.

### Fixed

- Progress `GET /progress`: when `active_only` is set, batch over-fetch uses the full cap (100) so Active + Limit can still return up to N active rows after OK/ALT expansion. See `docs/changelog/2026-08-06-progress-filters-composition.md`.

- Admin user detail no longer reports logos/covers as available when the
  stored upload path is missing on disk, which stopped the admin portal from
  requesting those media URLs and logging 404s. See
  docs/changelog/2026-08-04-admin-channel-profile-media-404.md.
- Parallel draft workers no longer invent extra album folders: Album 1 / Album 2
  and run dirs lock once (SQL `COALESCE` first-wins); songs stick to `ok_album`,
  and Suno downloads prefer locked batch dirs. See
  `docs/changelog/2026-08-03-lock-batch-album-run-dirs.md`.
- Desktop installer publish: version comes from the Software Update form /
  draft (Force update checkbox), not from the installer filename. Filename
  parse is auto-fill only; `CamxoraSetup-*.exe` still parses when present.
  See `docs/changelog/2026-08-03-software-update-setup-filename.md`.
- Startup `alembic upgrade heads` now serializes across worker processes via a Postgres advisory lock â€” with `API_WORKERS` > 1, every worker previously ran migrations independently and concurrently, which raced DDL against other workers' open connection pools and caused a ~30 minute burst of 500s across nearly every endpoint after today's v1.0.9 production deploy. See `docs/changelog/2026-08-01-migration-worker-race-incident.md`.
- Production/sandbox systemd unit templates now set `PYTHONUNBUFFERED=1` â€” stdout was block-buffered, so error tracebacks (including this incident's) were invisible in `journalctl` until a restart. Same incident doc.
- **Production ran a single uvicorn worker**, confirmed live (--workers 1 on a 6 vCPU/11GB box sitting almost entirely idle), while all heavy background work (image job orchestration, Suno streaming uploads, YouTube uploads, batch orchestration) runs in-process on that same one process via asyncio.create_task()/BackgroundTasks â€” the planned separate platform_worker queue process doesn't exist yet. A busy batch could starve unrelated simple requests (/auth/refresh, /users/me) sharing the same event loop, matching desktop-client timeout reports across several releases. Bumped to --workers 2 (systemd unit edited + restarted, verified healthy) and persisted via .deploy/secrets.production.env / deploy-script fallback default so it survives future redeploys. See docs/changelog/2026-08-01-production-api-single-worker-bottleneck.md.
- Dual-channel Suno submit no longer crashes on Secondary daily attribution (`increment_usage` now accepts `count` / `include_monthly`). That mismatch was failing after plan deduct and inflating fail/retry absorb on Retry batch. See `docs/changelog/2026-08-03-usage-tracking-count-kwargs.md`.
- Streaming karaoke LRC: retry Suno `get-timestamped-lyrics` after generation (alignments often empty immediately), and fetch LRC on admin MP3 upload retry. See `docs/changelog/2026-08-03-streaming-karaoke-lrc-retry.md`.
- Admin streaming upload-jobs list returns joined user/song/album/batch/publish detail (UI was showing dashes). See `docs/changelog/2026-08-02-admin-streaming-upload-job-details.md`.
- Generate preflight / wallet soft-overage coverage now scales monthly song/image/draft limits by profile add-on slots (same as quota enforcement). Without this, add-on accounts with empty wallets were blocked when base-plan meters looked full (e.g. images 111+16 > 120 while scaled limit is 480). Insufficient-credits messages now show display credits, not micro-units. See `docs/changelog/2026-08-02-subscription-covers-addon-scaling.md`.
- Progress/export can advance once the **background** image is ready; thumbnail is no longer required for `long_ready` / Converter (YouTube upload still needs BG+TH via `compute_youtube_*_ready`). See `docs/changelog/2026-08-02-export-without-waiting-for-thumbnail.md`.
- Suno blocklist sanitize now replaces spaced/hyphenated variants of blocked terms (e.g. `low-light` / `low light` for `lowlight`), so producer-tag rejects are caught before submit. See `docs/changelog/2026-08-02-suno-blocklist-hyphen-variants.md`.
- Dual-channel batches now attribute **daily** song **and draft** usage to Secondary as well as Primary (monthly package still +1 once on Primary; draft slot math unchanged at Ã¢â€°Ë†`2N+1`). Per-channel draft daily used/limit exposed on `/credits/quota-status` (was always `0/0` in UIs). See `docs/changelog/2026-08-02-quota-multi-channel-charging.md`.

## [1.0.9] - 2026-08-01

Deployed to sandbox and production (`release/desktop-1.0.9`, tag `v1.0.9`). Migration head
merge (`078`) plus `079_image_job_storage_key` applied to both â€” production had not yet
picked up `075_batch_channel_pipeline_complete` or any DistroKid migration, so its upgrade
ran the full `074 -> 075_distrokid_addon -> 076_distrokid_wav -> 077_batch_auto_distrokid ->
078 -> 079` chain (additive schema only; DistroKid's router/services remain unregistered).
See `docs/changelog/2026-08-01-v109-unified-branch-and-migration-merge.md`.

### Fixed

- Completed Progress pipelines no longer reopen when the local run folder is moved/archived; sticky `pipeline_complete` + overlay archive mode. See `docs/changelog/2026-07-28-freeze-completed-pipeline-when-folder-moved.md`.
- Secondary (Album 2) uniqueness: pool seed + AI polish with retries; never clear `alt_album` to Primary on failure; Progress/run-dir no longer copy Primary onto empty Secondary. See `docs/changelog/2026-07-28-progress-filters-and-album2-uniqueness.md`.
- Progress list: `limit` is row count after OK/ALT expansion; over-fetch batches; freeze Update timestamp when stage is Done/Error.
- Secondary album uniqueness hardening: never persist Primary + `II`/`Alt` as Album 2; export/image readiness no longer requires thumbnail for video start. See `docs/changelog/2026-07-28-secondary-album-no-ii-suffix.md` and `docs/changelog/2026-07-28-export-without-waiting-for-thumbnail.md`.
- `list_pending_suno_downloads` (background account-wide MP3 auto-sync) now excludes any channel whose `batch_channel_assets.pipeline_complete` is already `true` â€” previously it kept retrying every already-finished pipeline's failed/skipped download forever, on **every** machine the account logs into, which is what produced unrelated phantom date/profile folders (e.g. yesterday's batch, or an unrelated channel) on a fresh machine. Still-running pipelines (no `pipeline_complete` row yet, or explicitly `false`) keep auto-syncing to any device the account is logged into, by design â€” no per-device scoping yet. See `docs/changelog/2026-07-31-desktop-startup-freeze-hardening.md`.
- Migration `078_merge_pipeline_complete_and_distrokid` â€” sandbox's `alembic_version` had two independent, un-merged heads (`075_batch_channel_pipeline_complete` and the parked/unreleased `077_batch_auto_distrokid` from `feature/distrokid`), which breaks a bare `alembic upgrade head` deploy. This is a schema-no-op bookkeeping merge only; DistroKid's router stays unregistered in `main.py` and ships nothing new. See `docs/changelog/2026-08-01-migration-heads-merge.md`.

### Added

- `image_jobs.storage_key` (migration `079_image_job_storage_key`, after a `078` merge revision reconciling this lineage with the parked, unreleased DistroKid migrations â€” see Fixed) â€” background/thumbnail image job outputs are now durably archived to Backblaze in the background on every successful generation (mirrors the existing MP3 streaming-archive pattern), instead of only living in the API server's local disk cache. `GET /api/v1/image-jobs/{job_id}/output` now falls back to the Backblaze copy (and repopulates the local cache) if the local cache and any client-reachable path are both missing, so a lost server cache no longer means paying the AI provider again to regenerate a previous batch's images. See `docs/changelog/2026-07-31-desktop-startup-freeze-hardening.md` (v1.0.9 part 4).
- `POST /music/downloads/batch-redownload-plan` â€” batch/channel-scoped Suno audio re-download plan (ignores `downloaded_ok`/`downloaded_alt`), powering the desktop "Change Run Folder & Resume" recovery flow. `download_url` is the original Suno URL (primary â€” Suno retains audio 14 days); a new optional `fallback_download_url` carries a signed Backblaze URL (`stream_tracks.storage_key`, archived automatically on every successful Suno callback) for the desktop client to retry with only if the Suno URL is dead â€” Backblaze is never hit proactively. See `docs/changelog/2026-07-31-desktop-startup-freeze-hardening.md` (v1.0.9 update).
