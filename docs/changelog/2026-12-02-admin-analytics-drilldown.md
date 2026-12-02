# Analytics drill-downs and an honest “No model” bucket

**Date:** 2026-12-02
**Surfaces:** musicapi admin (`musicapi/web-admin`), musicapi API (`musicapi/src/server.ts`)
**Status:** implemented, lint/build/tests green; deploying to production

## Summary

The admin analytics page showed six grouped failure reasons and three breakdown
tables with no way to inspect them. Clicking a row did nothing, so an operator
could see that a reason fired 17 times but not when, for whom, or on which
endpoint. The “By model” table also showed a large `(unset)` bucket that looked
like a missing model; it was actually every endpoint that does not take a model
(lyrics, timestamped lyrics, wav, recovery audio), merged under `model = NULL`.

## Product impact

- **Top failures** rows open a detail dialog with occurrence dates, affected
  users, endpoint/model distribution, a daily failure chart, and the full error
  text per occurrence (paginated). The table also gains **Users** and
  **Last seen** columns.
- **By endpoint / model / user** rows open a detail dialog with the daily
  request/failure trend, credits/revenue, failure reasons (each links to its own
  occurrences), the model/endpoint/user mix, and the latest ten failures.
- The `(unset)` model row is now **“No model”** with the contributing endpoints
  listed underneath, plus a one-line explanation of why those requests are
  grouped there. Clicking it shows the endpoint composition.
- The **Alerts & Incidents** top-failures list uses the same dialog.

## Technical impact

- `GET /admin/analytics` now returns `by_model[].model` as `string | null` plus
  the bucket's `endpoints`, and enriches `by_error[]` with `users`,
  `first_seen` and `last_seen`.
- New admin-only routes:
  - `GET /admin/analytics/failures?days=&reason=&page=&pageSize=`
  - `GET /admin/analytics/detail?days=&dimension=endpoint|model|user&value=`
- Breakdown aggregates still come from `usage_logs`; failure reasons and
  occurrence rows come from `jobs`, which holds the full error text. The failure
  grouping key remains `COALESCE(NULLIF(left(error, 300), ''), 'unknown')`, so a
  click matches exactly the row that was counted.
- All new query values are parameterized; `days` is clamped to 7–90 and
  `dimension` is allowlisted.
- `Modal` accepts an optional width class so the detail dialog can use
  `max-w-4xl` without changing existing dialogs.

## Files touched

- `musicapi/src/server.ts`
- `musicapi/web-admin/app/admin/analytics/page.tsx`
- `musicapi/web-admin/app/admin/incidents/page.tsx`
- `musicapi/web-admin/components/analytics/DetailDialog.tsx` (new)
- `musicapi/web-admin/components/ui/Modal.tsx`

## Migration/deploy

No database migration. Deploy the `musicapi` stack so the API routes and the
rebuilt `web-admin` ship together.

## Tests

- `npm run typecheck` (musicapi) ✅
- `npm run typecheck`, `npm run lint`, `npm run build` (web-admin) ✅
- `npm run test:unit` (musicapi) — 204 passed ✅

## Follow-ups

- If the `jobs` table grows much larger, add `(status, updated_at)` coverage for
  the failure drill-down; the current `(status, created_at)` index only helps
  the first predicate.
