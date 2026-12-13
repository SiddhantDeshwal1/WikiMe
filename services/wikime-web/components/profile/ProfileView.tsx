'use client';

import React, { useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import {
  AlertCircle,
  CalendarDays,
  Folder,
  Loader2,
  RefreshCw,
  Settings,
  Sparkles,
  X,
} from 'lucide-react';
import { fetchTokenUsage } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';
import { cn } from '@/lib/utils';
import { ActivityHeatmap, type ActivityDay } from '@/components/ui/activity-heatmap';

export interface TokenUsageDayDTO {
  date: string;
  count: number;
  prompt_tokens: number;
  completion_tokens: number;
  request_count: number;
}

export interface TokenUsageResponseDTO {
  period_days: number;
  start_date: string;
  end_date: string;
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_requests: number;
  active_days: number;
  today_tokens: number;
  last_30_days_tokens: number;
  days: TokenUsageDayDTO[];
}

type PeriodDays = 90 | 180 | 365;

const PERIOD_OPTIONS: ReadonlyArray<{ days: PeriodDays; shortLabel: string; longLabel: string }> = [
  { days: 90, shortLabel: '90d', longLabel: 'Last 90 days' },
  { days: 180, shortLabel: '6m', longLabel: 'Last 6 months' },
  { days: 365, shortLabel: '1y', longLabel: 'Last 12 months' },
];

function computeInitials(displayName?: string | null, email?: string | null): string {
  const name = displayName?.trim();
  if (name) {
    const parts = name.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) {
      return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
    }
    return parts[0].slice(0, 2).toUpperCase();
  }

  const trimmedEmail = email?.trim();
  if (trimmedEmail) {
    const localPart = trimmedEmail.split('@')[0] || '';
    const segments = localPart.split(/[._-]+/).filter(Boolean);
    if (segments.length >= 2) {
      return `${segments[0][0]}${segments[1][0]}`.toUpperCase();
    }
    if (segments.length === 1) {
      return segments[0].slice(0, 2).toUpperCase();
    }
  }

  return 'WM';
}

function formatIsoDateLabel(isoDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!match) return isoDate;
  const dt = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(dt);
}

