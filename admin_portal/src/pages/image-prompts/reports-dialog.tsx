import { Fragment, useEffect, useMemo, useState } from 'react';
import {
  ChevronDown,
  Loader2,
  RefreshCcw,
  Search,
} from 'lucide-react';

import { useImagePromptReports } from '@/hooks/use-image-prompts';
import { useChannelProfileLogoThumbBlob } from '@/hooks/use-users';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import type {
  ImagePromptKind,
  ImagePromptReportProfile,
  ImagePromptReportStyle,
} from '@/types/image-prompts';

type ReportView = 'profiles' | 'prompts' | 'timeline';

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function formatShortDate(value: string): string {
  const parsed = new Date(`${value}T00:00:00`);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function initials(label: string): string {
  return (
    label
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map((part) => part.charAt(0).toUpperCase())
      .join('') || '?'
  );
}

function KindBadge({ kind }: { kind: ImagePromptKind }) {
  return (
    <Badge
      variant="outline"
      className={
        kind === 'background'
          ? 'border-sky-500/30 bg-sky-500/10 text-sky-300'
          : 'border-fuchsia-500/30 bg-fuchsia-500/10 text-fuchsia-300'
      }
    >
      {kind === 'background' ? 'Background' : 'Thumbnail'}
    </Badge>
  );
}

function ProfileThumb({
  profileId,
  enabled,
  label,
}: {
  profileId: string;
  enabled: boolean;
  label: string;
}) {
  const { data: blob } = useChannelProfileLogoThumbBlob(enabled ? profileId : '', 96);
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!blob) {
      setUrl(null);
      return;
    }
    const objectUrl = URL.createObjectURL(blob);
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [blob]);

  if (!url) {
    return (
      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-slate-800 text-[10px] font-semibold text-slate-400">
        {initials(label)}
      </div>
    );
  }
  return (
    <img
      src={url}
      alt={`${label} logo`}
      className="h-9 w-9 shrink-0 rounded-lg object-cover ring-1 ring-white/10"
    />
  );
}

function ProfileIdentity({
  profile,
}: {
  profile: Pick<
    ImagePromptReportProfile,
    'profile_id' | 'profile_name' | 'logo_available' | 'user_email' | 'user_display_name'
  >;
}) {
  return (
    <div className="flex items-center gap-3">
      <ProfileThumb
        profileId={profile.profile_id}
        enabled={profile.logo_available}
        label={profile.profile_name}
      />
      <div className="min-w-0">
        <div className="truncate font-medium text-slate-200">{profile.profile_name || '—'}</div>
        <div className="truncate text-xs text-slate-400">
          {profile.user_display_name || profile.user_email || 'Unknown account'}
        </div>
      </div>
    </div>
  );
}

function SummaryCard({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3">
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-xl font-semibold text-slate-100">{value}</div>
    </div>
  );
}

