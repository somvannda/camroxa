import { readFileSync } from "node:fs";
import { SunoClient, AccountCreds, BillingInfo } from "./client.js";
import { config, CreditStrategy } from "./config.js";
import { decryptCookie, encryptCookie } from "./cookieCrypto.js";
import { query } from "./db.js";
import { normalizeModel } from "./models.js";

export type RoutingPolicy = "prefer_free" | "paid_only" | "any";

export interface AccountHealth {
  credits: number;
  models: string[];
  plan: string;
  /** ISO timestamp of the next subscription charge, or null for free plans. */
  renewsOn: string | null;
  /** Suno reports the paid subscription's payment as past due. */
  pastDue: boolean;
  /** The paid subscription is paused, so it will not renew or refresh credits. */
  paused: boolean;
  /** The subscription is scheduled to pause at the end of the current period. */
  pauseScheduled: boolean;
  /** Display name of the paid plan, e.g. "Premier Plan"; null for free plans. */
  planName: string | null;
  /** Monthly list price of the plan in USD; null for free/unknown plans. */
  monthlyPriceUsd: number | null;
  /** Credits included in one billing period, null on free plans. */
  monthlyLimit: number | null;
  /** Credits consumed in the current billing period, null when unknown. */
  monthlyUsage: number | null;
  /** `billing/info.accessible_features` names (e.g. "studio", "persona"). */
  features: string[];
  /**
   * The raw Suno model entries (usable ones only) that `models` was derived
   * from. Kept so the catalog endpoint can report names/versions without a
   * second `billing/info` round-trip.
   */
  catalog: BillingModel[];
}

type BillingModel = NonNullable<BillingInfo["models"]>[number];

/**
 * Next subscription charge from a `billing/info` payload, normalised to ISO, or
 * null when the account is on a free plan / the payload has no usable date.
 *
 * `renews_on` is the documented-for-us field; `period_end` carries the same
 * instant on current plans and is kept as the fallback, so a rename on Suno's
 * side degrades to the other field instead of silently blanking the admin
 * console. Pure and exported so the parsing can be unit-tested without a pool.
 */
export function parseRenewsOn(
  info: Pick<BillingInfo, "renews_on" | "period_end">,
): string | null {
  for (const value of [info.renews_on, info.period_end]) {
    if (typeof value !== "string") continue;
    const trimmed = value.trim();
    if (!trimmed) continue;
    const ms = Date.parse(trimmed);
    if (Number.isFinite(ms)) return new Date(ms).toISOString();
  }
  return null;
}

/**
 * Whole days from `now` until an ISO timestamp, rounded up so "renews in six
 * hours" reads as 1 day instead of 0. Negative once the date has passed. Null
 * for a missing/unparseable timestamp. Pure and exported so the renewal-alert
 * window can be unit-tested without a live pool.
 */
export function daysUntilRenewal(
  renewsOn: string | null,
  now: number = Date.now(),
): number | null {
  if (!renewsOn) return null;
  const ms = Date.parse(renewsOn);
  return Number.isFinite(ms) ? Math.ceil((ms - now) / 86_400_000) : null;
}

/**
 * Whether an account's monthly allowance is about to reset, making the credits
 * still on it use-it-or-lose-it: Suno replaces the period's allowance on the
 * renewal date instead of carrying the leftover forward. Accounts in this window
 * are dispatched ahead of everything else, including free accounts under
 * `prefer_free`. Outside it, `spendDeadline` still orders by renewal date.
 *
 * Only whole days ahead count (`1..withinDays`). A date at or past `now` has
 * already billed, so the balance is fresh for the new period and must not keep
 * jumping the queue. `withinDays <= 0` disables the preference. Pure and
 * exported so the boundary can be unit-tested without a live pool.
 */
export function resetsSoon(
  renewsOn: string | null,
  opts: { withinDays: number; now?: number },
): boolean {
  if (!(opts.withinDays > 0)) return false;
  const days = daysUntilRenewal(renewsOn, opts.now);
  return days !== null && days > 0 && days <= opts.withinDays;
}

/**
 * Monthly cost of the account's paid plan in USD, or null for a free/unknown
 * plan.
 *
 * Suno lists both a monthly and an annual price for every plan, so the
 * subscription cadence decides which applies: an annual plan is normalised to
 * its monthly equivalent (annual / 12) so the renewal forecast stays comparable
 * month to month. A price of 0 means a free plan, not a paid one. Pure and
 * exported so the pricing rules can be unit-tested.
 */
