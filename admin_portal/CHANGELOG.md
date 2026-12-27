# Changelog — Admin portal

Internal operations UI — AI routing, sample packs, streaming catalog, marketplace, software updates, blog CMS.

**Code:** `admin_portal/`  
**Policy:** [`docs/CHANGELOG_GUIDE.md`](../docs/CHANGELOG_GUIDE.md)

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2026-11-10] - Creator Program consoles

### Added

- **Payout verification** opens documents through an authenticated endpoint that
  decrypts them; the raw storage key never reaches the browser.
- **Creator payouts** shows gross and withheld per payout, sets the KHR rate for
  a run, and exports a bank CSV that includes the payout currency and rate.
- **Royalty periods** adds reserve release, annual tax statements and a
  reconciliation card that reports whether the ledger agrees with payouts.
- **Money audit** lists every money action with actor, creator and amount. The
  trail is append-only in the database.

### Changed

- Sidebar and page headers use sentence case with no tracked labels; the active
  item is a quiet surface step rather than a gradient.

See `docs/changelog/2026-11-10-creator-program.md`.

## [Unreleased]

### Changed

- The user-detail **Top up credits** dialog says added credits are valid for 30 days, the same clock as a credit pack. See `docs/changelog/2026-11-03-admin-topup-30-day-expiry.md`.

### Removed

- Deleted the unmounted `MusicWebFreeCreditsSection`; free daily credits are edited on the **Free** plan row. See `docs/changelog/2026-09-27-retire-web-music-free-daily-settings.md`.
- **Plans → Web Music Plans** no longer manages subscription tiers. With subscriptions retired, the plan editor is gated behind `MANAGE_SUBSCRIPTION_PLANS` (default `false`) and the section renders a retired notice instead of the create/edit/delete UI. **Pack pricing stays fully editable.** See `docs/changelog/2026-10-15-packs-only-billing.md`.

### Added

- **Pro AI** (`proai`) is a new image provider in Key Pool, AI Routing and the Credits sub-model list, with `gpt-image-2.6` (background) and `gpt-image-2.6-flare` (thumbnail), both `quality=high`. Credit pricing is seeded at 4 credits sell / 3 credits cost per image. See `docs/changelog/2026-12-27-proai-image-relay.md`.
- **`cx/gpt-6-sol-image`** is now an SLAI image option in AI Routing and in the Credits sub-model lists; the SLAI text models `gpt-5.6-sol` / `terra` / `luna` were also missing from the Credits dropdown and are now listed. See `docs/changelog/2026-11-06-slai-gpt-6-sol-image.md`.
- **Users** has search (email / display name / ID) and filters for role, email verified, plan (or Free), status, and registration date range. Also fixes the registration-date filter, which sent `from_date` / `to_date` while the API expects `date_from` / `date_to` and was silently ignored. See `docs/changelog/2026-09-29-admin-users-search-filters.md`.
- Credits-only plan editor has **Pricing page features** and **Pricing credit captions** textareas (one line per bullet / caption). See `docs/changelog/2026-08-26-pricing-two-songs-and-admin-feature-list.md`.

### Changed

- **Settings → AI Routing → Music Generation** can select **Suno** or **Camxora Music API** (Suno-compatible); the provider drives both the generating host/key pool and the credit price (Suno 15, Camxora Music API 10). Provider names now use their display labels. See `docs/changelog/2026-10-05-music-provider-ai-routing.md`.
- AI Routing image fallback chain and Credits SLAI sub-model option now show **`cx/gpt-image-2.5`** (SLAI retired `slai/gpt-image-2`). See `docs/changelog/2026-10-02-slai-image-model-cx-gpt-image-2-5.md`.
- Plans editor grants only. Per-op charge fields removed; Generate costs live on Credits. ≈ Songs follows the Credits-page music list price. See `docs/changelog/2026-08-28-credit-pricing-single-source.md`.
- ≈ Songs is floor(grant / 10) × 2. See `docs/changelog/2026-08-26-pricing-two-songs-and-admin-feature-list.md`.
- All API calls target `/api/v3` only; all hooks, pages, and http-client updated. See `docs/changelog/2026-08-25-clients-api-v3-only.md`.
- Usage operation labels include Web leftover / credit pack. See `docs/changelog/2026-08-23-wallet-api-audit-e2e.md`.
- `/users` drops Tag; Plan and Credits come from the unified catalog and wallet. `/licenses` lists desktop + CutLuy web subscribers. See `docs/changelog/2026-08-23-admin-users-licenses-wallet.md`.
- `/plans` is one table of active credits-only rows with per-op amount columns. ≈ Songs is display-only. Leftover channel SKUs stay collapsed. Live-generate-path banner removed. See `docs/changelog/2026-08-23-admin-plans-table.md`.
- `/plans` is grouped Public / Hidden / Inactive and describes the live v3 generate path. Usage and Finance label v3 charges and show grant issued. Settings Music Web points at the Free plan row. See `docs/changelog/2026-08-23-admin-v3-plans-and-reports.md`.
- Credits-only recast: `/users/:id` wallet + grant remaining (quota table retired); `/usage` / `/finance` / `/user-spent` drop meters; copy-only on licenses, pipeline, fail-absorb.