function ProfileUsageDetails({ profile }: { profile: ImagePromptReportProfile }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1">
        <p className="text-xs font-medium text-slate-300">Prompt usage for {profile.profile_name}</p>
        <p className="text-[11px] text-slate-500">
          Repeated {profile.repeat_uses} time{profile.repeat_uses === 1 ? '' : 's'} beyond the first use
        </p>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Prompt</TableHead>
            <TableHead className="w-[80px] text-right">Uses</TableHead>
            <TableHead className="w-[110px] text-right">Days used</TableHead>
            <TableHead className="w-[170px]">First used</TableHead>
            <TableHead className="w-[170px]">Last used</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {profile.styles.map((style) => (
            <TableRow key={`${profile.profile_id}-${style.style_id}`}>
              <TableCell>
                <div className="flex items-center gap-2">
                  <KindBadge kind={style.kind} />
                  <span className="text-sm text-slate-200">{style.name}</span>
                  {style.uses > 1 ? (
                    <Badge
                      variant="outline"
                      className="border-amber-500/30 bg-amber-500/10 text-amber-300"
                    >
                      repeated
                    </Badge>
                  ) : null}
                </div>
              </TableCell>
              <TableCell className="text-right font-medium text-slate-200">{style.uses}</TableCell>
              <TableCell className="text-right text-slate-300">{style.days_used}</TableCell>
              <TableCell className="text-slate-400">{formatDateTime(style.first_used_at)}</TableCell>
              <TableCell className="text-slate-400">{formatDateTime(style.last_used_at)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function StyleUsageDetails({ style }: { style: ImagePromptReportStyle }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1">
        <p className="text-xs font-medium text-slate-300">Profiles that used {style.name}</p>
        <p className="text-[11px] text-slate-500">
          {style.profile_count} profile{style.profile_count === 1 ? '' : 's'} · {style.uses} total use
          {style.uses === 1 ? '' : 's'}
        </p>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Profile</TableHead>
            <TableHead className="w-[90px] text-right">Uses</TableHead>
            <TableHead className="w-[170px]">First used</TableHead>
            <TableHead className="w-[170px]">Last used</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {style.profiles.map((profile) => (
            <TableRow key={`${style.style_id}-${profile.profile_id}`}>
              <TableCell>
                <ProfileIdentity profile={profile} />
              </TableCell>
              <TableCell className="text-right font-medium text-slate-200">{profile.uses}</TableCell>
              <TableCell className="text-slate-400">{formatDateTime(profile.first_used_at)}</TableCell>
              <TableCell className="text-slate-400">{formatDateTime(profile.last_used_at)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export function ImagePromptReportsDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [view, setView] = useState<ReportView>('profiles');
  const [kind, setKind] = useState<'all' | ImagePromptKind>('all');
  const [period, setPeriod] = useState('all');
  const [query, setQuery] = useState('');
  const [expandedProfile, setExpandedProfile] = useState<string | null>(null);
  const [expandedStyle, setExpandedStyle] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setQuery('');
      setExpandedProfile(null);
      setExpandedStyle(null);
    }
  }, [open]);

  const days = period === 'all' ? undefined : Number(period);
  const reportsQuery = useImagePromptReports(
    { kind: kind === 'all' ? undefined : kind, days },
    open,
  );
  const data = reportsQuery.data;

  const normalizedQuery = query.trim().toLowerCase();

  const filteredProfiles = useMemo(() => {
    const profiles = data?.profiles ?? [];
    if (!normalizedQuery) return profiles;
    return profiles.filter(
      (profile) =>
        profile.profile_name.toLowerCase().includes(normalizedQuery) ||
        (profile.user_email ?? '').toLowerCase().includes(normalizedQuery) ||
        (profile.user_display_name ?? '').toLowerCase().includes(normalizedQuery) ||
        profile.styles.some((style) => style.name.toLowerCase().includes(normalizedQuery)),
    );
  }, [data?.profiles, normalizedQuery]);

  const filteredStyles = useMemo(() => {
    const styles = data?.styles ?? [];
    if (!normalizedQuery) return styles;
    return styles.filter(
      (style) =>
        style.name.toLowerCase().includes(normalizedQuery) ||
        style.profiles.some(
          (profile) =>
            profile.profile_name.toLowerCase().includes(normalizedQuery) ||
            (profile.user_email ?? '').toLowerCase().includes(normalizedQuery),
        ),
    );
  }, [data?.styles, normalizedQuery]);

  const recentDays = useMemo(() => (data?.by_day ?? []).slice(-90), [data?.by_day]);
  const chartDays = useMemo(() => {
    const firstUsage = recentDays[0];
    const lastUsage = recentDays[recentDays.length - 1];
    if (!firstUsage || !lastUsage) return [];
    const usageByDate = new Map(recentDays.map((day) => [day.usage_date, day.uses]));
    const firstUsed = new Date(`${firstUsage.usage_date}T00:00:00Z`);
    const lastUsed = new Date(`${lastUsage.usage_date}T00:00:00Z`);
    const windowStart = new Date(lastUsed.getTime() - 89 * 24 * 60 * 60 * 1000);
    const cursor = new Date(Math.max(firstUsed.getTime(), windowStart.getTime()));
    const result: { usage_date: string; uses: number }[] = [];
    while (cursor.getTime() <= lastUsed.getTime()) {
      const key = cursor.toISOString().slice(0, 10);
      result.push({ usage_date: key, uses: usageByDate.get(key) ?? 0 });
      cursor.setUTCDate(cursor.getUTCDate() + 1);
    }
    return result;
  }, [recentDays]);
  const maxDailyUses = useMemo(
    () => Math.max(1, ...chartDays.map((day) => day.uses)),
    [chartDays],
  );
  const firstRecentDay = chartDays[0];
  const lastRecentDay = chartDays[chartDays.length - 1];

  const changeFilter = (next: () => void) => {
    next();
    setExpandedProfile(null);
    setExpandedStyle(null);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] w-[calc(100vw-2rem)] max-w-6xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Image Prompt Reports</DialogTitle>
          <DialogDescription>
            Library prompt usage recorded on image jobs. Counts show which channel profiles used
            each prompt, how often, and whether the same prompt was reused over time. Manual prompts
            that were not linked to a saved style are not counted here.
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <SummaryCard label="Prompt uses" value={data?.totals.prompt_uses ?? '—'} />
          <SummaryCard label="Profiles" value={data?.totals.profiles ?? '—'} />
          <SummaryCard label="Prompts used" value={data?.totals.prompts_used ?? '—'} />
          <SummaryCard label="Repeat uses" value={data?.totals.repeat_uses ?? '—'} />
        </div>

        <div className="flex flex-col gap-2 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant={view === 'profiles' ? 'default' : 'outline'}
              onClick={() => changeFilter(() => setView('profiles'))}
            >
              By profile
            </Button>
            <Button
              size="sm"
              variant={view === 'prompts' ? 'default' : 'outline'}
              onClick={() => changeFilter(() => setView('prompts'))}
            >
              By prompt
            </Button>
            <Button
              size="sm"
              variant={view === 'timeline' ? 'default' : 'outline'}
              onClick={() => changeFilter(() => setView('timeline'))}
            >
              Timeline
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
              <Input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search profile or prompt…"
                className="h-9 w-56 pl-9 text-sm"
              />
            </div>
            <Select
              value={kind}
              onValueChange={(value) =>
                changeFilter(() => setKind(value as 'all' | ImagePromptKind))
              }
            >
              <SelectTrigger className="h-9 w-[145px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All prompts</SelectItem>
                <SelectItem value="background">Background</SelectItem>
                <SelectItem value="thumbnail">Thumbnail</SelectItem>
              </SelectContent>
            </Select>
            <Select
              value={period}
              onValueChange={(value) => changeFilter(() => setPeriod(value))}
            >
              <SelectTrigger className="h-9 w-[130px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All time</SelectItem>
                <SelectItem value="7">Last 7 days</SelectItem>
                <SelectItem value="30">Last 30 days</SelectItem>
                <SelectItem value="90">Last 90 days</SelectItem>
                <SelectItem value="365">Last year</SelectItem>
              </SelectContent>
            </Select>
            <Button
              variant="outline"
              size="icon"
              className="h-9 w-9"
              onClick={() => reportsQuery.refetch()}
              disabled={reportsQuery.isFetching}
              title="Refresh reports"
            >
              <RefreshCcw className={`h-4 w-4 ${reportsQuery.isFetching ? 'animate-spin' : ''}`} />
            </Button>
          </div>
        </div>

        {reportsQuery.isLoading ? (
          <div className="flex items-center gap-2 py-10 text-sm text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading prompt usage…
          </div>
        ) : reportsQuery.isError ? (
          <div className="rounded-xl border border-red-500/20 bg-red-500/5 px-4 py-6 text-sm text-red-300">
            Unable to load prompt usage reports. Check the API logs and try again.
          </div>
        ) : !data || data.totals.prompt_uses === 0 ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 px-4 py-10 text-center">
            <p className="text-sm font-medium text-slate-200">No library prompt usage yet</p>
            <p className="mt-1 text-sm text-slate-400">
              Usage appears after image jobs are created with a saved library prompt style. Try
              clearing the filters or generating images from the desktop app.
            </p>
          </div>
        ) : view === 'profiles' ? (
          filteredProfiles.length === 0 ? (
            <p className="py-8 text-center text-sm text-slate-400">No profiles match this search.</p>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Profile</TableHead>
                    <TableHead className="w-[90px] text-right">Uses</TableHead>
                    <TableHead className="w-[100px] text-right">Prompts</TableHead>
                    <TableHead className="w-[100px] text-right">Repeats</TableHead>
                    <TableHead className="w-[170px]">Last used</TableHead>
                    <TableHead className="w-[50px]" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filteredProfiles.map((profile) => {
                    const expanded = expandedProfile === profile.profile_id;
                    return (
                      <Fragment key={profile.profile_id}>
                        <TableRow
                          className="cursor-pointer"
                          onClick={() =>
                            setExpandedProfile(expanded ? null : profile.profile_id)
                          }
                        >
                          <TableCell>
                            <ProfileIdentity profile={profile} />
                          </TableCell>
                          <TableCell className="text-right font-medium text-slate-200">
                            {profile.prompt_uses}
                          </TableCell>
                          <TableCell className="text-right text-slate-300">
                            {profile.distinct_prompts}
                          </TableCell>
                          <TableCell className="text-right text-slate-300">
                            {profile.repeat_uses}
                          </TableCell>
                          <TableCell className="text-slate-400">
                            {formatDateTime(profile.last_used_at)}
                          </TableCell>
                          <TableCell className="text-right">
                            <ChevronDown
                              className={`h-4 w-4 text-slate-400 transition-transform ${
                                expanded ? 'rotate-180' : ''
                              }`}
                            />
                          </TableCell>
                        </TableRow>
                        {expanded ? (
                          <TableRow>
                            <TableCell colSpan={6} className="bg-slate-950/30 p-3">
                              <ProfileUsageDetails profile={profile} />
                            </TableCell>
                          </TableRow>
                        ) : null}
                      </Fragment>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )
        ) : view === 'prompts' ? (
          filteredStyles.length === 0 ? (
            <p className="py-8 text-center text-sm text-slate-400">No prompts match this search.</p>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-[120px]">Kind</TableHead>
                    <TableHead>Prompt</TableHead>
                    <TableHead className="w-[90px] text-right">Uses</TableHead>
                    <TableHead className="w-[100px] text-right">Profiles</TableHead>
                    <TableHead className="w-[170px]">First used</TableHead>
                    <TableHead className="w-[170px]">Last used</TableHead>
                    <TableHead className="w-[50px]" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filteredStyles.map((style) => {
                    const expanded = expandedStyle === style.style_id;
                    return (
                      <Fragment key={style.style_id}>
                        <TableRow
                          className="cursor-pointer"
                          onClick={() => setExpandedStyle(expanded ? null : style.style_id)}
                        >
                          <TableCell>
                            <KindBadge kind={style.kind} />
                          </TableCell>
                          <TableCell className="font-medium text-slate-200">{style.name}</TableCell>
                          <TableCell className="text-right font-medium text-slate-200">
                            {style.uses}
                          </TableCell>
                          <TableCell className="text-right text-slate-300">
                            {style.profile_count}
                          </TableCell>
                          <TableCell className="text-slate-400">
                            {formatDateTime(style.first_used_at)}
                          </TableCell>
                          <TableCell className="text-slate-400">
                            {formatDateTime(style.last_used_at)}
                          </TableCell>
                          <TableCell className="text-right">
                            <ChevronDown
                              className={`h-4 w-4 text-slate-400 transition-transform ${
                                expanded ? 'rotate-180' : ''
                              }`}
                            />
                          </TableCell>
                        </TableRow>
                        {expanded ? (
                          <TableRow>
                            <TableCell colSpan={7} className="bg-slate-950/30 p-3">
                              <StyleUsageDetails style={style} />
                            </TableCell>
                          </TableRow>
                        ) : null}
                      </Fragment>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )
        ) : (
          <div className="space-y-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="text-sm font-medium text-slate-200">Usage over time</p>
                  <p className="text-xs text-slate-400">
                    Daily library prompt uses{recentDays.length > 0 ? ' (up to the last 90 days)' : ''}
                  </p>
                </div>
                <p className="text-xs text-slate-500">
                  First {formatDateTime(data.totals.first_used_at)} · Last{' '}
                  {formatDateTime(data.totals.last_used_at)}
                </p>
              </div>
              {recentDays.length === 0 ? (
                <p className="py-8 text-center text-sm text-slate-400">No usage history.</p>
              ) : (
                <>
                  <div className="flex h-36 items-end gap-1">
                    {chartDays.map((day) => (
                      <div
                        key={day.usage_date}
                        className="group relative flex h-full flex-1 items-end"
                        title={`${day.usage_date}: ${day.uses} use${day.uses === 1 ? '' : 's'}`}
                      >
                        <div
                          className="w-full rounded-t bg-gradient-to-t from-violet-600/60 to-fuchsia-400/90 transition-colors group-hover:from-violet-500 group-hover:to-fuchsia-300"
                          style={{
                            height:
                              day.uses === 0
                                ? '0%'
                                : `${Math.max(4, (day.uses / maxDailyUses) * 100)}%`,
                          }}
                        />
                      </div>
                    ))}
                  </div>
                  <div className="mt-2 flex justify-between text-[11px] text-slate-500">
                    <span>{firstRecentDay ? formatShortDate(firstRecentDay.usage_date) : ''}</span>
                    <span>{lastRecentDay ? formatShortDate(lastRecentDay.usage_date) : ''}</span>
                  </div>
                </>
              )}
            </div>

            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Date</TableHead>
                    <TableHead className="text-right">Prompt uses</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {[...recentDays].reverse().map((day) => (
                    <TableRow key={day.usage_date}>
                      <TableCell className="text-slate-300">{day.usage_date}</TableCell>
                      <TableCell className="text-right text-slate-200">{day.uses}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