export function monthlyPlanPriceUsd(
  info: Pick<BillingInfo, "plan" | "period">,
): number | null {
  const monthly = info.plan?.monthly_price_usd;
  if (typeof monthly === "number" && monthly > 0) return monthly;
  const annual = info.plan?.annual_price_usd;
  if (info.period === "year" && typeof annual === "number" && annual > 0) {
    return Math.round((annual / 12) * 100) / 100;
  }
  return null;
}

/** Upcoming-subscription spend across the pool, for the admin dashboard. */export interface RenewalForecast {
  /** Accounts charging inside the window. */
  count: number;
  /** Their combined monthly list price, in USD. */
  monthlyUsd: number;
  /** Accounts charging inside the window whose plan price Suno did not report. */
  unpriced: number;
}

/**
 * Total upcoming renewal spend for accounts charging within `withinDays`.
 *
 * Only live, active subscriptions count: a paused, pause-scheduled, or past-due
 * plan will not charge, and a date in the past has already billed. Accounts
 * with no price are still counted so the operator sees that the total is partial
 * (`unpriced`). Pure and exported so the forecast can be unit-tested.
 */
export function forecastRenewals(
  statuses: Array<
    Pick<
      AccountStatus,
      "renewsOn" | "pastDue" | "paused" | "pauseScheduled" | "monthlyPriceUsd"
    >
  >,
  opts: { withinDays: number; now?: number },
): RenewalForecast {
  const forecast: RenewalForecast = { count: 0, monthlyUsd: 0, unpriced: 0 };
  if (!(opts.withinDays > 0)) return forecast;
  const now = opts.now ?? Date.now();
  for (const status of statuses) {
    if (!status.renewsOn || status.pastDue || status.paused || status.pauseScheduled) continue;
    const days = daysUntilRenewal(status.renewsOn, now);
    if (days === null || days < 0 || days > opts.withinDays) continue;
    forecast.count += 1;
    if (status.monthlyPriceUsd === null) forecast.unpriced += 1;
    else forecast.monthlyUsd += status.monthlyPriceUsd;
  }
  return forecast;
}

/** One selectable model version, aggregated across healthy accounts. */
export interface ModelInfo {
  key: string;
  name: string;
  major_version: number | null;
  description: string | null;
  is_default: boolean;
}

export interface AccountStatus {
  id: string;
  plan: string;
  credits: number;
  models: string[];
  captchaRequired: boolean;
  /** False when the account could not be reached or authenticated. */
  reachable: boolean;
  /** Next subscription charge from `billing/info`, null when free/unknown. */
  renewsOn: string | null;
  /** Suno reports the paid subscription's payment as past due. */
  pastDue: boolean;
  /** The paid subscription is paused (no renewal, no monthly refresh). */
  paused: boolean;
  /** The subscription is scheduled to pause at the end of the period. */
  pauseScheduled: boolean;
  /** Display name of the paid plan, e.g. "Premier Plan"; null for free plans. */
  planName: string | null;
  /** Monthly list price of the plan in USD; null for free/unknown plans. */
  monthlyPriceUsd: number | null;
  /** Credits included in one billing period, null on free plans. */
  monthlyLimit: number | null;
  /** Credits consumed in the current billing period, null when unknown. */
  monthlyUsage: number | null;
}

/** Spend-order key for accounts with no known upcoming renewal: always last. */
const NO_SPEND_DEADLINE = Number.POSITIVE_INFINITY;

/**
 * When an account's credits must be spent by, as a sort key (lower = sooner).
 *
 * - Live plan: the renewal instant, when Suno replaces the leftover allowance.
 * - Past due: 0, i.e. before every dated account outside the renewal window
 *   (`expiringSoon` ranks higher in dispatch). Suno may drop the balance at any time while the payment is failing. On a retry (`isRetry`) it goes last
 *   instead: these accounts tend to be captcha-gated, and three of them in a row
 *   would use up a job's three attempts while a healthy account sat idle.
 * - Free, paused, pause-scheduled, unknown, or already-billed date: no deadline.
 *
 * Pure and exported so it can be unit-tested without a live pool.
 */
export function spendDeadline(
  health: Pick<AccountHealth, "renewsOn" | "pastDue" | "paused" | "pauseScheduled">,
  opts: { now?: number; isRetry?: boolean } = {},
): number {
  if (health.pastDue) return opts.isRetry ? NO_SPEND_DEADLINE : 0;
  if (health.paused || health.pauseScheduled || !health.renewsOn) return NO_SPEND_DEADLINE;
  const at = Date.parse(health.renewsOn);
  return Number.isFinite(at) && at > (opts.now ?? Date.now()) ? at : NO_SPEND_DEADLINE;
}

