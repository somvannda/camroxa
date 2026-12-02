"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { LoadingState } from "@/components/ui/Feedback";
import { Modal } from "@/components/ui/Modal";
import { dateTime, num, percentPrecise, usd } from "@/lib/format";

export type DetailTarget =
  | { kind: "failure"; reason: string }
  | { kind: "endpoint" | "user"; value: string }
  | { kind: "model"; value: string };

interface Agg {
  count: number;
  success: number;
  failed: number;
  credits: number;
  revenue: number;
}

interface FailureRow {
  id: string;
  type: string;
  endpoint: string | null;
  model: string | null;
  account_id: string | null;
  credits: number | null;
  created_at: string;
  updated_at: string;
  error: string;
  error_length: number;
  email: string | null;
}

interface FailureData {
  range: { days: number };
  reason: string;
  totals: {
    count: number;
    users: number;
    first_seen: string | null;
    last_seen: string | null;
  };
  by_endpoint: { endpoint: string; count: number }[];
  by_model: { model: string | null; count: number }[];
  series: { day: string; count: number }[];
  rows: FailureRow[];
  total: number;
  page: number;
  page_size: number;
}

interface ModelAgg extends Agg {
  model: string | null;
  endpoints: string[];
}

interface DetailData {
  range: { days: number };
  dimension: "endpoint" | "model" | "user";
  value: string;
  totals: Agg;
  series: Array<Agg & { day: string }>;
  by_endpoint: Array<Agg & { endpoint: string }>;
  by_model: ModelAgg[];
  by_user: Array<Agg & { user_id: string; email: string }>;
  by_error: { reason: string; count: number }[];
  recent_failures: Array<
    Pick<
      FailureRow,
      "id" | "endpoint" | "model" | "account_id" | "updated_at" | "error" | "email"
    >
  >;
}

