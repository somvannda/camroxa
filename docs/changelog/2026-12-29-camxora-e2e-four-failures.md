# camxora.com: fix the four failing browser tests

## Summary

Four Playwright tests had failed on every pull request that ran the camxora.com
e2e job (#500, #501, #505). Two exposed real bugs on the site; two were
test-only problems.

## Product impact

- **Create with no credits:** the Create button was disabled whenever the server
  reported `requires_upgrade`, so the out-of-credits window (S61) could not open
  from it. The button now stays live and opens that window. Batch sizes the
  balance cannot cover are still blocked.
- **Studio effect windows:** popped-out effects all opened in one spot, so the
  last one covered the rest. They now sit side by side from the right edge, close
  up when space runs out, and the one you click comes to the front.

## Tests

- `create-refusal-toast`, `create-sample`: serve a funded balance, because the
  seeded account has no credits. Added a test for Create with no credits.
- `w5-b1` B-22: counts effect cards without their rail placeholders, checks that
  every floating card can be removed, and always restores the window mode. Its
  leftover "windows" mode was what broke B2.
- `studio-pixel` clip menu: allows 161-165 px, since the longest label sets the
  width and font rendering differs between machines.

## Migration/deploy

No migration. `camxora.com` stays under the production hold.