/**
 * Order eligible clients for dispatch. The ranking is, in order:
 *   1. accounts whose balance is not already committed to in-flight jobs
 *      (`depleted`), so a burst moves on instead of overdrawing a nearly-empty
 *      account and failing with 402s;
 *   2. accounts still below `maxPerAccount` (an over-cap account is a last
 *      resort, so a burst can never pile onto one account);
 *   3. accounts whose monthly allowance resets inside `renewalWindowDays`
 *      (`resetsSoon`) — this is the only term that lets a paid account overtake
 *      a free one under `prefer_free`;
 *   4. `prefer_free` routing preference (free before paid when set);
 *   5. earliest spend deadline (`spendDeadline`), at any distance: the account
 *      renewing soonest is drained first and later renewals are kept for later;
 *   6. credit balance, highest first — skipped entirely for `off`;
 *   7. least in-flight.
 *
 * The deadline ranks above the balance on purpose: Suno replaces the allowance
 * on the renewal date instead of carrying the remainder forward, so preferring
 * the richest account spends credits that would have survived while the
 * soonest-expiring ones are lost. Concurrency still spreads through the
 * per-account cap. Both renewal terms are independent of the credit strategy.
 *
 * `credits` must already be the *effective* balance (live credits minus the
 * credits reserved by in-flight jobs). The strategy does not change this sort —
 * `balanced` and `max_first` order identically here; what separates them is
 * `AccountPool.reserveCredits`, which only `balanced` applies.
 *
 * Pure and exported so it can be unit-tested without a live pool.
 */
export function orderForDispatch<T extends { account: { id: string; type?: string } }>(
  clients: T[],
  opts: {
    load?: (id: string) => number;
    credits?: (id: string) => number;
    maxPerAccount?: number;
    preferFree?: boolean;
    strategy?: CreditStrategy;
    /** True when the account's leftover credits expire at its next renewal. */
    expiringSoon?: (id: string) => boolean;
    /** Sort key for when the balance must be spent by (see `spendDeadline`). */
    deadline?: (id: string) => number;
    /** True when in-flight jobs already account for the remaining balance. */
    depleted?: (id: string) => boolean;
  } = {},
): T[] {
  const load = opts.load ?? (() => 0);
  const credits = opts.credits ?? (() => 0);
  const expiringSoon = opts.expiringSoon ?? (() => false);
  const deadline = opts.deadline ?? (() => NO_SPEND_DEADLINE);
  const depleted = opts.depleted ?? (() => false);
  const creditAware = (opts.strategy ?? "off") !== "off";
  const rank = (c: T): number[] => [
    depleted(c.account.id) ? 1 : 0,
    opts.maxPerAccount != null && load(c.account.id) >= opts.maxPerAccount ? 1 : 0,
    expiringSoon(c.account.id) ? 0 : 1,
    opts.preferFree && c.account.type === "paid" ? 1 : 0,
    deadline(c.account.id),
    creditAware ? -credits(c.account.id) : 0,
    load(c.account.id),
  ];
  return [...clients].sort((a, b) => {
    const ra = rank(a);
    const rb = rank(b);
    for (let i = 0; i < ra.length; i += 1) {
      // Compared, not subtracted: two missing deadlines are both Infinity.
      if (ra[i] !== rb[i]) return ra[i] < rb[i] ? -1 : 1;
    }
    return 0;
  });
}

/**
 * Legacy least-loaded-only ordering, kept as the `creditStrategy: "off"` case
 * and for callers that don't want credit awareness. Pure and exported for tests.
 */
export function orderByLoad<T extends { account: { id: string; type?: string } }>(
  clients: T[],
  load: (id: string) => number,
  opts: { preferFree?: boolean; maxPerAccount?: number } = {},
): T[] {
  return orderForDispatch(clients, { ...opts, load, strategy: "off" });
}

/**
 * Whether an account's credit balance is too low to accept new work. Suno
 * reports a positive balance right up until zero, so an account with a couple of
 * credits looks "healthy" and gets picked — then the submission is rejected with
 * 402 "not enough credits". `floor` defaults to `config.suno.minCredits`
 * (`SUNO_MIN_CREDITS`, default 10); clamping it to at least 1 keeps the historic
 * rule that an exactly-empty account is never selected. Pure and exported so it
 * can be unit-tested without a live pool.
 */
