# Musicapi: spend paid credits in renewal-date order

## Summary

Paid Suno accounts are now drained soonest-renewal-first at any distance, not
only inside the last few days. Before this, dispatch outside
`SUNO_RENEWAL_WINDOW_DAYS` (5) picked the highest balance and ignored the date.
On 2026-12-29 that sent 24 of the last 25 songs to an account renewing in 19
days while 2,290 credits on one renewing in 6 days were barely touched.

## Product impact

- Fewer paid credits lost at renewal. Accounts renewing later are kept for later.
- Past-due accounts are used right after accounts inside the renewal window on a
  job's first attempt, because Suno may drop their balance, and last on retries, so captcha failures on several of
  them cannot use up all three attempts.
- V6 Mini still uses free accounts first until a paid account is inside the
  renewal window. Songs, prices and customer credits do not change.

## Technical impact

- `spendDeadline()` turns account health into a sort key; `orderForDispatch`
  ranks it below `prefer_free` and above the credit balance.
- `depleted`: an account whose balance is already reserved by in-flight jobs
  goes last, since draining accounts to empty would otherwise cause 402 bursts.
  Reservations are only made by the `balanced` strategy.
- `renewalWindowDays` now only decides when paid credits overtake free accounts.
  `0` turns off every renewal rule and restores highest-balance-first, live from
  the admin console.

## Migration/deploy

No migration and no new Suno calls. Deploy `musicapi` as usual.

## Known limits

- Ordering cannot save credits when demand is lower than the paid allowance.
- Annual plans expose only the annual charge date, so they sort last.
