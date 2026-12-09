'use client';

import React from 'react';
import Link from 'next/link';
import { ExternalLink } from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { useAuthStore } from '@/stores/authStore';

const WORKFLOW_STEPS = [
  {
    step: '01',
    title: 'Capture',
    status: 'Simulated stream',
    description:
      'Save URLs, manual notes, and raw transcripts from the composer into one workspace timeline',
    artifact: 'POST /api/v1/ingest · url | manual_note',
  },
  {
    step: '02',
    title: 'Organize',
    status: 'Workflow UI live',
    description:
      'Compare overlapping claims side by side before overwriting older facts, and rescue blocked links in Triage',
    artifact: 'Triage & Conflicts · Scrape-failed queue',
  },
  {
    step: '03',
    title: 'Recall',
    status: 'Simulated stream',
    description:
      'Ask questions across your saved records and inspect answers paired with traceable source citations',
    artifact: 'Citations · item_id + match + url',
  },
] as const;

const CAPABILITIES = [
  {
    title: 'PostgreSQL auth, OTP & OAuth linking',
    status: 'Live foundation',
    isLive: true,
    summary:
      'Account registration and session persistence run on PostgreSQL with HttpOnly refresh cookies and short-lived access tokens. Includes 6-digit email OTP verification with lockout protection plus environment-gated Google and GitHub OAuth linking.',
  },
  {
    title: 'Dead-scrape triage and conflict resolution',
    status: 'UI live · Pipeline preview',
    isLive: true,
    summary:
      'Failed scrapes and conflicting claims surface in explicit review queues instead of silently overwriting older notes. Rescue blocked URLs with pasted text or compare overlapping records side by side in the live Triage and Conflict UI.',
  },
  {
    title: 'Source-grounded recall workspace',
    status: 'MVP preview',
    isLive: false,
    summary:
      'Conversational recall presents answers alongside inline citation provenance cards with record IDs, match scores, and source links. Currently runs on a simulated MVP recall stream ahead of automated scraping and vector retrieval.',
  },
] as const;

const PRIMARY_CTA_CLASS =
  'inline-flex items-center justify-center rounded-lg bg-[var(--btn-primary-bg,#EDEDED)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] text-sm font-medium text-[var(--btn-primary-ink,#141415)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)]';

const SECONDARY_CTA_CLASS =
  'inline-flex items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] hover:bg-[var(--bg-hover,#2B2B2E)] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] text-sm font-medium text-[var(--text-primary,#EDEDED)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)]';

const QUIET_LINK_CLASS =
  'text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)]';