export function belowCreditFloor(
  credits: number,
  floor: number = config.suno.minCredits,
): boolean {
  return credits < Math.max(1, floor);
}

export class AccountPool {
  private clients: SunoClient[] = [];
  private health: Map<string, { info: AccountHealth; updatedAt: number }> = new Map();
  private captcha: Map<string, { required: boolean; updatedAt: number }> = new Map();
  /**
   * Effective live credits an in-flight job has consumed but the last
   * `billing/info` read has not yet reflected (the health cache lives 30s).
   * Subtracting this from a cached balance keeps concurrent picks from all
   * reading one snapshot and dogpiling the same account. Cleared whenever a
   * fresh `billing/info` arrives, because that value already includes the spend.
   */
  private readonly reservedCredits: Map<string, number> = new Map();
  /**
   * Renewal date last written to `suno_accounts.renews_on`, keyed by account
   * label. The health cache refreshes every 30 s; remembering what we already
   * stored keeps that from turning into a write per account per tick.
   */
  private readonly persistedRenewsOn: Map<string, string> = new Map();

  constructor(accounts: AccountCreds[] = []) {
    this.clients = accounts.map((a) => this.makeClient(a));
  }

  /** Build a client and attach cookie-rotation persistence for this account. */
  private makeClient(a: AccountCreds): SunoClient {
    a.persistCookie = (cookie: string) => {
      void query("UPDATE suno_accounts SET client_cookie = $1 WHERE label = $2", [
        encryptCookie(cookie),
        a.id,
      ]).catch(() => {
        /* best-effort: a failed write just loses one rotation */
      });
    };
    return new SunoClient(a);
  }

  get size(): number {
    return this.clients.length;
  }

  list(): string[] {
    return this.clients.map((c) => c.account.id);
  }

  /** Best-effort live health for every account (cached per account). */
  async listHealth(): Promise<AccountStatus[]> {
    return Promise.all(
      this.clients.map(async (c) => {
        try {
          const h = await this.healthFor(c);
          const captchaRequired = await this.captchaFor(c);
          return {
            id: c.account.id,
            plan: h.plan,
            credits: h.credits,
            models: h.models,
            captchaRequired,
            reachable: true,
            renewsOn: h.renewsOn,
            pastDue: h.pastDue,
            paused: h.paused,
            pauseScheduled: h.pauseScheduled,
            planName: h.planName,
            monthlyPriceUsd: h.monthlyPriceUsd,
            monthlyLimit: h.monthlyLimit,
            monthlyUsage: h.monthlyUsage,
          };
        } catch {
          return {
            id: c.account.id,
            plan: "unknown",
            credits: 0,
            models: [],
            captchaRequired: false,
            reachable: false,
            renewsOn: null,
            pastDue: false,
            paused: false,
            pauseScheduled: false,
            planName: null,
            monthlyPriceUsd: null,
            monthlyLimit: null,
            monthlyUsage: null,
          };
        }
      }),
    );
  }

  /**
   * The model versions this pool can actually generate with right now: the
   * union of every reachable, funded account's usable Suno models, default
   * first, then newest major version. Unreachable accounts contribute nothing
   * (so an expired cookie cannot blank out the catalog).
   */
  async listModels(): Promise<ModelInfo[]> {
    const byKey = new Map<string, ModelInfo>();
    for (const client of this.clients) {
      let health: AccountHealth;
      try {
        health = await this.healthFor(client);
      } catch {
        continue;
      }
      if (health.credits <= 0) continue;
      for (const m of health.catalog) {
        const key = m.external_key;
        if (!key) continue;
        const isDefault = Boolean(m.is_default_model || m.is_default_free_model);
        const existing = byKey.get(key);
        if (existing) {
          if (isDefault) existing.is_default = true;
          continue;
        }
        byKey.set(key, {
          key,
          name: m.name ?? key,
          major_version: m.major_version ?? null,
          description: m.description ?? null,
          is_default: isDefault,
        });
      }
    }
    return [...byKey.values()].sort((a, b) => {
      if (a.is_default !== b.is_default) return a.is_default ? -1 : 1;
      if ((b.major_version ?? 0) !== (a.major_version ?? 0)) {
        return (b.major_version ?? 0) - (a.major_version ?? 0);
      }
      return a.name.localeCompare(b.name);
    });
  }

  /** Load accounts from a JSON file (array of {id, clientCookie, deviceId}). */
  static fromJsonFile(path: string): AccountPool {
    const raw = readFileSync(path, "utf8");
    const accounts = JSON.parse(raw) as AccountCreds[];
    return new AccountPool(accounts);
  }