### Added

- **Plans** has a Credits-only billing card: period grants, per-op amounts, public/hidden,
  and a default-off **Debit Generate via v3** flag. See
  `docs/changelog/2026-08-22-credits-only-admin-plans-and-generate-flag.md`.
- **Playback Audit** lists play and download events and can backfill leftover plaintext packages. Catalog tracks show `package_status`. Admin user-song play/download decrypts encrypted originals (no Suno URL in JSON). See `docs/changelog/2026-08-20-protected-playback.md`.
- User detail shows Camxora Music generations in the music.camxora.com
  workspace layout (list, prompt/settings, in-page player). See
  `docs/changelog/2026-08-19-admin-user-generated-songs.md`.
- User detail: freeze / unfreeze music-web generation for 1, 6, 24, or 72 hours. See `docs/changelog/2026-08-18-music-web-geo-gen-freeze.md`.
- **Plans** and **Settings → Music Web** can set the unpaid Music daily credit
  pool (default 50 credits ≈ 5 songs; 10 credits per song). Presets for 1 / 3 /
  5 songs or 0 (listen-only). See
  `docs/changelog/2026-08-18-admin-music-free-daily-credits-setting.md`.
- Users table infers **Free** for Music-tagged accounts with no paid Music plan
  and shows today's used / daily credits. **Burned** is lifetime Music usage so
  it does not wipe at midnight. See
  `docs/changelog/2026-08-19-admin-users-lifetime-burn.md` and
  `docs/changelog/2026-08-18-admin-music-free-daily-display.md`.
- Users table shows a **Tag** column (`Music` / `Studio`) from `users.products`. See
  `docs/changelog/2026-08-18-admin-users-product-tag.md`.
- Users table **Plan** / **Credits** now include Camxora Music subscriptions
  (`web_subscriptions`), plus a **Burned** column. Studio wallet leftovers like
  `0.04 cr` are no longer mistaken for the Music credit pool. **Burned** is
  Music period usage for Music subscribers, and studio wallet debit spend
  (`cr`) for everyone else. See
  `docs/changelog/2026-08-18-admin-users-music-credits.md`.

### Fixed

- Sandbox Users list rebuilt with production **Tag** / used-total **Credits** /
  **Burned** columns (generated-songs hotfix had left `index.tsx` stale). See
  `docs/changelog/2026-08-19-sandbox-admin-users-table-sync.md`.
- **User Spent** Song allowance (`S`) no longer stuck at 0%. API now maps
  tracked `music` usage onto the song meter. See
  `docs/changelog/2026-08-16-user-spent-song-meter.md`.

- **Pipeline Ops**: leftover catalog-archive 403s no longer fill the board as
  live Error rows with a 1s age. Streaming chip still shows `Failed X/Y`. See
  `docs/changelog/2026-08-16-pipeline-stale-streaming-error.md`.

- Software Updates status card lists **Live** and **Draft** as separate blocks,
  each with its own version and download URL (no longer shows the live 1.2.5
  installer under draft 1.2.6). If the draft installer was deleted, the card
  says the file is missing instead of linking a dead URL.
- Software Updates: Draft, Unpublish, and deleting the live installer restore
  the previous public version (website + force update) instead of leaving the
  newest build live. Status card shows live vs draft. See
  `docs/changelog/2026-08-13-force-update-draft-restore.md`.

### Changed

- **Job Queue** (`/job-queue`) is a live ops board: busy workers with stage/users, tabbed Running/Queued/Delayed/Failed jobs (user, batch, error), and a related image-job failure strip. See `docs/changelog/2026-08-11-job-queue-ops-board.md`.
- Usages / User Spent / Finance show Provider and Model as separate labels (avoids GPT-named SLAI models reading as OpenAI). Pipeline image jobs show provider, prompt length, and error (over **5000** max marker). See `docs/changelog/2026-08-08-image-provider-truth-prompt-limit.md`.

