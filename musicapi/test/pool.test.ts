import { test } from "node:test";
import assert from "node:assert/strict";

// `pool.ts` transitively imports `config.ts`, which fails fast without a strong
// JWT secret + cookie key. Set throwaway values before importing it.
process.env.JWT_SECRET ??= "unit-test-jwt-secret-0123456789abcdef0123456789";
process.env.COOKIE_ENCRYPTION_KEY ??=
  "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

const {
  orderByLoad,
  orderForDispatch,
  belowCreditFloor,
  parseRenewsOn,
  daysUntilRenewal,
  resetsSoon,
  spendDeadline,
  AccountPool,
  forecastRenewals,
  monthlyPlanPriceUsd,
} = await import("../src/pool.js");
const { config } = await import("../src/config.js");

type Client = { account: { id: string; type?: string } };

const clients: Client[] = [
  { account: { id: "a", type: "paid" } },
  { account: { id: "b", type: "free" } },
  { account: { id: "c", type: "free" } },
];

test("orderByLoad puts free accounts first when preferFree", () => {
  const ordered = orderByLoad(clients, () => 0, { preferFree: true });
  assert.equal(ordered[0]?.account.id, "b");
  assert.equal(ordered[ordered.length - 1]?.account.id, "a");
});

test("orderByLoad is least-loaded first by default", () => {
  const loads: Record<string, number> = { a: 2, b: 0, c: 1 };
  const ordered = orderByLoad(clients, (id) => loads[id] ?? 0);
  assert.deepEqual(
    ordered.map((c) => c.account.id),
    ["b", "c", "a"],
  );
});

test("orderByLoad sorts accounts already at maxPerAccount last", () => {
  const loads: Record<string, number> = { a: 0, b: 0, c: 4 };
  const ordered = orderByLoad(clients, (id) => loads[id] ?? 0, { maxPerAccount: 4 });
  assert.equal(ordered[ordered.length - 1]?.account.id, "c");
});

test("belowCreditFloor rejects accounts under the floor", () => {
  assert.equal(belowCreditFloor(2, 10), true);
  assert.equal(belowCreditFloor(9, 10), true);
  assert.equal(belowCreditFloor(10, 10), false);
  assert.equal(belowCreditFloor(50, 10), false);
});

test("belowCreditFloor never treats an empty account as usable", () => {
  // A floor of 0 (legacy setting) must still exclude exactly-empty accounts.
  assert.equal(belowCreditFloor(0, 0), true);
  assert.equal(belowCreditFloor(1, 0), false);
});

test("parseRenewsOn prefers renews_on and normalises it to ISO", () => {
  assert.equal(
    parseRenewsOn({ renews_on: "2026-11-07T14:43:06Z", period_end: "2026-12-07T14:43:06Z" }),
    "2026-11-07T14:43:06.000Z",
  );
  // Offsets are normalised, so the admin table never renders two zones.
  assert.equal(
    parseRenewsOn({ renews_on: "2026-11-07T21:43:06+07:00" }),
    "2026-11-07T14:43:06.000Z",
  );
});

test("parseRenewsOn falls back to period_end when renews_on is missing", () => {
  assert.equal(
    parseRenewsOn({ period_end: "2026-11-07T14:43:06Z" }),
    "2026-11-07T14:43:06.000Z",
  );
});

test("parseRenewsOn returns null for free plans and unusable values", () => {
  // Free accounts carry neither field.
  assert.equal(parseRenewsOn({}), null);
  assert.equal(parseRenewsOn({ renews_on: null, period_end: null }), null);
  assert.equal(parseRenewsOn({ renews_on: "not-a-date", period_end: "   " }), null);
  // A bad renews_on must not shadow a usable period_end.
  assert.equal(
    parseRenewsOn({ renews_on: "garbage", period_end: "2026-11-07T14:43:06Z" }),
    "2026-11-07T14:43:06.000Z",
  );
});