  /** Read the active account credentials from the `suno_accounts` table. */
  private static async loadCreds(): Promise<AccountCreds[]> {
    const rows = await query<{
      label: string;
      type: string;
      client_cookie: string;
      device_id: string;
    }>(
      "SELECT label, type, client_cookie, device_id FROM suno_accounts WHERE is_active = true ORDER BY created_at",
    );
    return rows.map((r) => ({
      id: r.label,
      clientCookie: decryptCookie(r.client_cookie),
      deviceId: r.device_id,
      type: r.type === "paid" ? "paid" : "free",
    }));
  }

  /**
   * Re-read the active accounts from the DB into this instance. Called after an
   * admin edits/adds/removes an account so routing picks up the change without a
   * process restart. In-flight jobs keep their already-acquired client.
   */
  async reload(): Promise<void> {
    const accounts = await AccountPool.loadCreds();
    this.clients = accounts.map((a) => this.makeClient(a));
    this.health.clear();
    this.captcha.clear();
    this.rateLimitedUntil.clear();
    this.reservedCredits.clear();
    this.persistedRenewsOn.clear();
  }

  /**
   * Best-effort renewal of every account's session. For `__client`-backed
   * accounts this mints a fresh JWT (and persists any rotated cookie); for
   * JWT-seeded accounts it is a no-op. Called by the keep-alive loop so long
   * idle periods don't let a session lapse.
   */
  async refreshSessions(): Promise<void> {
    await Promise.allSettled(this.clients.map((c) => c.refreshJwt()));
  }

  /** Load accounts from the `suno_accounts` table (single source of truth). */
  static async fromDb(): Promise<AccountPool> {
    return new AccountPool(await AccountPool.loadCreds());
  }

  private async healthFor(client: SunoClient, ttlMs = 30_000): Promise<AccountHealth> {
    const cached = this.health.get(client.account.id);
    if (cached && Date.now() - cached.updatedAt < ttlMs) return cached.info;
    const info = await client.billingInfo();
    const subType = info.subscription_type;
    const usable = (info.models ?? []).filter((m) => m.can_use);
    // Plan catalog entry, used to label the plan and to total upcoming renewal
    // spend. A price of 0 means a free plan, so treat it as "no paid plan".
    const plan = info.plan ?? null;
    const monthlyPriceUsd = monthlyPlanPriceUsd(info);
    const planName =
      monthlyPriceUsd !== null && typeof plan?.name === "string" && plan.name.trim()
        ? plan.name.trim()
        : null;
    // Allowance for the current period, so the console can show "6,580 / 10,000
    // used" next to the remaining balance. Free plans report 0.
    const monthlyLimit =
      typeof info.monthly_limit === "number" && info.monthly_limit > 0
        ? info.monthly_limit
        : null;
    const monthlyUsage =
      monthlyLimit !== null && typeof info.monthly_usage === "number" && info.monthly_usage >= 0
        ? info.monthly_usage
        : null;
    const health: AccountHealth = {
      credits: info.total_credits_left ?? 0,
      models: usable.map((m) => m.external_key ?? "").filter(Boolean),
      plan: typeof subType === "string" ? subType : subType ? "paid" : "free",
      renewsOn: parseRenewsOn(info),
      pastDue: info.is_past_due === true,
      paused: info.is_paused === true,
      pauseScheduled: info.is_pause_scheduled === true,
      planName,
      monthlyPriceUsd,
      monthlyLimit,
      monthlyUsage,
      features: (info.accessible_features ?? []).map((f) => f.name ?? "").filter(Boolean),
      catalog: usable,
    };
    this.health.set(client.account.id, { info: health, updatedAt: Date.now() });
    this.persistRenewsOn(client.account.id, health.renewsOn);
    // Persist the probe result. Balances previously lived only in this 30s
    // in-memory cache, so a drained pool was invisible in the DB and in the
    // admin console until users reported failed songs. Best-effort: a failed
    // write must never fail routing.
    void query("UPDATE suno_accounts SET credits_left = $2 WHERE label = $1", [
      client.account.id,
      health.credits,
    ]).catch(() => {
      /* best-effort telemetry */
    });
    // The fresh balance already reflects every settled spend, so any outstanding
    // reservation for this account is now double-counting.
    this.reservedCredits.delete(client.account.id);
    return health;
  }