export function LandingPage() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName);

  const accountChipLabel = workspaceName || email;

  return (
    <div className="min-h-screen w-full bg-[var(--bg-page,#141415)] text-[var(--text-primary,#EDEDED)] flex flex-col selection:bg-[var(--accent-soft,rgba(75,131,242,0.12))] selection:text-[var(--text-primary,#EDEDED)]">
      {/* Sticky Header */}
      <header className="sticky top-0 z-30 w-full border-b border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-page,#141415)]">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-8 min-w-0">
            <Link
              href="/"
              className="inline-flex items-center gap-2 rounded-lg px-2 py-1 -mx-2 text-[var(--text-primary,#EDEDED)] hover:opacity-90 transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)]"
            >
              <WikiMeMark size={20} className="text-[var(--text-primary,#EDEDED)]" />
              <span className="text-sm font-medium">WikiMe</span>
            </Link>

            <nav aria-label="Primary" className="hidden sm:flex items-center gap-6">
              <a href="#workflow" className={`text-xs font-medium ${QUIET_LINK_CLASS}`}>
                Workflow
              </a>
              <a href="#capabilities" className={`text-xs font-medium ${QUIET_LINK_CLASS}`}>
                Capabilities
              </a>
            </nav>
          </div>

          <div className="flex items-center gap-4 shrink-0">
            {isAuthenticated ? (
              <>
                {accountChipLabel && (
                  <span
                    className="hidden md:inline-flex items-center gap-2 text-xs text-[var(--text-secondary,#A1A1A6)] max-w-[220px] truncate"
                    title={accountChipLabel}
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0"
                      aria-hidden="true"
                    />
                    <span className="truncate">{accountChipLabel}</span>
                  </span>
                )}
                <Link href="/chat" className={`${PRIMARY_CTA_CLASS} h-9 px-4`}>
                  Open WikiMe
                </Link>
              </>
            ) : (
              <>
                <Link
                  href="/login"
                  className={`inline-flex h-9 items-center justify-center px-2 text-sm font-medium ${QUIET_LINK_CLASS}`}
                >
                  Sign in
                </Link>
                <Link href="/signup" className={`${PRIMARY_CTA_CLASS} h-9 px-4`}>
                  Get started
                </Link>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="flex-1">
        {/* Hero + Workspace Preview */}
        <section className="mx-auto max-w-6xl px-4 pt-20 pb-16 sm:px-6 sm:pt-24 sm:pb-24">
          <div className="grid grid-cols-1 gap-12 lg:grid-cols-12 lg:items-center lg:gap-12">
            {/* Left Column: Hero Copy */}
            <div className="lg:col-span-5 space-y-6">
              <h1 className="text-4xl font-medium tracking-[-0.025em] leading-[1.06] text-[var(--text-primary,#EDEDED)] lg:text-[48px]">
                Save links, notes, and transcripts in one structured index
              </h1>

              <p className="max-w-xl text-lg leading-[1.5] text-[var(--text-secondary,#A1A1A6)]">
                Capture URLs and notes, resolve conflicting facts before they overwrite older ones,
                and recall answers with source citations
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-2">
                {isAuthenticated ? (
                  <>
                    <Link href="/chat" className={`${PRIMARY_CTA_CLASS} h-11 px-5`}>
                      Open WikiMe
                    </Link>
                    <a href="#workflow" className={`${SECONDARY_CTA_CLASS} h-11 px-5`}>
                      View workflow
                    </a>
                  </>
                ) : (
                  <>
                    <Link href="/signup" className={`${PRIMARY_CTA_CLASS} h-11 px-5`}>
                      Get started
                    </Link>
                    <Link href="/login" className={`${SECONDARY_CTA_CLASS} h-11 px-5`}>
                      Sign in
                    </Link>
                  </>
                )}
              </div>
            </div>

            {/* Right Column: Workspace Preview Window */}
            <div className="lg:col-span-7">
              <div
                aria-label="WikiMe workspace recall preview"
                className="rounded-2xl border border-[var(--border-strong,rgba(237,237,237,0.14))] bg-[var(--bg-card,#19191B)] overflow-hidden"
              >
                {/* Window Top Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-rail,#0F0F10)] px-4 py-3">
                  <div className="flex items-center gap-2">
                    <span
                      className="h-2 w-2 rounded-full bg-[var(--accent,#4B83F2)] shrink-0"
                      aria-hidden="true"
                    />
                    <span className="text-xs font-medium text-[var(--text-primary,#EDEDED)]">
                      WikiMe · Personal index
                    </span>
                  </div>
                  <span className="font-mono text-xs text-[var(--text-muted,#85858B)]">
                    MVP preview · simulated recall
                  </span>
                </div>

                {/* Window Body */}
                <div className="p-6 space-y-4">
                  {/* Recalled Question */}
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-4 py-3">
                    <p className="text-sm text-[var(--text-primary,#EDEDED)]">
                      How should PgBouncer handle microservice connections?
                    </p>
                  </div>

                  {/* Assistant Synthesis */}
                  <p className="text-sm leading-relaxed text-[var(--text-primary,#EDEDED)]">
                    Transaction pooling multiplexes client sessions over a fixed server socket pool,
                    avoiding per-request connection overhead.
                  </p>

                  {/* Signature Citation Provenance Card */}
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] border-l-2 border-l-[var(--accent,#4B83F2)] bg-[var(--bg-raised,#232325)] p-4 space-y-2">
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-mono text-xs text-[var(--text-muted,#85858B)] tabular-nums">
                        MEM-0142
                      </span>
                      <span className="font-mono text-xs text-[var(--accent-ring,#7CA6F8)] tabular-nums">
                        94% match
                      </span>
                    </div>
                    <p className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">
                      PostgreSQL Connection Pooling with PgBouncer
                    </p>
                    <div className="flex items-center gap-2 text-[var(--text-muted,#85858B)] min-w-0">
                      <ExternalLink
                        className="h-4 w-4 shrink-0"
                        strokeWidth={1.5}
                        aria-hidden="true"
                      />
                      <span className="font-mono text-xs break-all sm:break-normal">
                        pgbouncer.github.io/features.html
                      </span>
                    </div>
                  </div>

                  {/* Pipeline Status Strip */}
                  <div className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] pt-4 flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-[var(--text-muted,#85858B)] tabular-nums">
                    <span>Capture: URL queued</span>
                    <span aria-hidden="true">·</span>
                    <span>Conflict check: 1 overlap reviewed</span>
                    <span aria-hidden="true">·</span>
                    <span>Recall: 1 verified source</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Workflow Section */}
        <section
          id="workflow"
          className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-rail,#0F0F10)]"
        >
          <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-20">
            <div className="max-w-2xl mb-10 space-y-3">
              <p className="font-mono text-xs text-[var(--text-muted,#85858B)]">Workflow</p>
              <h2 className="text-2xl font-medium tracking-[-0.02em] leading-[1.2] text-[var(--text-primary,#EDEDED)] sm:text-[28px]">
                Capture, organize, and recall without silent data loss
              </h2>
              <p className="text-sm leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                Every saved record moves through explicit checkpoints so you know what was indexed,
                what failed to scrape, and which source a recall answer came from
              </p>
            </div>

            <div className="rounded-2xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-card,#19191B)] grid grid-cols-1 md:grid-cols-3 divide-y md:divide-y-0 md:divide-x divide-[var(--border-hairline,rgba(237,237,237,0.08))]">
              {WORKFLOW_STEPS.map((item) => (
                <article
                  key={item.step}
                  className="p-6 flex flex-col justify-between gap-6 min-w-0"
                >
                  <div>
                    <div className="flex items-center justify-between gap-3 mb-4">
                      <span className="font-mono text-xs text-[var(--text-muted,#85858B)] tabular-nums">
                        {item.step}
                      </span>
                      <span className="text-xs text-[var(--text-muted,#85858B)]">
                        {item.status}
                      </span>
                    </div>

                    <h3 className="text-base font-medium text-[var(--text-primary,#EDEDED)] mb-2">
                      {item.title}
                    </h3>
                    <p className="text-sm leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                      {item.description}
                    </p>
                  </div>

                  <div className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] pt-4 font-mono text-xs text-[var(--text-muted,#85858B)] break-words">
                    {item.artifact}
                  </div>
                </article>
              ))}
            </div>
          </div>
        </section>

        {/* Capabilities Section */}
        <section
          id="capabilities"
          className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-page,#141415)]"
        >
          <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-20">
            <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:gap-12">
              <div className="lg:col-span-4 space-y-3">
                <p className="font-mono text-xs text-[var(--text-muted,#85858B)]">Capabilities</p>
                <h2 className="text-2xl font-medium tracking-[-0.02em] leading-[1.2] text-[var(--text-primary,#EDEDED)] sm:text-[28px]">
                  Live account foundation, clear preview boundaries
                </h2>
                <p className="text-sm leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                  WikiMe ships PostgreSQL accounts, email OTP verification, and OAuth linking today.
                  Ingestion queues and recall run as simulated MVP streams alongside the live Triage
                  and Conflict UI.
                </p>
              </div>

              <div className="lg:col-span-8">
                <div className="rounded-2xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-card,#19191B)] divide-y divide-[var(--border-hairline,rgba(237,237,237,0.08))]">
                  {CAPABILITIES.map((cap) => (
                    <article key={cap.title} className="p-6 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <h3 className="text-base font-medium text-[var(--text-primary,#EDEDED)]">
                          {cap.title}
                        </h3>
                        <span className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary,#A1A1A6)]">
                          <span
                            className={
                              cap.isLive
                                ? 'h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0'
                                : 'h-1.5 w-1.5 rounded-full bg-[var(--accent,#4B83F2)] shrink-0'
                            }
                            aria-hidden="true"
                          />
                          <span>{cap.status}</span>
                        </span>
                      </div>
                      <p className="text-sm leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                        {cap.summary}
                      </p>
                    </article>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Closing CTA */}
        <section className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-rail,#0F0F10)]">
          <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-20">
            <div className="rounded-2xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-card,#19191B)] p-6 sm:p-8 flex flex-col gap-6 md:flex-row md:items-center md:justify-between">
              <div className="space-y-2 max-w-xl">
                <h2 className="text-xl font-medium tracking-[-0.015em] leading-[1.2] text-[var(--text-primary,#EDEDED)] sm:text-2xl">
                  Keep your links and notes searchable with citations
                </h2>
                <p className="text-sm text-[var(--text-secondary,#A1A1A6)]">
                  Create a verified workspace with email OTP or sign in to an existing session
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-3 shrink-0">
                {isAuthenticated ? (
                  <>
                    <Link href="/chat" className={`${PRIMARY_CTA_CLASS} h-11 px-5`}>
                      Open WikiMe
                    </Link>
                    <a href="#workflow" className={`${SECONDARY_CTA_CLASS} h-11 px-5`}>
                      View workflow
                    </a>
                  </>
                ) : (
                  <>
                    <Link href="/signup" className={`${PRIMARY_CTA_CLASS} h-11 px-5`}>
                      Get started
                    </Link>
                    <Link href="/login" className={`${SECONDARY_CTA_CLASS} h-11 px-5`}>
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
      <footer className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-page,#141415)]">
        <div className="mx-auto flex max-w-6xl flex-col gap-4 px-4 py-6 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <div className="flex items-center gap-2 text-xs text-[var(--text-muted,#85858B)]">
            <WikiMeMark size={16} className="text-[var(--text-secondary,#A1A1A6)]" />
            <span>WikiMe · External knowledge memory</span>
          </div>
          <div className="flex flex-wrap items-center gap-6 text-xs text-[var(--text-secondary,#A1A1A6)]">
            <a href="#workflow" className={QUIET_LINK_CLASS}>
              Workflow
            </a>
            <a href="#capabilities" className={QUIET_LINK_CLASS}>
              Capabilities
            </a>
            {isAuthenticated ? (
              <Link href="/chat" className={QUIET_LINK_CLASS}>
                Open WikiMe
              </Link>
            ) : (
              <>
                <Link href="/login" className={QUIET_LINK_CLASS}>
                  Sign in
                </Link>
                <Link href="/signup" className={QUIET_LINK_CLASS}>
                  Get started
                </Link>
              </>
            )}
          </div>
        </div>
      </footer>
    </div>
  );
}

export default LandingPage;