test("daysUntilRenewal rounds up and goes negative once passed", () => {
  const now = Date.parse("2026-11-01T00:00:00Z");
  const day = 86_400_000;
  // Renews in 6 hours -> "1 day" so the warning window is not under-counted.
  assert.equal(daysUntilRenewal("2026-11-01T06:00:00Z", now), 1);
  // Exactly 7 days away is inside a 7-day warning window.
  assert.equal(daysUntilRenewal(new Date(now + 7 * day).toISOString(), now), 7);
  // Already billed -> negative, which the alert treats as lapsed.
  assert.equal(daysUntilRenewal(new Date(now - day).toISOString(), now), -1);
  assert.equal(daysUntilRenewal(null, now), null);
  assert.equal(daysUntilRenewal("garbage", now), null);
});

test("resetsSoon flags a balance that is wiped inside the window", () => {
  const now = Date.parse("2026-11-01T00:00:00Z");
  const day = 86_400_000;
  const at = (days: number): string => new Date(now + days * day).toISOString();
  // The window boundary is inclusive, and a renewal in hours counts as today+1.
  assert.equal(resetsSoon(at(1), { withinDays: 2, now }), true);
  assert.equal(resetsSoon(at(2), { withinDays: 2, now }), true);
  assert.equal(resetsSoon("2026-11-01T06:00:00Z", { withinDays: 2, now }), true);
  // Outside the window, no date, or no renewal at all -> nothing to spend down.
  assert.equal(resetsSoon(at(3), { withinDays: 2, now }), false);
  assert.equal(resetsSoon(null, { withinDays: 2, now }), false);
  assert.equal(resetsSoon("garbage", { withinDays: 2, now }), false);
});

test("resetsSoon ignores a date that already billed and a disabled window", () => {
  const now = Date.parse("2026-11-01T00:00:00Z");
  const day = 86_400_000;
  // The renewal instant itself has billed: the new allowance is not expiring.
  assert.equal(resetsSoon(new Date(now).toISOString(), { withinDays: 2, now }), false);
  // A passed date means the allowance already reset; the balance is fresh.
  assert.equal(resetsSoon(new Date(now - day).toISOString(), { withinDays: 2, now }), false);
  // 0 disables the preference entirely.
  assert.equal(resetsSoon(new Date(now + day).toISOString(), { withinDays: 0, now }), false);
});

test("forecastRenewals totals only live subscriptions inside the window", () => {
  const now = Date.parse("2026-10-25T00:00:00Z");
  const at = (days: number): string => new Date(now + days * 86_400_000).toISOString();
  const base = { pastDue: false, paused: false, pauseScheduled: false };
  const forecast = forecastRenewals(
    [
      { ...base, renewsOn: at(3), monthlyPriceUsd: 30 },
      // The window boundary is inclusive.
      { ...base, renewsOn: at(30), monthlyPriceUsd: 10 },
      { ...base, renewsOn: at(31), monthlyPriceUsd: 30 },
      // Already billed.
      { ...base, renewsOn: at(-1), monthlyPriceUsd: 30 },
      { ...base, renewsOn: at(5), monthlyPriceUsd: 30, paused: true },
      { ...base, renewsOn: at(5), monthlyPriceUsd: 30, pauseScheduled: true },
      { ...base, renewsOn: at(5), monthlyPriceUsd: 30, pastDue: true },
      // Counted, but flagged so the total is known to be partial.
      { ...base, renewsOn: at(5), monthlyPriceUsd: null },
      // Free account: no renewal at all.
      { ...base, renewsOn: null, monthlyPriceUsd: 30 },
    ],
    { withinDays: 30, now },
  );
  assert.deepEqual(forecast, { count: 3, monthlyUsd: 40, unpriced: 1 });
});

test("forecastRenewals is empty when the window is disabled", () => {
  assert.deepEqual(forecastRenewals([], { withinDays: 0 }), {
    count: 0,
    monthlyUsd: 0,
    unpriced: 0,
  });
});

test("monthlyPlanPriceUsd prefers the monthly price", () => {
  // Premier lists $30/mo and $288/yr; a monthly subscriber is charged $30.
  assert.equal(
    monthlyPlanPriceUsd({
      period: "month",
      plan: { name: "Premier Plan", monthly_price_usd: 30, annual_price_usd: 288 },
    }),
    30,
  );
});

