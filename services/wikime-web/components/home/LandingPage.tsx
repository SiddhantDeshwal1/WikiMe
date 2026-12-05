'use client';

import React from 'react';
import Link from 'next/link';
import {
  ArrowRight,
  BookmarkPlus,
  CheckCircle2,
  FileSearch,
  GitCompare,
  Lock,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { useAuthStore } from '@/stores/authStore';

const WORKFLOW_STEPS = [
  {
    step: '01',
    title: 'Capture',
    badge: 'Preview stream',
    badgeTone: 'preview' as const,
    icon: BookmarkPlus,
    description:
      'Save URLs, manual notes, and raw transcripts from the web composer or share flow into one workspace timeline.',
    artifact: 'POST /api/v1/ingest · url | manual_note',
  },
  {
    step: '02',
    title: 'Organize',
    badge: 'Workflow UI live',
    badgeTone: 'live' as const,
    icon: GitCompare,
    description:
      'Inspect overlapping facts, resolve contradictions side by side, and rescue paywalled or blocked links in Triage.',
    artifact: 'CONFLICTS · SCRAPE_FAILED triage queue',
  },
  {
    step: '03',
    title: 'Recall',
    badge: 'Preview stream',
    badgeTone: 'preview' as const,
    icon: FileSearch,
    description:
      'Ask questions across your saved records and inspect grounded answers with traceable source citations.',
    artifact: 'CITATIONS · item_id + similarity + url',
  },
] as const;

const CAPABILITIES = [
  {
    title: 'PostgreSQL Auth, OTP & OAuth Linking',
    status: 'Live foundation',
    isLive: true,
    icon: ShieldCheck,
    summary:
      'Production-backed account registration and session management with HttpOnly refresh cookies, short-lived in-memory access tokens, 6-digit Resend email verification, and Google/GitHub account linking.',
    details: [
      'PostgreSQL user, workspace, and identity persistence',
      '6-digit OTP verification with resend cooldown & lockout protection',
      'Environment-gated Google and GitHub OAuth sign-in & linking',
    ],
  },
  {
    title: 'Dead-Scrape Triage & Conflict Resolution',
    status: 'UI live · Pipeline preview',
    isLive: true,
    icon: GitCompare,
    summary:
      'Instead of silently failing or overwriting older notes, WikiMe surfaces failed scrapes and conflicting knowledge records for explicit review.',
    details: [
      'Rescue blocked URLs by pasting clean text directly in Triage',
      'Compare existing vs. incoming records before merging or overwriting',
      'Backed by live UI workflows with simulated MVP queues',
    ],
  },
  {
    title: 'Source-Grounded Recall Workspace',
    status: 'MVP preview',
    isLive: false,
    icon: Sparkles,
    summary:
      'Conversational recall interface designed to return verifiable citations pointing back to the original link, note, or transcript.',
    details: [
      'Simulated multi-turn chat and streaming responses in MVP',
      'Inline citation cards with similarity score and source snippet',
      'Upcoming automated scraping, chunking, and vector retrieval',
    ],
  },
] as const;

export function LandingPage() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName);

  const accountChipLabel = workspaceName || email;

  return (
    <div className="min-h-screen w-full bg-[var(--bg-page,#000000)] text-[var(--text-primary,#F4F4F6)] flex flex-col selection:bg-[var(--accent-soft,rgba(59,130,246,0.14))] selection:text-[var(--text-primary,#F4F4F6)]">
      {/* Compact Sticky Header */}
      <header className="sticky top-0 z-30 w-full border-b border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-page,#000000)]/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3.5 sm:px-6">
          <div className="flex items-center gap-6 min-w-0">
            <Link
              href="/"
              className="inline-flex items-center gap-2.5 rounded-lg px-1.5 py-1 -mx-1.5 text-[var(--text-primary,#F4F4F6)] hover:opacity-90 transition-opacity duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
            >
              <WikiMeMark size={20} className="text-[var(--text-primary,#F4F4F6)]" />
              <span className="text-sm font-semibold tracking-[-0.01em]">WikiMe</span>
            </Link>

            <nav aria-label="Primary" className="hidden sm:flex items-center gap-5">
              <a
                href="#workflow"
                className="text-xs font-medium text-[var(--text-secondary,#A1A1AA)] hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
              >
                Workflow
              </a>
              <a
                href="#capabilities"
                className="text-xs font-medium text-[var(--text-secondary,#A1A1AA)] hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
              >
                Capabilities
              </a>
            </nav>
          </div>

          <div className="flex items-center gap-2.5 shrink-0">
            {isAuthenticated ? (
              <>
                {accountChipLabel && (
                  <span
                    className="hidden md:inline-flex items-center gap-2 rounded-full border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] px-3 py-1 text-xs text-[var(--text-secondary,#A1A1AA)] max-w-[220px] truncate"
                    title={accountChipLabel}
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0"
                      aria-hidden="true"
                    />
                    <span className="truncate">{accountChipLabel}</span>
                  </span>
                )}
                <Link
                  href="/chat"
                  className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-3.5 text-xs sm:text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#000000)]"
                >
                  <span>Open WikiMe</span>
                  <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                </Link>
              </>
            ) : (
              <>
                <Link
                  href="/login"
                  className="inline-flex h-9 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] hover:bg-[var(--bg-hover,#1F1F26)] hover:border-[var(--border-strong,rgba(255,255,255,0.16))] px-3.5 text-xs sm:text-sm font-medium text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
                >
                  Sign in
                </Link>
                <Link
                  href="/signup"
                  className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-3.5 text-xs sm:text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#000000)]"
                >
                  <span>Get started</span>
                  <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                </Link>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="flex-1">
        {/* Focused Hero + Preview */}
        <section className="mx-auto max-w-6xl px-4 pt-12 pb-14 sm:px-6 sm:pt-16 sm:pb-20">
          <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:items-center lg:gap-12">
            {/* Hero Copy */}
            <div className="lg:col-span-6 space-y-6">
              <div className="inline-flex items-center gap-2 rounded-full border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] px-3 py-1 text-xs text-[var(--text-secondary,#A1A1AA)]">
                <span
                  className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0"
                  aria-hidden="true"
                />
                <span>Personal knowledge &amp; verifiable recall index</span>
              </div>

              <h1 className="text-3xl font-semibold tracking-[-0.025em] text-[var(--text-primary,#F4F4F6)] sm:text-4xl lg:text-[42px] lg:leading-[1.12]">
                Save links, notes, and transcripts in one structured index
              </h1>

              <p className="max-w-xl text-sm leading-relaxed text-[var(--text-secondary,#A1A1AA)] sm:text-base">
                WikiMe gives technical readers a quiet, high-contrast archive where incoming links,
                manual notes, and meeting transcripts are checked for conflicts, rescued when
                scrapes fail, and recalled with source provenance.
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                {isAuthenticated ? (
                  <>
                    <Link
                      href="/chat"
                      className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-5 text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#000000)]"
                    >
                      <span>Open WikiMe</span>
                      <ArrowRight className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                    </Link>
                    <a
                      href="#workflow"
                      className="inline-flex h-11 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] hover:bg-[var(--bg-hover,#1F1F26)] hover:border-[var(--border-strong,rgba(255,255,255,0.16))] px-5 text-sm font-medium text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
                    >
                      View workflow
                    </a>
                  </>
                ) : (
                  <>
                    <Link
                      href="/signup"
                      className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-5 text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#000000)]"
                    >
                      <span>Get started</span>
                      <ArrowRight className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                    </Link>
                    <Link
                      href="/login"
                      className="inline-flex h-11 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] hover:bg-[var(--bg-hover,#1F1F26)] hover:border-[var(--border-strong,rgba(255,255,255,0.16))] px-5 text-sm font-medium text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
                    >
                      Sign in
                    </Link>
                  </>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 pt-2 text-xs text-[var(--text-muted,#7E7E88)]">
                <span className="inline-flex items-center gap-1.5">
                  <CheckCircle2
                    className="h-3.5 w-3.5 text-[var(--semantic-positive,#22C55E)]"
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>PostgreSQL accounts &amp; OTP verification live</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <Lock
                    className="h-3.5 w-3.5 text-[var(--accent,#3B82F6)]"
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Private workspace isolation</span>
                </span>
              </div>
            </div>

            {/* Compact Product Preview Card */}
            <div className="lg:col-span-6">
              <div
                aria-label="WikiMe Capture, Organize, and Recall preview"
                className="rounded-2xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] overflow-hidden"
              >
                {/* Preview Top Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-rail,#070709)] px-4 py-3">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className="h-2 w-2 rounded-full bg-[var(--accent,#3B82F6)] shrink-0"
                      aria-hidden="true"
                    />
                    <span className="font-mono text-[11px] font-medium text-[var(--text-secondary,#A1A1AA)] truncate">
                      MVP Preview — Simulated chat &amp; capture streams while real
                      account/OAuth/PostgreSQL auth is live
                    </span>
                  </div>
                </div>

                {/* Preview Body: Capture -> Organize -> Recall */}
                <div className="p-4 sm:p-5 space-y-3">
                  {/* Stage 1: Capture */}
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] p-3.5">
                    <div className="flex items-center justify-between gap-2 mb-1.5">
                      <span className="font-mono text-[11px] uppercase tracking-wider text-[var(--accent,#3B82F6)]">
                        01 · Capture
                      </span>
                      <span className="rounded-full border border-[var(--accent-border,rgba(59,130,246,0.34))] bg-[var(--accent-soft,rgba(59,130,246,0.14))] px-2 py-0.5 font-mono text-[10px] text-[var(--text-primary,#F4F4F6)]">
                        Simulated stream
                      </span>
                    </div>
                    <p className="text-xs font-medium text-[var(--text-primary,#F4F4F6)] truncate">
                      https://pgbouncer.github.io/features.html
                    </p>
                    <p className="mt-1 text-xs text-[var(--text-secondary,#A1A1AA)]">
                      Saved URL and manual architecture note queued for normalization.
                    </p>
                  </div>

                  {/* Stage 2: Organize */}
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] p-3.5">
                    <div className="flex items-center justify-between gap-2 mb-1.5">
                      <span className="font-mono text-[11px] uppercase tracking-wider text-[var(--semantic-positive,#22C55E)]">
                        02 · Organize
                      </span>
                      <span className="rounded-full border border-[var(--semantic-positive,#22C55E)]/30 bg-[var(--semantic-positive,#22C55E)]/10 px-2 py-0.5 font-mono text-[10px] text-[var(--semantic-positive,#22C55E)]">
                        Triage &amp; Conflicts UI
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="text-[var(--text-primary,#F4F4F6)]">
                        EXACT_OVERLAP detected (0.98)
                      </span>
                      <span className="font-mono text-[11px] text-[var(--text-muted,#7E7E88)]">
                        SYNTHESIZE_MERGE | OVERWRITE_OLD
                      </span>
                    </div>
                  </div>

                  {/* Stage 3: Recall */}
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] p-3.5">
                    <div className="flex items-center justify-between gap-2 mb-1.5">
                      <span className="font-mono text-[11px] uppercase tracking-wider text-[var(--accent,#3B82F6)]">
                        03 · Recall
                      </span>
                      <span className="font-mono text-[11px] text-[var(--text-muted,#7E7E88)]">
                        Source citation attached
                      </span>
                    </div>
                    <p className="text-xs text-[var(--text-secondary,#A1A1AA)] leading-relaxed">
                      &ldquo;Transaction pooling caps backend sockets while multiplexing thousands
                      of client sessions.&rdquo;
                    </p>
                    <div className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] px-2.5 py-1 font-mono text-[11px] text-[var(--text-secondary,#A1A1AA)]">
                      <span className="text-[var(--accent,#3B82F6)]">[1]</span>
                      <span>PostgreSQL Connection Pooling with PgBouncer</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Capture -> Organize -> Recall Walkthrough */}
        <section
          id="workflow"
          className="border-t border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-rail,#070709)]/60"
        >
          <div className="mx-auto max-w-6xl px-4 py-14 sm:px-6 sm:py-16">
            <div className="max-w-2xl mb-8">
              <p className="font-mono text-xs uppercase tracking-wider text-[var(--accent,#3B82F6)] mb-2">
                Workflow
              </p>
              <h2 className="text-2xl font-semibold tracking-[-0.02em] text-[var(--text-primary,#F4F4F6)] sm:text-[28px]">
                Capture, organize, and recall without silent data loss
              </h2>
              <p className="mt-2 text-sm text-[var(--text-secondary,#A1A1AA)] leading-relaxed">
                Every saved item moves through explicit checkpoints so you know what was indexed,
                what failed to scrape, and which record a recall answer came from.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              {WORKFLOW_STEPS.map((item) => {
                const Icon = item.icon;
                return (
                  <article
                    key={item.step}
                    className="rounded-2xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] p-5 flex flex-col justify-between gap-4"
                  >
                    <div>
                      <div className="flex items-center justify-between gap-3 mb-4">
                        <div className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] text-[var(--text-primary,#F4F4F6)]">
                          <Icon className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                        </div>
                        <span
                          className={
                            item.badgeTone === 'live'
                              ? 'inline-flex items-center gap-1.5 rounded-full border border-[var(--semantic-positive,#22C55E)]/30 bg-[var(--semantic-positive,#22C55E)]/10 px-2.5 py-0.5 text-[11px] font-medium text-[var(--semantic-positive,#22C55E)]'
                              : 'inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-border,rgba(59,130,246,0.34))] bg-[var(--accent-soft,rgba(59,130,246,0.14))] px-2.5 py-0.5 text-[11px] font-medium text-[var(--accent-ring,#60A5FA)]'
                          }
                        >
                          {item.badge}
                        </span>
                      </div>

                      <div className="flex items-baseline gap-2 mb-1.5">
                        <span className="font-mono text-xs text-[var(--text-muted,#7E7E88)]">
                          {item.step}
                        </span>
                        <h3 className="text-base font-semibold text-[var(--text-primary,#F4F4F6)]">
                          {item.title}
                        </h3>
                      </div>

                      <p className="text-sm text-[var(--text-secondary,#A1A1AA)] leading-relaxed">
                        {item.description}
                      </p>
                    </div>

                    <div className="border-t border-[var(--border-hairline,rgba(255,255,255,0.09))] pt-3 font-mono text-[11px] text-[var(--text-muted,#7E7E88)] truncate">
                      {item.artifact}
                    </div>
                  </article>
                );
              })}
            </div>
          </div>
        </section>

        {/* 3 Capability Sections: Live Foundation vs Preview Pipeline */}
        <section
          id="capabilities"
          className="border-t border-[var(--border-hairline,rgba(255,255,255,0.09))]"
        >
          <div className="mx-auto max-w-6xl px-4 py-14 sm:px-6 sm:py-16">
            <div className="max-w-2xl mb-8">
              <p className="font-mono text-xs uppercase tracking-wider text-[var(--semantic-positive,#22C55E)] mb-2">
                Capabilities
              </p>
              <h2 className="text-2xl font-semibold tracking-[-0.02em] text-[var(--text-primary,#F4F4F6)] sm:text-[28px]">
                Live account foundation, clear preview boundaries
              </h2>
              <p className="mt-2 text-sm text-[var(--text-secondary,#A1A1AA)] leading-relaxed">
                WikiMe ships real multi-tenant PostgreSQL authentication and verification today
                alongside simulated MVP ingestion and recall streams.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {CAPABILITIES.map((cap) => {
                const Icon = cap.icon;
                return (
                  <article
                    key={cap.title}
                    className="rounded-2xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] p-5 sm:p-6 flex flex-col gap-4"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] text-[var(--text-primary,#F4F4F6)]">
                        <Icon className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                      </div>
                      <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary,#A1A1AA)]">
                        <span
                          className={
                            cap.isLive
                              ? 'h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0'
                              : 'h-1.5 w-1.5 rounded-full bg-[var(--accent,#3B82F6)] shrink-0'
                          }
                          aria-hidden="true"
                        />
                        <span>{cap.status}</span>
                      </span>
                    </div>

                    <div className="space-y-2">
                      <h3 className="text-base font-semibold text-[var(--text-primary,#F4F4F6)]">
                        {cap.title}
                      </h3>
                      <p className="text-sm text-[var(--text-secondary,#A1A1AA)] leading-relaxed">
                        {cap.summary}
                      </p>
                    </div>

                    <ul className="mt-auto space-y-2 border-t border-[var(--border-hairline,rgba(255,255,255,0.09))] pt-4 text-xs text-[var(--text-secondary,#A1A1AA)]">
                      {cap.details.map((detail) => (
                        <li key={detail} className="flex items-start gap-2">
                          <span
                            className={
                              cap.isLive
                                ? 'mt-1.5 h-1 w-1 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0'
                                : 'mt-1.5 h-1 w-1 rounded-full bg-[var(--accent,#3B82F6)] shrink-0'
                            }
                            aria-hidden="true"
                          />
                          <span>{detail}</span>
                        </li>
                      ))}
                    </ul>
                  </article>
                );
              })}
            </div>
          </div>
        </section>

        {/* Final CTA */}
        <section className="border-t border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-rail,#070709)]/60">
          <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-14">
            <div className="rounded-2xl border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-card,#0D0D10)] p-6 sm:p-8 flex flex-col gap-6 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-1.5 max-w-xl">
                <h2 className="text-xl font-semibold tracking-[-0.015em] text-[var(--text-primary,#F4F4F6)] sm:text-2xl">
                  Ready to open your knowledge workspace?
                </h2>
                <p className="text-sm text-[var(--text-secondary,#A1A1AA)]">
                  Create a verified account with email OTP or sign in with an existing workspace
                  session.
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-3 shrink-0">
                {isAuthenticated ? (
                  <Link
                    href="/chat"
                    className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-5 text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#0D0D10)]"
                  >
                    <span>Open WikiMe</span>
                    <ArrowRight className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                  </Link>
                ) : (
                  <>
                    <Link
                      href="/signup"
                      className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[var(--accent,#3B82F6)] hover:bg-[var(--accent-hover,#2563EB)] px-5 text-sm font-medium text-[var(--accent-ink,#FFFFFF)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#0D0D10)]"
                    >
                      <span>Get started</span>
                      <ArrowRight className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                    </Link>
                    <Link
                      href="/login"
                      className="inline-flex h-11 items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] hover:bg-[var(--bg-hover,#1F1F26)] hover:border-[var(--border-strong,rgba(255,255,255,0.16))] px-5 text-sm font-medium text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
                    >
                      Sign in
                    </Link>
                  </>
                )}
              </div>
            </div>
          </div>
        </section>
      </main>

      {/* Compact Footer */}
      <footer className="border-t border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-page,#000000)]">
        <div className="mx-auto flex max-w-6xl flex-col gap-4 px-4 py-6 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <div className="flex items-center gap-2.5 text-xs text-[var(--text-muted,#7E7E88)]">
            <WikiMeMark size={16} className="text-[var(--text-secondary,#A1A1AA)]" />
            <span>WikiMe — External Knowledge Memory</span>
          </div>
          <div className="flex flex-wrap items-center gap-4 text-xs text-[var(--text-secondary,#A1A1AA)]">
            <a
              href="#workflow"
              className="hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] rounded-sm"
            >
              Workflow
            </a>
            <a
              href="#capabilities"
              className="hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] rounded-sm"
            >
              Capabilities
            </a>
            <Link
              href="/login"
              className="hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] rounded-sm"
            >
              Sign in
            </Link>
            <Link
              href="/signup"
              className="hover:text-[var(--text-primary,#F4F4F6)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)] rounded-sm"
            >
              Get started
            </Link>
          </div>
        </div>
      </footer>
    </div>
  );
}

export default LandingPage;