export function ProfileView() {
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const role = useAuthStore((s) => s.role);

  const [periodDays, setPeriodDays] = useState<PeriodDays>(365);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);

  const usageQuery = useQuery<TokenUsageResponseDTO>({
    queryKey: ['token-usage', workspaceId, periodDays],
    queryFn: ({ signal }) => fetchTokenUsage(periodDays, signal),
  });

  const initials = computeInitials(displayName, email);
  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';
  const periodOption = PERIOD_OPTIONS.find((opt) => opt.days === periodDays) ?? PERIOD_OPTIONS[2];

  const data = usageQuery.data;

  const periodLabel = useMemo(() => {
    if (data?.start_date && data?.end_date) {
      return `${periodOption.longLabel} (${data.start_date} – ${data.end_date})`;
    }
    return periodOption.longLabel;
  }, [data?.end_date, data?.start_date, periodOption.longLabel]);

  const selectedDayDetail = useMemo<TokenUsageDayDTO | null>(() => {
    if (!selectedDate || !data?.days) return null;
    const match = data.days.find((d) => d.date === selectedDate);
    if (match) return match;
    return {
      date: selectedDate,
      count: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      request_count: 0,
    };
  }, [data?.days, selectedDate]);

  const heatmapDays = useMemo<ActivityDay[]>(() => data?.days ?? [], [data?.days]);

  const rangeButtons = (
    <div
      role="group"
      aria-label="Token usage date range"
      className="inline-flex items-center rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] p-0.5"
    >
      {PERIOD_OPTIONS.map((option) => {
        const active = periodDays === option.days;
        return (
          <button
            key={option.days}
            type="button"
            aria-pressed={active}
            onClick={() => {
              setPeriodDays(option.days);
              setSelectedDate(null);
            }}
            className={cn(
              'px-2.5 py-1 text-xs font-medium rounded-md cursor-pointer transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              active
                ? 'bg-[var(--bg-card)] text-[var(--text-primary)] border border-[var(--border-strong)]'
                : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]',
            )}
          >
            {option.shortLabel}
          </button>
        );
      })}
    </div>
  );

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6 lg:px-8 space-y-6">
      {/* Identity Header */}
      <section
        aria-label="Account profile"
        className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5"
      >
        <div className="flex items-center gap-4 min-w-0">
          <div
            aria-hidden="true"
            className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-[var(--border-strong)] bg-[var(--bg-raised)] text-sm font-semibold text-[var(--text-primary)] select-none"
          >
            {initials}
          </div>
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-lg font-semibold tracking-tight text-[var(--text-primary)] truncate">
                {primaryLabel}
              </h1>
              <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-0.5 text-xs font-medium text-[var(--text-secondary)]">
                <Folder
                  className="h-3 w-3 text-[var(--text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span>{workspaceName}</span>
                {role ? <span className="text-[var(--text-muted)]">· {role}</span> : null}
              </span>
            </div>
            {email?.trim() ? (
              <p className="text-sm text-[var(--text-secondary)] truncate">{email.trim()}</p>
            ) : null}
          </div>
        </div>

        <Link
          href="/settings"
          className="inline-flex items-center justify-center gap-2 self-start sm:self-auto rounded-lg border border-[var(--border-strong)] bg-[var(--bg-raised)] px-3.5 py-2 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <Settings
            className="h-3.5 w-3.5 text-[var(--text-muted)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>Open settings</span>
        </Link>
      </section>

      {/* Summary Stat Cards */}
      <section aria-label="Token usage summary" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
          <p className="text-xs font-medium text-[var(--text-muted)]">Today</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
            {usageQuery.isLoading ? '—' : (data?.today_tokens ?? 0).toLocaleString()}
          </p>
          <p className="mt-0.5 text-xs text-[var(--text-secondary)]">tokens used today</p>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
          <p className="text-xs font-medium text-[var(--text-muted)]">Last 30 days</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
            {usageQuery.isLoading ? '—' : (data?.last_30_days_tokens ?? 0).toLocaleString()}
          </p>
          <p className="mt-0.5 text-xs text-[var(--text-secondary)]">rolling 30d total</p>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
          <p className="text-xs font-medium text-[var(--text-muted)]">Total in range</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
            {usageQuery.isLoading ? '—' : (data?.total_tokens ?? 0).toLocaleString()}
          </p>
          <p className="mt-0.5 text-xs text-[var(--text-secondary)] tabular-nums">
            {usageQuery.isLoading
              ? 'loading requests'
              : `${(data?.total_requests ?? 0).toLocaleString()} requests`}
          </p>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
          <p className="text-xs font-medium text-[var(--text-muted)]">Active days</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
            {usageQuery.isLoading ? '—' : (data?.active_days ?? 0).toLocaleString()}
          </p>
          <p className="mt-0.5 text-xs text-[var(--text-secondary)] tabular-nums">
            of {data?.period_days ?? periodDays} days
          </p>
        </div>
      </section>

      {/* Main Heatmap Card */}
      <section
        aria-label="Daily AI chat token usage"
        className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 space-y-5"
      >
        {usageQuery.isLoading ? (
          <div className="space-y-4" aria-busy="true" aria-label="Loading token usage calendar">
            <div className="flex items-center justify-between gap-4">
              <div className="flex items-center gap-2 text-sm text-[var(--text-secondary)]">
                <Loader2
                  className="h-4 w-4 animate-spin motion-reduce:animate-none text-[var(--text-muted)]"
                  aria-hidden="true"
                />
                <span>Loading token usage history…</span>
              </div>
              {rangeButtons}
            </div>
            <div className="h-32 w-full rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] animate-pulse motion-reduce:animate-none" />
          </div>
        ) : usageQuery.isError ? (
          <div
            role="alert"
            className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-[var(--semantic-negative-border)] bg-[var(--semantic-negative-soft)] p-4 text-sm text-[var(--semantic-negative-text)]"
          >
            <div className="flex items-start gap-2.5">
              <AlertCircle
                className="mt-0.5 h-4 w-4 shrink-0"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <div>
                <p className="font-medium">Unable to load token usage</p>
                <p className="text-xs opacity-90">
                  {usageQuery.error instanceof Error
                    ? usageQuery.error.message
                    : 'Please try again in a moment.'}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => {
                void usageQuery.refetch();
              }}
              className="inline-flex items-center gap-1.5 self-start sm:self-auto rounded-lg border border-[var(--semantic-negative-border)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-raised)] cursor-pointer transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
              <span>Retry</span>
            </button>
          </div>
        ) : (
          <ActivityHeatmap
            days={heatmapDays}
            label="AI chat tokens spent"
            period={periodLabel}
            unit={{ one: 'token', other: 'tokens' }}
            selectedDate={selectedDate}
            onSelectDate={setSelectedDate}
            actions={rangeButtons}
          />
        )}

        {/* Selected Day Detail Strip */}
        <div className="border-t border-[var(--border-hairline)] pt-4">
          {selectedDayDetail ? (
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-4 py-3">
              <div className="flex items-center gap-2.5">
                <CalendarDays
                  className="h-4 w-4 shrink-0 text-[#39d353]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <div>
                  <p className="text-xs font-medium text-[var(--text-primary)]">
                    {formatIsoDateLabel(selectedDayDetail.date)}
                  </p>
                  <p className="text-[11px] text-[var(--text-muted)] font-mono">
                    {selectedDayDetail.date}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs tabular-nums">
                <div>
                  <span className="text-[var(--text-muted)]">Total: </span>
                  <span className="font-semibold text-[var(--text-primary)]">
                    {selectedDayDetail.count.toLocaleString()}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--text-muted)]">Prompt: </span>
                  <span className="font-medium text-[var(--text-secondary)]">
                    {selectedDayDetail.prompt_tokens.toLocaleString()}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--text-muted)]">Completion: </span>
                  <span className="font-medium text-[var(--text-secondary)]">
                    {selectedDayDetail.completion_tokens.toLocaleString()}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--text-muted)]">Requests: </span>
                  <span className="font-medium text-[var(--text-secondary)]">
                    {selectedDayDetail.request_count.toLocaleString()}
                  </span>
                </div>
                <button
                  type="button"
                  aria-label="Clear selected day"
                  onClick={() => setSelectedDate(null)}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                >
                  <X className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
                  <span>Clear</span>
                </button>
              </div>
            </div>
          ) : (
            <p className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
              <Sparkles className="h-3.5 w-3.5 shrink-0" strokeWidth={1.5} aria-hidden="true" />
              <span>
                Select a day on the calendar to inspect total, prompt, completion tokens, and
                request counts.
              </span>
            </p>
          )}
        </div>
      </section>
    </div>
  );
}

export default ProfileView;