test("monthlyPlanPriceUsd normalises an annual plan to its monthly equivalent", () => {
  assert.equal(
    monthlyPlanPriceUsd({
      period: "year",
      plan: { name: "Premier Plan", annual_price_usd: 288 },
    }),
    24,
  );
  // Three decimal places are rounded, so the forecast never shows sub-cent noise.
  assert.equal(
    monthlyPlanPriceUsd({ period: "year", plan: { annual_price_usd: 100 } }),
    8.33,
  );
});

test("monthlyPlanPriceUsd returns null for free plans and unusable prices", () => {
  assert.equal(monthlyPlanPriceUsd({}), null);
  assert.equal(monthlyPlanPriceUsd({ period: "month", plan: null }), null);
  // A 0 price is a free plan, not a paid one.
  assert.equal(monthlyPlanPriceUsd({ plan: { monthly_price_usd: 0 } }), null);
  // An annual price without annual cadence is not a monthly cost.
  assert.equal(monthlyPlanPriceUsd({ period: "month", plan: { annual_price_usd: 288 } }), null);
});

const ids = (ordered: Client[]): string[] => ordered.map((c) => c.account.id);

test("orderForDispatch with strategy off matches the legacy load ordering", () => {
  const loads: Record<string, number> = { a: 2, b: 0, c: 1 };
  const load = (id: string): number => loads[id] ?? 0;
  const credits: Record<string, number> = { a: 10, b: 500, c: 100 };
  assert.deepEqual(
    ids(orderForDispatch(clients, { load, credits: (id) => credits[id] ?? 0, strategy: "off" })),
    ids(orderByLoad(clients, load)),
  );
});

test("orderForDispatch ignores credits when strategy is off", () => {
  // b has the most credits but the highest load; off must not reorder on credits.
  const loads: Record<string, number> = { a: 0, b: 3, c: 1 };
  const credits: Record<string, number> = { a: 10, b: 500, c: 100 };
  const ordered = orderForDispatch(clients, {
    load: (id) => loads[id] ?? 0,
    credits: (id) => credits[id] ?? 0,
    strategy: "off",
  });
  assert.deepEqual(ids(ordered), ["a", "c", "b"]);
});

test("credit-aware ordering puts the highest balance first", () => {
  const credits: Record<string, number> = { a: 10, b: 500, c: 100 };
  const ordered = orderForDispatch(clients, {
    credits: (id) => credits[id] ?? 0,
    strategy: "balanced",
  });
  assert.deepEqual(ids(ordered), ["b", "c", "a"]);
});

test("credit-aware ordering still prefers free accounts when preferFree", () => {
  // a is paid with the most credits; prefer_free must keep free accounts ahead.
  const credits: Record<string, number> = { a: 1000, b: 10, c: 10 };
  const ordered = orderForDispatch(clients, {
    credits: (id) => credits[id] ?? 0,
    preferFree: true,
    strategy: "balanced",
  });
  assert.equal(ordered[0]?.account.id, "b");
  assert.equal(ordered[ordered.length - 1]?.account.id, "a");
});

test("credit-aware ordering keeps an over-cap account last despite credits", () => {
  const loads: Record<string, number> = { a: 0, b: 4, c: 0 };
  const credits: Record<string, number> = { a: 10, b: 100_000, c: 10 };
  const ordered = orderForDispatch(clients, {
    load: (id) => loads[id] ?? 0,
    credits: (id) => credits[id] ?? 0,
    maxPerAccount: 4,
    strategy: "balanced",
  });
  assert.equal(ordered[ordered.length - 1]?.account.id, "b");
});

test("credit-aware ordering falls back to least-loaded on equal balances", () => {
  const loads: Record<string, number> = { a: 3, b: 0, c: 1 };
  const credits: Record<string, number> = { a: 100, b: 100, c: 100 };
  const ordered = orderForDispatch(clients, {
    load: (id) => loads[id] ?? 0,
    credits: (id) => credits[id] ?? 0,
    strategy: "balanced",
  });
  assert.deepEqual(ids(ordered), ["b", "c", "a"]);
});

