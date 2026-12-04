# Musicapi: widen the use-it-or-lose-it renewal window to 5 days

## Summary

Suno replaces a paid plan's monthly allowance on the renewal date, so credits
left on an account are lost. The renewal-priority window shipped on 2026-11-27
defaulted to **2 days**; in practice an account carries far more than two days
of demand (e.g. ~810 credits at ~340 credits/day), so a balance could still
expire unspent. The default window is now **5 days**, and the admin console
badge moves with it.

## Product impact

- Soon-to-renew paid balances start draining earlier, so less of the allowance
  is wasted. No behaviour change for accounts outside the window.
- Admin console `/admin/accounts` now shows the **Expiring credits** badge on
  accounts renewing within 5 whole days (was 2).
- The setting itself is unchanged: *Suno concurrency → "Spend expiring credits
  first (days before renewal)"*, env `SUNO_RENEWAL_WINDOW_DAYS`, `0` disables.

## Technical impact

- `musicapi/src/config.ts` — the `SUNO_RENEWAL_WINDOW_DAYS` fallback is `5`
  (was `2`), including the NaN-typo fallback. The routing term, the badge, and
  the dispatch order all read `config.suno.renewalWindowDays`, so they stay in
  sync automatically.
- Resolution order is unchanged: **stored admin value → env var → default**. A
  deployment that previously saved an explicit value (e.g. `2`) keeps it; only
  clear the field (or set it to 5) to pick up the new default.
- No schema change, no new API calls; still driven by the 30s `billing/info`
  health cache.

## Files touched

- `musicapi/src/config.ts` — default window `2` → `5`
- `musicapi/.env.example` — documented example value
- `musicapi/REQUIREMENTS.md` — stated default
- `docs/changelog/2026-12-04-musicapi-renewal-window-5-days.md`

## Migration/deploy

- No database migration.
- Takes effect on the next dispatch after the API restarts. Clearing/saving the
  admin field still applies live without a restart.
- Audit any deployment that has a stored `renewalWindowDays` — it overrides the
  new default.

## Tests

- `npx tsx test/run.ts` — existing `resetsSoon` window-boundary and ordering
  tests cover the helper; the default itself is configuration, not logic.

## Follow-ups

- Consider surfacing "credits that will expire" as a running total on the
  accounts page so operators can compare waste against the burn rate.
- Annual plans still expose only the annual charge date, so they never enter the
  window (unchanged from the original implementation).
