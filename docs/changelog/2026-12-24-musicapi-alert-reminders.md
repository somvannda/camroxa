# musicapi: repeat active ops alerts every 3 hours

## Summary

Ops alerts used to push to Telegram only on a state change (new alert, severity
change, or recovery) and then stay silent while the problem persisted. On
2026-12-23 the 2Captcha balance went to $0, the critical alert fired once at
14:49, and the solver stayed drained until a top-up the next morning.

Active alerts now repeat every 3 hours until they resolve, including the
`captcha_balance` alert when the 2Captcha balance stays at or below its
configured threshold.

## Behaviour

- First raise and severity changes notify immediately (unchanged).
- Same-severity active alerts re-notify once `ALERT_REPEAT_INTERVAL_MS`
  elapses (default `10800000` = 3 hours). `0` disables repeats.
- Each successful notification (initial or reminder) resets the 3-hour clock.
- Recovery still sends one `[RESOLVED]` message and clears the alert state.
- Applies to every active ops alert (`low_credits`, `renewal_soon`,
  `subscription_past_due`, `captcha_no_solver`, `captcha_balance`,
  `failure_rate`, `refund_rate`, `queue_backlog`).

## Technical impact

- `musicapi/src/alertRepeat.ts` — new pure `nextAlertAction()` helper
  (`notify` / `repeat` / `none`) with per-alert `{ severity, lastSentAt }`.
- `musicapi/src/server.ts` — `alertState` stores severity + last-sent time;
  `syncAlertState()` repeats due alerts and only records state after a
  successful Telegram send, so transient delivery failures retry next check.
- `musicapi/src/config.ts` — `alerts.repeatIntervalMs` from
  `ALERT_REPEAT_INTERVAL_MS` (default 3h).
- `musicapi/.env.example`, `musicapi/REQUIREMENTS.md` §4.10 updated.
- `musicapi/test/alert-repeat.test.ts` + `test/run.ts` — unit coverage for the
  repeat decision table and default interval.

## Verification

- `npm run typecheck` (musicapi) → clean.
- `npm run test:unit` (musicapi) → 211 passed, 0 failed.