test("an account resetting inside the window is picked before a richer one", () => {
  // a has the smaller balance but its allowance resets in two days, so those
  // credits are lost unless they are spent now; b keeps its balance for later.
  const credits: Record<string, number> = { a: 800, b: 2_250, c: 100 };
  const ordered = orderForDispatch(clients, {
    credits: (id) => credits[id] ?? 0,
    expiringSoon: (id) => id === "a",
    strategy: "balanced",
  });
  assert.deepEqual(ids(ordered), ["a", "b", "c"]);
});

test("inside the renewal window equal deadlines fall back to the highest balance", () => {
  // Both a and b expire; higher-credit-first still decides between them.
  const credits: Record<string, number> = { a: 300, b: 900, c: 10 };
  const ordered = orderForDispatch(clients, {
    credits: (id) => credits[id] ?? 0,
    expiringSoon: (id) => id !== "c",
    strategy: "balanced",
  });
  assert.deepEqual(ids(ordered), ["b", "a", "c"]);
});

test("expiring paid credits outrank preferFree", () => {
  // b and c are free and would normally win; a's balance cannot be saved.
  const credits: Record<string, number> = { a: 800, b: 100, c: 100 };
  const ordered = orderForDispatch(clients, {
    credits: (id) => credits[id] ?? 0,
    preferFree: true,
    expiringSoon: (id) => id === "a",
    strategy: "balanced",
  });
  assert.equal(ordered[0]?.account.id, "a");
});

test("an over-cap account stays last even when its credits expire soon", () => {
  const loads: Record<string, number> = { a: 0, b: 4, c: 0 };
  const credits: Record<string, number> = { a: 10, b: 1_000, c: 10 };
  const ordered = orderForDispatch(clients, {
    load: (id) => loads[id] ?? 0,
    credits: (id) => credits[id] ?? 0,
    maxPerAccount: 4,
    expiringSoon: (id) => id === "b",
    strategy: "balanced",
  });
  assert.equal(ordered[ordered.length - 1]?.account.id, "b");
});

const DAY = 86_400_000;
const inDays = (days: number): string => new Date(Date.now() + days * DAY).toISOString();

test("spendDeadline orders by renewal date and handles plans that will not renew", () => {
  const now = Date.parse("2026-12-29T00:00:00Z");
  const live = { renewsOn: "2027-01-04T00:00:00Z", pastDue: false, paused: false, pauseScheduled: false };
  assert.equal(spendDeadline(live, { now }), Date.parse("2027-01-04T00:00:00Z"));
  assert.equal(spendDeadline({ ...live, pastDue: true }, { now }), 0);
  assert.equal(spendDeadline({ ...live, pastDue: true }, { now, isRetry: true }), Infinity);
  assert.equal(spendDeadline({ ...live, paused: true }, { now }), Infinity);
  assert.equal(spendDeadline({ ...live, pauseScheduled: true }, { now }), Infinity);
  assert.equal(spendDeadline({ ...live, renewsOn: null }, { now }), Infinity);
  assert.equal(spendDeadline({ ...live, renewsOn: "garbage" }, { now }), Infinity);
  // Already billed: the balance is a fresh allowance, not an expiring one.
  assert.equal(spendDeadline({ ...live, renewsOn: "2026-12-28T00:00:00Z" }, { now }), Infinity);
});

type Acct = {
  id: string;
  credits: number;
  days?: number;
  type?: "paid" | "free";
  pastDue?: boolean;
  features?: string[];
};

/** Real AccountPool over fake clients, so the pick paths themselves are tested. */
function fakePool(accounts: Acct[]): InstanceType<typeof AccountPool> {
  const pool = new AccountPool();
  const internals = pool as unknown as {
    clients: unknown[];
    health: Map<string, { info: unknown; updatedAt: number }>;
  };
  internals.clients = accounts.map((a) => ({ account: { id: a.id, type: a.type ?? "paid" } }));
  for (const a of accounts) {
    internals.health.set(a.id, {
      updatedAt: Date.now(),
      info: {
        credits: a.credits,
        renewsOn: a.days === undefined ? null : inDays(a.days),
        pastDue: a.pastDue ?? false,
        paused: false,
        pauseScheduled: false,
        models: [],
        features: a.features ?? [],
      },
    });
  }
  return pool;
}

