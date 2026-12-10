'use client';

import React from 'react';
import Link from 'next/link';
import { CheckCircle2, FileText, GitMerge, Search } from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { useAuthStore } from '@/stores/authStore';

const WORKFLOW_STEPS = [
  {
    step: '01',
    title: 'Capture',
    status: 'Upload mode & /upload',
    description:
      'Upload .txt, .md, .pdf, and .docx documents or paste notes directly from the composer into your workspace queue.',
    artifact: 'POST /api/v1/ingest · .txt .md .pdf .docx',
  },
  {
    step: '02',
    title: 'Organize',
    status: 'Human-in-the-loop review',
    description:
      'Edit extracted titles and summaries before indexing, and resolve overlapping or conflicting memories side by side.',
    artifact: 'KEEP_BOTH · REPLACE_EXISTING · MERGE · DISCARD_NEW',
  },
  {
    step: '03',
    title: 'Recall',
    status: 'Hybrid RAG + citations',
    description:
      'Stream grounded answers with verifiable source snippets, page numbers, and an honest fallback when nothing matches.',
    artifact: 'POST /api/v1/chat · "Nothing found in your saved knowledge."',
  },
] as const;

const CAPABILITIES = [
  {
    title: 'Multi-format upload & extraction pipeline',
    status: 'Live pipeline',
    isLive: true,
    summary:
      'Ingest .txt, .md, .pdf, and .docx files or pasted notes via Upload mode or /upload. Drafts progress visibly from QUEUED through extraction and analysis into AWAITING_REVIEW, with failed jobs recoverable in Triage.',
  },
  {
    title: 'Human-in-the-loop summary & conflict review',
    status: 'Live review',
    isLive: true,
    summary:
      'Review and edit extracted titles and summaries before confirming to your vector index. High-similarity overlaps and factual contradictions surface explicitly for Keep Both, Replace Existing, Merge, or Discard New.',
  },
  {
    title: 'Hybrid RAG recall & honest fallback',
    status: 'Live SSE recall',
    isLive: true,
    summary:
      'Authenticated SSE chat streams answers grounded in your workspace knowledge with numeric citation scores, page numbers, and authenticated file downloads. Unanswered queries return "Nothing found in your saved knowledge." instead of guessing.',
  },
  {
    title: 'PostgreSQL auth, OTP & OAuth linking',
    status: 'Live foundation',
    isLive: true,
    summary:
      'Account registration and session persistence run on PostgreSQL with HttpOnly refresh cookies, in-memory access tokens, email OTP verification, and optional OAuth account linking.',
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
        {/* Hero + Knowledge Loop Overview */}
        <section className="mx-auto max-w-6xl px-4 pt-20 pb-16 sm:px-6 sm:pt-24 sm:pb-24">
          <div className="grid grid-cols-1 gap-12 lg:grid-cols-12 lg:items-center lg:gap-12">
            {/* Left Column: Hero Copy */}
            <div className="lg:col-span-5 space-y-6">
              <h1 className="text-4xl font-medium tracking-[-0.025em] leading-[1.06] text-[var(--text-primary,#EDEDED)] lg:text-[48px]">
                Save documents, notes, and transcripts in one structured index
              </h1>

              <p className="max-w-xl text-lg leading-[1.5] text-[var(--text-secondary,#A1A1A6)]">
                Upload .txt, .md, .pdf, and .docx files, review extracted summaries and conflicts
                before indexing, and recall grounded answers with verifiable citations.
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

            {/* Right Column: Knowledge Loop Architecture Preview */}
            <div className="lg:col-span-7">
              <div
                aria-label="WikiMe workspace knowledge loop"
                className="rounded-2xl border border-[var(--border-strong,rgba(237,237,237,0.14))] bg-[var(--bg-card,#19191B)] overflow-hidden"
              >
                {/* Window Top Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-rail,#0F0F10)] px-4 py-3">
                  <div className="flex items-center gap-2">
                    <span
                      className="h-2 w-2 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0"
                      aria-hidden="true"
                    />
                    <span className="text-xs font-medium text-[var(--text-primary,#EDEDED)]">
                      WikiMe · Personal knowledge loop
                    </span>
                  </div>
                  <span className="font-mono text-xs text-[var(--text-muted,#85858B)]">
                    Upload · Review · Hybrid RAG
                  </span>
                </div>

                {/* Window Body */}
                <div className="p-6 space-y-4">
                  <div className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-4 flex items-start gap-3">
                    <FileText
                      className="h-4 w-4 text-[var(--accent-ring,#7CA6F8)] shrink-0 mt-0.5"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <div className="space-y-1 min-w-0">
                      <p className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">
                        Upload mode &amp; /upload
                      </p>
                      <p className="text-xs leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                        Accepts .txt, .md, .pdf, and .docx documents or pasted notes with live
                        extraction progress.
                      </p>
                    </div>
                  </div>

                  <div className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-4 flex items-start gap-3">
                    <GitMerge
                      className="h-4 w-4 text-[var(--accent-ring,#7CA6F8)] shrink-0 mt-0.5"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <div className="space-y-1 min-w-0">
                      <p className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">
                        Human-in-the-loop summary &amp; conflict review
                      </p>
                      <p className="text-xs leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                        Edit extracted title and summary before confirming, and resolve overlapping
                        claims explicitly.
                      </p>
                    </div>
                  </div>

                  <div className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] border-l-2 border-l-[var(--accent,#4B83F2)] bg-[var(--bg-raised,#232325)] p-4 flex items-start gap-3">
                    <Search
                      className="h-4 w-4 text-[var(--semantic-positive,#4CC38A)] shrink-0 mt-0.5"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <div className="space-y-1 min-w-0">
                      <p className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">
                        Grounded recall with verifiable citations
                      </p>
                      <p className="text-xs leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                        Answers cite saved filenames, snippets, and page numbers—or return
                        &ldquo;Nothing found in your saved knowledge.&rdquo; when ungrounded.
                      </p>
                    </div>
                  </div>

                  {/* Pipeline Guarantee Strip */}
                  <div className="border-t border-[var(--border-hairline,rgba(237,237,237,0.08))] pt-4 flex flex-wrap items-center gap-2 font-mono text-xs text-[var(--text-muted,#85858B)]">
                    <CheckCircle2
                      className="h-3.5 w-3.5 text-[var(--semantic-positive,#4CC38A)] shrink-0"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <span>Workspace-isolated storage · Zero fabricated answers</span>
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
                Every saved record moves through explicit review checkpoints so you know what was
                indexed, what requires conflict resolution, and which source each answer came from.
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
                  Verified ingestion, review, and grounded RAG
                </h2>
                <p className="text-sm leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                  WikiMe combines PostgreSQL workspace isolation, human-reviewed document ingestion,
                  conflict reconciliation, and hybrid vector + lexical retrieval.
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
                  Keep your documents and notes searchable with citations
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