  /**
   * Store the renewal date Suno just reported, so the admin console can still
   * show it when the next probe fails (expired cookie) or when the account is
   * disabled and therefore never probed. Best-effort: a failed write costs
   * nothing but a missing fallback, and a `null` (free plan / omitted field) is
   * never written over a known date.
   */
  private persistRenewsOn(label: string, renewsOn: string | null): void {
    if (!renewsOn || this.persistedRenewsOn.get(label) === renewsOn) return;
    void query(
      "UPDATE suno_accounts SET renews_on = $1 WHERE label = $2 AND renews_on IS DISTINCT FROM $1",
      [renewsOn, label],
    )
      .then(() => {
        this.persistedRenewsOn.set(label, renewsOn);
      })
      .catch(() => {
        /* best-effort: the live value still renders from the health cache */
      });
  }

  /**
   * Mark an account as just-out-of-credits after a 402. Sets its cached health
   * to zero so `belowCreditFloor` skips it until the cache expires and the next
   * `billing/info` refresh runs. Without this a drained account keeps looking
   * funded for up to the health TTL and every job in that window fails with 402.
   */
  markCreditExhausted(id: string): void {
    const client = this.clients.find((c) => c.account.id === id);
    if (!client) return;
    const existing = this.health.get(id)?.info;
    const info: AccountHealth = existing
      ? { ...existing, credits: 0 }
      : {
          credits: 0,
          models: [],
          plan: "unknown",
          renewsOn: null,
          pastDue: false,
          paused: false,
          pauseScheduled: false,
          planName: null,
          monthlyPriceUsd: null,
          monthlyLimit: null,
          monthlyUsage: null,
          features: [],
          catalog: [],
        };
    this.health.set(id, { info, updatedAt: Date.now() });
  }

  /**
   * Reserve `amount` credits against an account's cached balance while a job it
   * was picked for is in flight. This is what makes `balanced` dispatch converge:
   * without it every concurrent pick reads the same 30s snapshot and chooses the
   * same richest account, so `balanced` and `max_first` would behave alike.
   * Only the `balanced` strategy reserves; `off` ignores credits and `max_first`
   * deliberately keeps drawing from the highest-balance account. Over-counting is
   * safe — a fresh `billing/info` read clears the reservation.
   */
  reserveCredits(id: string, amount: number): void {
    if (config.suno.creditStrategy !== "balanced") return;
    if (!(amount > 0)) return;
    this.reservedCredits.set(id, (this.reservedCredits.get(id) ?? 0) + amount);
  }

  /** Release a reservation made by `reserveCredits` (e.g. when a job settles). */
  releaseCredits(id: string, amount: number): void {
    if (!(amount > 0)) return;
    const next = (this.reservedCredits.get(id) ?? 0) - amount;
    if (next > 0) this.reservedCredits.set(id, next);
    else this.reservedCredits.delete(id);
  }

  /** Cached credits minus the reservations still outstanding for this account. */
  private effectiveCredits(id: string, credits: number): number {
    return Math.max(0, credits - (this.reservedCredits.get(id) ?? 0));
  }

  /** Accounts a 429 put on a short cooldown (epoch ms until they may be picked). */
  private readonly rateLimitedUntil = new Map<string, number>();

  /** Put an account on a short cooldown after a 429 so it isn't re-picked immediately. */
  markRateLimited(id: string, cooldownMs: number): void {
    if (cooldownMs <= 0) return;
    this.rateLimitedUntil.set(id, Date.now() + cooldownMs);
  }

  /**
   * Move accounts currently in a 429 cooldown to the end so a warm account is
   * preferred; when every candidate is cooling they are still tried (a brief
   * pause beats failing outright).
   */
  private prioritizeCooling(clients: SunoClient[]): SunoClient[] {
    const now = Date.now();
    const warm: SunoClient[] = [];
    const cooling: SunoClient[] = [];
    for (const c of clients) {
      const until = this.rateLimitedUntil.get(c.account.id);
      if (until && until > now) cooling.push(c);
      else {
        if (until) this.rateLimitedUntil.delete(c.account.id);
        warm.push(c);
      }
    }
    return cooling.length ? [...warm, ...cooling] : clients;
  }

  /**
   * Best-effort per-account captcha status, cached for a minute. Never throws:
   * a probe failure falls back to the last known value (or `false`).
   */
  private async captchaFor(client: SunoClient, ttlMs = 60_000): Promise<boolean> {
    const cached = this.captcha.get(client.account.id);
    if (cached && Date.now() - cached.updatedAt < ttlMs) return cached.required;
    try {
      const required = await client.captchaRequired();
      this.captcha.set(client.account.id, { required, updatedAt: Date.now() });
      return required;
    } catch {
      return cached?.required ?? false;
    }
  }