const pickId = async (p: Promise<{ account: { id: string } }>): Promise<string> =>
  (await p).account.id;

test("the earliest renewal is picked outside the window, despite a richer account", async () => {
  // The live pool on 2026-12-29: the 19-day account was drained first.
  const pool = fakePool([
    { id: "later", credits: 4490, days: 19 },
    { id: "sooner", credits: 2290, days: 6 },
  ]);
  assert.equal(await pickId(pool.pick("m", "paid_only")), "sooner");
  assert.equal(await pickId(pool.pickExcept(["sooner"], "m", "paid_only")), "later");
});

test("inside the window the earliest renewal beats the higher balance", async () => {
  const pool = fakePool([
    { id: "in4", credits: 9000, days: 4 },
    { id: "in1", credits: 300, days: 1 },
  ]);
  assert.equal(await pickId(pool.pick("m", "paid_only")), "in1");
});

test("past-due credits go first, but a retry goes to a healthy account", async () => {
  const pool = fakePool([
    { id: "due1", credits: 1000, days: 30, pastDue: true, features: ["studio"] },
    { id: "due2", credits: 900, days: 9, pastDue: true, features: ["studio"] },
    { id: "ok", credits: 2000, days: 6, features: ["studio"] },
  ]);
  assert.equal(await pickId(pool.pickExcept([], "m", "paid_only")), "due1");
  assert.equal(await pickId(pool.pickExcept(["due1"], "m", "paid_only")), "ok");
  assert.equal(await pickId(pool.pickFeatureExcept("studio", ["due1"], "m", "paid_only")), "ok");
  // A certain loss inside the window still outranks a possible one.
  const closing = fakePool([
    { id: "due", credits: 1000, days: 30, pastDue: true },
    { id: "in3", credits: 500, days: 3 },
  ]);
  assert.equal(await pickId(closing.pickExcept([], "m", "paid_only")), "in3");
  // Still usable when nothing healthy is left.
  assert.equal(await pickId(pool.pickExcept(["due1", "ok"], "m", "paid_only")), "due2");
});

test("prefer_free keeps free accounts first until a paid one is inside the window", async () => {
  const free: Acct = { id: "free", credits: 50, type: "free" };
  const outside = fakePool([{ id: "paid", credits: 2000, days: 19 }, free]);
  assert.equal(await pickId(outside.pick("m", "prefer_free")), "free");
  const inside = fakePool([{ id: "paid", credits: 2000, days: 2 }, free]);
  assert.equal(await pickId(inside.pick("m", "prefer_free")), "paid");
});

test("a burst moves on once in-flight jobs have committed the last credits", async () => {
  const pool = fakePool([
    { id: "sooner", credits: 25, days: 6 },
    { id: "later", credits: 4000, days: 19 },
  ]);
  const picks: string[] = [];
  for (let i = 0; i < 4; i += 1) {
    const id = await pickId(pool.pick("m", "paid_only"));
    picks.push(id);
    pool.reserveCredits(id, 10);
  }
  assert.deepEqual(picks, ["sooner", "sooner", "later", "later"]);
});

test("an over-cap account yields to the next renewal date", async () => {
  const pool = fakePool([
    { id: "sooner", credits: 2000, days: 6 },
    { id: "later", credits: 100, days: 19 },
  ]);
  const load = (id: string): number => (id === "sooner" ? 8 : 0);
  assert.equal(await pickId(pool.pick("m", "paid_only", { load, maxPerAccount: 8 })), "later");
});

test("a renewal window of 0 restores highest-balance-first", async () => {
  const saved = config.suno.renewalWindowDays;
  config.suno.renewalWindowDays = 0;
  try {
    const pool = fakePool([
      { id: "later", credits: 4490, days: 19 },
      { id: "sooner", credits: 2290, days: 6 },
    ]);
    assert.equal(await pickId(pool.pick("m", "paid_only")), "later");
  } finally {
    config.suno.renewalWindowDays = saved;
  }
});
