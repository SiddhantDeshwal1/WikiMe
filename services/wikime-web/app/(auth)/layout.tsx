import type { Metadata } from 'next';
import Link from 'next/link';
import { ArrowLeft } from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';

export const metadata: Metadata = {
  title: 'Authentication — WikiMe',
  description: 'Sign in or create your WikiMe workspace account',
};

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen w-full bg-[var(--bg-page,#141415)] text-[var(--text-primary,#EDEDED)] flex flex-col p-4 sm:p-6 selection:bg-[var(--accent-soft,rgba(75,131,242,0.12))] selection:text-[var(--text-primary,#EDEDED)]">
      {/* Top navigation bar */}
      <header className="w-full max-w-5xl mx-auto flex items-center justify-between gap-4 py-2">
        <Link
          href="/"
          className="inline-flex items-center gap-2 rounded-lg px-2 py-2 -mx-2 -my-2 text-[var(--text-primary,#EDEDED)] opacity-90 hover:opacity-100 transition-opacity ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]"
          aria-label="WikiMe Home"
        >
          <WikiMeMark size={20} className="text-[var(--text-primary,#EDEDED)]" />
          <span className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">WikiMe</span>
        </Link>

        <Link
          href="/"
          className="inline-flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] hover:bg-[var(--bg-raised,#232325)] transition-[color,background-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]"
        >
          <ArrowLeft className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          <span>Home</span>
        </Link>
      </header>

      {/* Centered Isolated Auth Card Shell */}
      <main className="w-full max-w-md mx-auto flex-1 py-6 flex flex-col items-center justify-center">
        {children}
      </main>
    </div>
  );
}