  /**
   * Live health for every candidate, keyed by account id. A probe failure is
   * captured (not thrown) so one unreachable account cannot blank out routing:
   * the caller's scan still records the message and moves on, exactly as the
   * old inline `try/catch` did.
   */
  private async probeHealth(
    clients: SunoClient[],
  ): Promise<Map<string, { health: AccountHealth } | { error: string }>> {
    const entries = await Promise.all(
      clients.map(async (c): Promise<[string, { health: AccountHealth } | { error: string }]> => {
        try {
          return [c.account.id, { health: await this.healthFor(c) }];
        } catch (e) {
          return [c.account.id, { error: e instanceof Error ? e.message : String(e) }];
        }
      }),
    );
    return new Map(entries);
  }

  /**
   * Order candidates with the configured credit strategy, using a pre-fetched
   * health map. One place so the plain, exclude, and feature pick paths all
   * balance identically.
   */
  private orderCandidates(
    candidates: SunoClient[],
    healths: Map<string, { health: AccountHealth } | { error: string }>,
    policy: RoutingPolicy,
    opts: { load?: (id: string) => number; maxPerAccount?: number; isRetry?: boolean },
  ): SunoClient[] {
    return orderForDispatch(candidates, {
      load: opts.load ?? (() => 0),
      maxPerAccount: opts.maxPerAccount,
      preferFree: policy === "prefer_free",
      strategy: config.suno.creditStrategy,
      credits: (id) => {
        const probed = healths.get(id);
        return probed && "health" in probed ? this.effectiveCredits(id, probed.health.credits) : 0;
      },
      // Use-it-or-lose-it: only a live renewal wipes the balance. A paused,
      // pause-scheduled, or past-due plan will not bill again, so its credits
      // stay usable and must not jump the queue (same rule as `forecastRenewals`).
      expiringSoon: (id) => {
        const probed = healths.get(id);
        if (!probed || !("health" in probed)) return false;
        const health = probed.health;
        if (health.pastDue || health.paused || health.pauseScheduled) return false;
        return resetsSoon(health.renewsOn, { withinDays: config.suno.renewalWindowDays });
      },
      // Earliest renewal first at any distance. A window of 0 is the operator's
      // off switch for every renewal preference, restoring balance-first.
      deadline: (id) => {
        const probed = healths.get(id);
        if (!(config.suno.renewalWindowDays > 0)) return NO_SPEND_DEADLINE;
        if (!probed || !("health" in probed)) return NO_SPEND_DEADLINE;
        return spendDeadline(probed.health, { isRetry: opts.isRetry });
      },
      depleted: (id) => {
        const probed = healths.get(id);
        if (!probed || !("health" in probed)) return false;
        return belowCreditFloor(this.effectiveCredits(id, probed.health.credits));
      },
    });
  }

  /**
   * Shared selection scan: order the candidates, then return the first that is
   * funded, advertises `model` (or is kept as a last-resort fallback when it
   * doesn't), and isn't cooling after a 429.
   */
  private async pickFrom(
    candidates: SunoClient[],
    model: string | undefined,
    policy: RoutingPolicy,
    opts: { load?: (id: string) => number; maxPerAccount?: number; isRetry?: boolean },
  ): Promise<SunoClient> {
    // Retired keys are folded onto the current model first, so an old client's
    // request still matches the account catalog instead of falling through.
    const want = normalizeModel(model);
    const healths = await this.probeHealth(candidates);
    const ordered = this.orderCandidates(candidates, healths, policy, opts);
    let lastError = "No healthy account available.";
    let fallback: SunoClient | null = null;
    let sawLowCredits = false;
    for (const client of this.prioritizeCooling(ordered)) {
      const probed = healths.get(client.account.id);
      if (!probed) continue;
      if ("error" in probed) {
        lastError = probed.error;
        continue;
      }
      const health = probed.health;
      if (belowCreditFloor(health.credits)) {
        sawLowCredits = true;
        continue;
      }
      if (want && health.models.length && !health.models.includes(want)) {
        // Suno isn't advertising this model for the account — but a key it
        // won't advertise may still be accepted, so keep the account as a
        // last resort rather than failing with "no healthy account".
        fallback ??= client;
        continue;
      }
      return client;
    }
    if (fallback) return fallback;
    if (sawLowCredits) {
      throw new Error("No Suno account with available credits for this model.");
    }
    throw new Error(lastError);
  }

