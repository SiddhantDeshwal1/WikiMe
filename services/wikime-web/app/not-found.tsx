import Link from 'next/link';

export default function NotFound() {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-[var(--bg-page)] text-[var(--text-primary)] p-6">
      <p className="font-mono text-xs text-[var(--text-muted)] tabular-nums mb-2">404</p>
      <h1 className="text-[28px] leading-[1.15] font-medium text-[var(--text-primary)] mb-2">
        Page not found
      </h1>
      <p className="text-sm text-[var(--text-secondary)] mb-6">
        The requested index route does not exist
      </p>
      <Link
        href="/"
        className="h-9 px-4 inline-flex items-center rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)] transition-[background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
      >
        Return home
      </Link>
    </div>
  );
}
