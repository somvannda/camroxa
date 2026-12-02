# Analytics follow-ups: 422 retry, precise rates, account context, lyrics negative cache

**Date:** 2026-12-02
**Surfaces:** musicapi API, musicapi admin (`musicapi/web-admin`)
**Status:** implemented, tests/build green; deploying to production

## Summary

Follow-up to the analytics failure audit.

1. **Suno 422 `token_validation_failed` is now retryable.** Suno rejects a stale
   or invalid Cloudflare Turnstile token with a 422 whose body says
   “We couldn't verify your request … Token validation failed.” and marks it
   `retryable: false`. The request is valid and each retry solves a fresh token,
   so the job now retries on another account instead of failing on the first
   attempt. Other 400/422 content errors remain terminal.
2. **Success rates no longer hide failures behind rounding.** Breakdown tables
   used `toFixed(0)`, so 59,701 / 59,715 rendered as `100%` despite 14 failures.
   Rates just below 100 now show two decimals (e.g. `99.98%`); the overall card
   and detail dialog use the same formatter.
3. **Failure occurrences show the pooled Suno account.** The failure dialog and
   the “recent failures” table now include `jobs.account_id`, so a provider-side
   failure can be tied to the account that ran it.
4. **Timestamped-lyrics negative cache.** Production data showed one desktop-app
   API key calling `timestamped_lyrics_detail` every ~44 seconds. 46,549 of
   58,772 jobs in 30 days were `aligned:false` / empty LRC, concentrated on six
   clips with no lyric words (`[Instrumental]` / empty prompt). Those are
   permanently unalignable, but the 2-minute reuse window let the client mint a
   fresh job every ~4 minutes forever.
   - `runTimestampedLyricsJob` now records `lyrics_available`.
   - A completed result with `lyrics_available:false` is reused for 24 hours
     (`LYRICS_NO_ALIGN_TTL_MS`), so the polling client is served the cached
     empty answer without a new job or usage row.
   - The general empty/failed retry window now defaults to 15 minutes
     (`LYRICS_REUSE_TTL_MS`), matching the original design note; it can still
     recover from a transient aligner failure.

## Product impact

- Fewer failed songs: captcha-token rejects retry instead of refunding.
- Analytics success rates are truthful at a glance.
- Failure triage can identify the Suno account involved.
- The `No model` bucket stops being inflated by a client retry loop; only real
  user/API requests remain in the ledger.

## Technical impact

- `musicapi/src/sunoError.ts` — `token_validation_failed` and the “couldn't
  verify your request” fallback are retryable.
- `musicapi/src/lrc.ts` — shared `hasLyricWords()` helper.
- `musicapi/src/server.ts` — `lyrics_available` on timestamped results,
  `LYRICS_NO_ALIGN_TTL_MS` negative cache (memory + durable query), 15-minute
  default reuse window, `account_id` on failure detail rows.
- `musicapi/web-admin/lib/format.ts` — `percentPrecise()`.
- `musicapi/web-admin/app/admin/analytics/page.tsx` — precise rates.
- `musicapi/web-admin/components/analytics/DetailDialog.tsx` — precise rates
  and Suno account columns.

## Migration/deploy

No schema migration. Deploy the `musicapi` stack so the API and rebuilt admin
ship together. Existing timestamped-lyrics rows lack `lyrics_available`; the
first post-deploy poll for an unalignable clip creates one flagged row, which is
then reused for 24 hours.

## Tests

- musicapi: `npm run typecheck`, `npm run test:unit` — 206 passed
- web-admin: `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`
- Production read-only check: the negative-cache query is valid against the live
  `jobs` table.