  /**
   * Pick a healthy account that can use `model`, has credits, and matches the
   * routing `policy` (prefer_free / paid_only / any).
   */
  async pick(
    model?: string,
    policy: RoutingPolicy = "any",
    opts: { load?: (id: string) => number; maxPerAccount?: number } = {},
  ): Promise<SunoClient> {
    if (this.clients.length === 0) throw new Error("No Suno accounts configured.");
    const filtered = this.clients.filter((c) => {
      if (policy === "paid_only") return (c.account.type ?? "free") === "paid";
      return true;
    });
    if (filtered.length === 0 && policy === "paid_only") {
      throw new Error(
        "No paid Suno account is available for this model; premium models require a paid account.",
      );
    }
    return this.pickFrom(filtered, model, policy, opts);
  }

  /**
   * Pick a healthy account that advertises a capability, falling back to the
   * generic pick when none does. Used for features only some plans have — e.g.
   * custom Voice needs a Premier account (`studio`).
   */
  async pickFeature(
    feature: string,
    model?: string,
    policy: RoutingPolicy = "any",
    opts: { load?: (id: string) => number; maxPerAccount?: number } = {},
  ): Promise<SunoClient> {
    const want = normalizeModel(model);
    const candidates = this.clients.filter(
      (c) => policy !== "paid_only" || (c.account.type ?? "free") === "paid",
    );
    const healths = await this.probeHealth(candidates);
    const ordered = this.orderCandidates(candidates, healths, policy, opts);
    for (const client of this.prioritizeCooling(ordered)) {
      const probed = healths.get(client.account.id);
      if (!probed || "error" in probed) continue;
      const health = probed.health;
      if (belowCreditFloor(health.credits) || !health.features.includes(feature)) continue;
      if (want && health.models.length && !health.models.includes(want)) continue;
      return client;
    }
    return this.pick(model, policy, opts);
  }

  /** Feature-aware `pickExcept` for retries across accounts. */
  async pickFeatureExcept(
    feature: string,
    excludeIds: string[],
    model?: string,
    policy: RoutingPolicy = "any",
    opts: { load?: (id: string) => number; maxPerAccount?: number } = {},
  ): Promise<SunoClient> {
    const exclude = new Set(excludeIds);
    const want = normalizeModel(model);
    const candidates = this.clients.filter(
      (c) =>
        !exclude.has(c.account.id) &&
        (policy !== "paid_only" || (c.account.type ?? "free") === "paid"),
    );
    const healths = await this.probeHealth(candidates);
    const ordered = this.orderCandidates(candidates, healths, policy, {
      ...opts,
      isRetry: excludeIds.length > 0,
    });
    for (const client of this.prioritizeCooling(ordered)) {
      const probed = healths.get(client.account.id);
      if (!probed || "error" in probed) continue;
      const health = probed.health;
      if (belowCreditFloor(health.credits) || !health.features.includes(feature)) continue;
      if (want && health.models.length && !health.models.includes(want)) continue;
      return client;
    }
    return this.pickExcept(excludeIds, model, policy, opts);
  }

  /** Return the client for a specific account id, or null when not pooled. */
  get(accountId: string): SunoClient | null {
    return this.clients.find((c) => c.account.id === accountId) ?? null;
  }

  /**
   * Like pick() but skips clients whose account id is in excludeIds.
   * Throws if no candidates remain after filtering.
   */
  async pickExcept(
    excludeIds: string[],
    model?: string,
    policy: RoutingPolicy = "any",
    opts: { load?: (id: string) => number; maxPerAccount?: number } = {},
  ): Promise<SunoClient> {
    if (this.clients.length === 0) throw new Error("No Suno accounts configured.");
    const exclude = new Set(excludeIds);
    const filtered = this.clients.filter((c) => {
      if (exclude.has(c.account.id)) return false;
      if (policy === "paid_only") return (c.account.type ?? "free") === "paid";
      return true;
    });
    if (filtered.length === 0) {
      const anyPaid = this.clients.some((c) => (c.account.type ?? "free") === "paid");
      if (policy === "paid_only" && !anyPaid) {
        throw new Error(
          "No paid Suno account is available for this model; premium models require a paid account.",
        );
      }
      throw new Error("No Suno accounts available after excluding attempted ones.");
    }
    return this.pickFrom(filtered, model, policy, { ...opts, isRetry: excludeIds.length > 0 });
  }
}