function dayLabel(day: string): string {
  const d = new Date(`${day}T00:00:00`);
  return Number.isNaN(d.getTime())
    ? day
    : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function errorLabel(reason: string): string {
  return reason === "unknown" ? "Unknown error" : reason;
}

function modelLabel(model: string | null): string {
  return model || "No model";
}

function endpointSummary(endpoints: string[] | undefined): string | undefined {
  if (!endpoints || endpoints.length === 0) return undefined;
  const sorted = [...endpoints].sort();
  const head = sorted.slice(0, 6).join(" · ");
  return sorted.length > 6 ? `${head} +${sorted.length - 6} more` : head;
}

export function AnalyticsDetailDialog({
  target,
  days,
  onClose,
  onNavigate,
}: {
  target: DetailTarget | null;
  days: number;
  onClose: () => void;
  onNavigate: (target: DetailTarget) => void;
}) {
  const title = !target
    ? "Details"
    : target.kind === "failure"
      ? "Failure details"
      : target.kind === "endpoint"
        ? `Endpoint · ${target.value}`
        : target.kind === "model"
          ? target.value
            ? `Model · ${target.value}`
            : "Requests without a model"
          : `User · ${target.value}`;
  const key = target
    ? target.kind === "failure"
      ? `failure:${target.reason}`
      : `${target.kind}:${target.value}`
    : "none";

  return (
    <Modal open={Boolean(target)} onClose={onClose} title={title} className="max-w-4xl">
      {target && <DialogBody key={key} target={target} days={days} onNavigate={onNavigate} />}
    </Modal>
  );
}

function DialogBody({
  target,
  days,
  onNavigate,
}: {
  target: DetailTarget;
  days: number;
  onNavigate: (target: DetailTarget) => void;
}) {
  const [page, setPage] = useState(1);
  const [failure, setFailure] = useState<FailureData | null>(null);
  const [detail, setDetail] = useState<DetailData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    const path =
      target.kind === "failure"
        ? `/admin/analytics/failures?days=${days}&reason=${encodeURIComponent(
            target.reason,
          )}&page=${page}&pageSize=25`
        : `/admin/analytics/detail?days=${days}&dimension=${target.kind}&value=${encodeURIComponent(
            target.value,
          )}`;
    apiFetch<FailureData | DetailData>(path)
      .then((data) => {
        if (!active) return;
        if (target.kind === "failure") setFailure(data as FailureData);
        else setDetail(data as DetailData);
      })
      .catch((e) => {
        if (active) setError(e instanceof Error ? e.message : "Failed to load details");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [target, days, page]);

  // Loading/error are toggled by the pagination handler rather than the effect
  // body; a synchronous setState inside an effect would cascade renders.
  function changePage(nextPage: number) {
    setLoading(true);
    setError("");
    setPage(nextPage);
  }

  if (loading) return <LoadingState label="Loading details…" />;
  if (error) {
    return (
      <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-300">
        {error}
      </div>
    );
  }

  if (target.kind === "failure") {
    if (!failure) return null;
    return <FailureView data={failure} onNavigate={onNavigate} onPageChange={changePage} />;
  }

  if (!detail) return null;
  return <BreakdownView data={detail} target={target} onNavigate={onNavigate} />;
}

function FailureView({
  data,
  onNavigate,
  onPageChange,
}: {
  data: FailureData;
  onNavigate: (target: DetailTarget) => void;
  onPageChange: (page: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-red-500/25 bg-red-500/5 px-3 py-2">
        <div className="text-[11px] font-semibold text-red-300">Grouped error</div>
        <p className="mt-1 font-mono text-xs break-all text-red-200">{data.reason}</p>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Occurrences" value={num(data.totals.count)} />
        <Stat label="Users affected" value={num(data.totals.users)} />
        <Stat label="First seen" value={dateTime(data.totals.first_seen)} />
        <Stat label="Last seen" value={dateTime(data.totals.last_seen)} />
      </div>

      <MiniTrend
        data={data.series.map((s) => ({ day: s.day, count: s.count, failed: s.count }))}
        caption="Failures per day"
      />

      <div className="grid gap-4 sm:grid-cols-2">
        <BreakdownList
          title="Affected endpoints"
          items={data.by_endpoint.map((e) => ({
            label: e.endpoint,
            value: e.count,
            onClick:
              e.endpoint === "(none)"
                ? undefined
                : () => onNavigate({ kind: "endpoint", value: e.endpoint }),
          }))}
        />
        <BreakdownList
          title="Affected models"
          items={data.by_model.map((m) => ({
            label: modelLabel(m.model),
            value: m.count,
            onClick: () => onNavigate({ kind: "model", value: m.model ?? "" }),
          }))}
        />
      </div>

      <div>
        <div className="mb-1.5 flex items-center justify-between">
          <h3 className="text-xs font-semibold text-[var(--muted)]">Occurrences</h3>
          <span className="text-[11px] text-[var(--muted)]">{num(data.total)} total</span>
        </div>
        <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
          <table className="w-full text-xs">
            <thead className="bg-white/5 text-left text-[var(--muted)]">
              <tr>
                <th scope="col" className="px-2 py-2">When</th>
                <th scope="col" className="px-2 py-2">User</th>
                <th scope="col" className="px-2 py-2">Endpoint</th>
                <th scope="col" className="px-2 py-2">Model</th>
                <th scope="col" className="px-2 py-2">Suno account</th>
                <th scope="col" className="px-2 py-2">Error</th>
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r) => (
                <tr key={r.id} className="border-t border-[var(--border)] align-top">
                  <td className="whitespace-nowrap px-2 py-2 text-[var(--muted)]">
                    <span title={`created ${dateTime(r.created_at)}`}>{dateTime(r.updated_at)}</span>
                  </td>
                  <td className="px-2 py-2">{r.email ?? "—"}</td>
                  <td className="px-2 py-2 font-mono">{r.endpoint ?? "—"}</td>
                  <td className="px-2 py-2">{modelLabel(r.model)}</td>
                  <td className="px-2 py-2 text-[11px] text-[var(--muted)]">{r.account_id ?? "—"}</td>
                  <td className="max-w-sm px-2 py-2">
                    <span
                      className="line-clamp-2 break-all font-mono text-[11px] text-red-300"
                      title={r.error}
                    >
                      {r.error}
                    </span>
                    {r.error_length > 4000 && (
                      <span className="mt-0.5 block text-[10px] text-[var(--muted)]">
                        truncated to 4,000 characters
                      </span>
                    )}
                  </td>
                </tr>
              ))}
              {data.rows.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-2 py-4 text-center text-[var(--muted)]">
                    No occurrences in this period.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        {data.total > data.page_size && (
          <div className="mt-2 flex items-center justify-between text-xs text-[var(--muted)]">
            <span>
              Page {data.page} / {pages}
            </span>
            <span className="flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={data.page <= 1}
                onClick={() => onPageChange(Math.max(1, data.page - 1))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={data.page >= pages}
                onClick={() => onPageChange(Math.min(pages, data.page + 1))}
              >
                Next
              </Button>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

function BreakdownView({
  data,
  target,
  onNavigate,
}: {
  data: DetailData;
  target: DetailTarget;
  onNavigate: (target: DetailTarget) => void;
}) {
  const sr = percentPrecise(data.totals.success, data.totals.count);

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        <Stat label="Requests" value={num(data.totals.count)} />
        <Stat label="Success" value={sr} />
        <Stat
          label="Failed"
          value={num(data.totals.failed)}
          tone={data.totals.failed > 0 ? "danger" : undefined}
        />
        <Stat label="Credits" value={num(data.totals.credits)} />
        <Stat label="Revenue" value={usd(data.totals.revenue)} />
      </div>

      <MiniTrend data={data.series} caption="Requests per day" />

      <div className="grid gap-4 sm:grid-cols-2">
        {target.kind !== "endpoint" && (
          <BreakdownList
            title="Endpoints"
            items={data.by_endpoint.map((e) => ({
              label: e.endpoint,
              value: e.count,
              hint: `${num(e.failed)} failed · ${num(e.credits)} credits`,
              onClick:
                e.endpoint === "(none)"
                  ? undefined
                  : () => onNavigate({ kind: "endpoint", value: e.endpoint }),
            }))}
          />
        )}
        {target.kind !== "model" && (
          <BreakdownList
            title="Models"
            items={data.by_model.map((m) => ({
              label: modelLabel(m.model),
              value: m.count,
              hint:
                m.model === null && m.endpoints.length > 0
                  ? `endpoints without a model: ${endpointSummary(m.endpoints)}`
                  : `${num(m.failed)} failed · ${num(m.credits)} credits`,
              onClick: () =>
                onNavigate({ kind: "model", value: m.model ?? "" }),
            }))}
          />
        )}
        {target.kind !== "user" && (
          <BreakdownList
            title="Top users"
            items={data.by_user.map((u) => ({
              label: u.email,
              value: u.count,
              hint: `${num(u.failed)} failed · ${usd(u.revenue)}`,
              onClick: () => onNavigate({ kind: "user", value: u.email }),
            }))}
          />
        )}
        <BreakdownList
          title="Failure reasons"
          items={data.by_error.map((e) => ({
            label: errorLabel(e.reason),
            value: e.count,
            mono: true,
            onClick: () => onNavigate({ kind: "failure", reason: e.reason }),
          }))}
        />
      </div>

      <div>
        <div className="mb-1.5 flex items-center justify-between">
          <h3 className="text-xs font-semibold text-[var(--muted)]">Recent failures</h3>
          <span className="text-[11px] text-[var(--muted)]">latest 10</span>
        </div>
        <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
          <table className="w-full text-xs">
            <thead className="bg-white/5 text-left text-[var(--muted)]">
              <tr>
                <th scope="col" className="px-2 py-2">When</th>
                <th scope="col" className="px-2 py-2">User</th>
                <th scope="col" className="px-2 py-2">Endpoint</th>
                <th scope="col" className="px-2 py-2">Model</th>
                <th scope="col" className="px-2 py-2">Suno account</th>
                <th scope="col" className="px-2 py-2">Error</th>
              </tr>
            </thead>
            <tbody>
              {data.recent_failures.map((r) => (
                <tr key={r.id} className="border-t border-[var(--border)] align-top">
                  <td className="whitespace-nowrap px-2 py-2 text-[var(--muted)]">
                    {dateTime(r.updated_at)}
                  </td>
                  <td className="px-2 py-2">{r.email ?? "—"}</td>
                  <td className="px-2 py-2 font-mono">{r.endpoint ?? "—"}</td>
                  <td className="px-2 py-2">{modelLabel(r.model)}</td>
                  <td className="px-2 py-2 text-[11px] text-[var(--muted)]">{r.account_id ?? "—"}</td>
                  <td className="max-w-sm px-2 py-2">
                    <span
                      className="line-clamp-2 break-all font-mono text-[11px] text-red-300"
                      title={r.error}
                    >
                      {r.error}
                    </span>
                  </td>
                </tr>
              ))}
              {data.recent_failures.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-2 py-4 text-center text-[var(--muted)]">
                    No failures in this period.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "danger";
}) {
  return (
    <div className="rounded-lg border border-[var(--border)] bg-black/20 px-3 py-2">
      <div className="text-[10px] text-[var(--muted)]">{label}</div>
      <div
        className={`mt-0.5 text-sm font-semibold tabular-nums ${
          tone === "danger" ? "text-red-300" : ""
        }`}
      >
        {value}
      </div>
    </div>
  );
}

function MiniTrend({
  data,
  caption,
}: {
  data: Array<{ day: string; count: number; failed?: number }>;
  caption: string;
}) {
  if (data.length === 0) return null;
  const max = Math.max(1, ...data.map((d) => d.count));
  const total = data.reduce((acc, d) => acc + d.count, 0);
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[11px] text-[var(--muted)]">
        <span>{caption}</span>
        <span>{num(total)} total</span>
      </div>
      <div className="flex h-20 items-end gap-[2px] rounded-lg bg-black/20 p-2">
        {data.map((d) => {
          const failed = d.failed ?? 0;
          const height = d.count === 0 ? 0 : Math.max(2, (d.count / max) * 100);
          return (
            <div
              key={d.day}
              className="flex h-full flex-1 flex-col justify-end"
              title={`${dayLabel(d.day)}: ${num(d.count)} requests${
                d.failed !== undefined ? ` · ${num(failed)} failed` : ""
              }`}
            >
              <div
                className="flex w-full flex-col justify-end overflow-hidden rounded-t"
                style={{ height: `${height}%` }}
              >
                {failed > 0 && (
                  <div className="bg-red-400/80" style={{ height: `${(failed / d.count) * 100}%` }} />
                )}
                {d.count - failed > 0 && (
                  <div
                    className="grad-bg"
                    style={{ height: `${((d.count - failed) / d.count) * 100}%` }}
                  />
                )}
              </div>
            </div>
          );
        })}
      </div>
      <div className="mt-1 flex justify-between text-[10px] text-[var(--muted)]">
        <span>{dayLabel(data[0].day)}</span>
        <span>{dayLabel(data[data.length - 1].day)}</span>
      </div>
    </div>
  );
}

function BreakdownList({
  title,
  items,
}: {
  title: string;
  items: Array<{
    label: string;
    value: number;
    hint?: string;
    mono?: boolean;
    onClick?: () => void;
  }>;
}) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return (
    <div>
      <h3 className="mb-1.5 text-xs font-semibold text-[var(--muted)]">{title}</h3>
      <ul className="space-y-0.5">
        {items.map((item, i) => {
          const content = (
            <>
              <span
                className="relative z-10 min-w-0 flex-1 truncate"
                title={item.label}
              >
                <span className={item.mono ? "font-mono text-[11px]" : ""}>{item.label}</span>
                {item.hint && (
                  <span className="mt-0.5 block truncate text-[10px] font-normal text-[var(--muted)]">
                    {item.hint}
                  </span>
                )}
              </span>
              <span className="relative z-10 shrink-0 tabular-nums text-[var(--muted)]">
                {num(item.value)}
              </span>
            </>
          );
          return (
            <li key={`${item.label}-${i}`}>
              {item.onClick ? (
                <button
                  type="button"
                  onClick={item.onClick}
                  className="group relative flex w-full items-start gap-2 rounded px-2 py-1 text-left text-xs hover:bg-white/5"
                  title={item.label}
                >
                  <span
                    className="absolute inset-y-0 left-0 rounded bg-[var(--violet)]/10"
                    style={{ width: `${(item.value / max) * 100}%` }}
                  />
                  {content}
                </button>
              ) : (
                <div className="relative flex w-full items-start gap-2 px-2 py-1 text-xs">
                  <span
                    className="absolute inset-y-0 left-0 rounded bg-[var(--violet)]/10"
                    style={{ width: `${(item.value / max) * 100}%` }}
                  />
                  {content}
                </div>
              )}
            </li>
          );
        })}
        {items.length === 0 && (
          <li className="px-2 py-1 text-xs text-[var(--muted)]">None in this period.</li>
        )}
      </ul>
    </div>
  );
}