### Added

- **Plans** (`/plans`): Web Music Plans section — manage music.camxora.com subscription tiers and top-up packs separately from desktop channel plans. See `docs/changelog/2026-08-16-admin-web-music-plans.md`.
- Provider credit cards: **today used (red) / remaining (green)** from balance drop. See `docs/changelog/2026-08-07-admin-provider-today-usage.md`.
- Dashboard redesigned as a live ops + money glance board: system/workers health, provider credits, income/COGS/profit/credits purchased, and Top 10 spenders (last 30 days). Layout clarified into Platform API / Database / Workers, key-pool row, per-provider credit cards, then Accounts → Money → Top 10. See `docs/changelog/2026-08-07-admin-dashboard-live-ops.md`.

### Fixed

- Dashboard API Health no longer reads same-origin `/health` (SPA HTML). It
  uses `/api/v1/health` via the nginx API proxy. See
  `docs/changelog/2026-08-06-admin-health-via-api-proxy.md`.

### Added

- Dashboard **API Health · System Status** card and top-bar badge show
  **Sandbox** / **Production** (from `/health` environment fields, with
  hostname fallback). See `docs/changelog/2026-08-06-admin-api-health-env-label.md`.
- Admin Settings **Fail / Retry Absorb** tab: set max platform-absorbed failed gens per user per day (`daily_fail_absorb_budget`). User detail shows today's counter with reset. See `docs/changelog/2026-08-04-admin-fail-absorb-ui.md`.
- **User Spent** page (`/user-spent`): per-user estimated COGS roster with expandable provider × operation breakdown, plan-meter chips, and Over allowance / Margin risk alerts. See `docs/changelog/2026-08-04-admin-user-spent.md`.
- User detail **Plan Quota** card: top up period quotas (draft / Suno / images / export / merge) and wallet credits. Period top-ups expire at billing period end. See `docs/changelog/2026-08-04-admin-user-quota-topup.md`.
- Restored **Pipeline Ops** sidebar page (`/pipeline`): live multi-user board for monitoring active pipelines (stage, stuck, failures, admin retries). See `docs/changelog/2026-08-02-admin-restore-pipeline-ops.md`.
- Dashboard **Provider key balances** panel: remaining credits/money by key name for SLAI, Suno, DeepSeek, OpenAI, Fal (refresh / window focus). See `docs/changelog/2026-08-02-admin-provider-key-balances.md`.
- Job Queue page (`/job-queue`): live depth, busy workers, `/progress` p95, and threshold alerts from `GET /api/v1/admin/job-queue/metrics` (15s poll)
- Users: change password from list (key icon) and user detail Actions — admin reset with session revoke
- Streaming catalog: Plays column on tracks and albums (sum of track plays)
- Streaming catalog: server-side pagination (50/page) with API search + status filters

### Changed

- Sidebar navigation grouped into labeled sections (Overview, Accounts, Billing, Content, Operations, System), including **User Spent**. See `docs/changelog/2026-08-04-admin-sidebar-nav-groups.md`.

### Fixed

- User detail channel logos/covers: do not retry blob fetches on 404; availability
  now comes from API file-existence checks so missing uploads no longer spam
  console 404s. See docs/changelog/2026-08-04-admin-channel-profile-media-404.md.

- Streaming Upload Jobs: API now returns user/song/album/batch/publish fields so cards are not empty dashes. See `docs/changelog/2026-08-02-admin-streaming-upload-job-details.md`.
- Software Updates: Force update publish no longer depends on installer
  filename shape — Version + Force update come from the form; filename parse
  is auto-fill only (`CamxoraSetup-*.exe` still helped when present). See
  `docs/changelog/2026-08-03-software-update-setup-filename.md`.

## [2026-07-25]

### Fixed

- Credits Edit Pricing: surface API 422 validation messages (e.g. local $0 COGS) instead of a generic axios status toast.

### Added

- Prompts page: Music Moods tab (Camxora + user scope) with CRUD, visibility toggle, and usage analytics — mirrors Structures.
- Software Updates page: upload `.zip` / `.exe` / `.msi` installer packages; auto-fills download URL after upload.

## [2026-07-19]

### Added

- Suno blocklist management (Settings tab) and failure metrics for lyrics sanitization rollout.

### Changed

- AI routing section shows stored real costs per operation; Suno lyrics cost aligned to registry.

## [2026-07-18]

### Added

- Suno lyrics sanitize UX support via backend blocklist APIs (admin term registry).

## [2026-07-17]

### Added

- Streaming catalog metadata UI and genre sync for music portal.
