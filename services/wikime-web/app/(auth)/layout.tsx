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
    <div className="min-h-screen w-full bg-[var(--bg-page,#000000)] text-[var(--text-primary,#F4F4F6)] flex flex-col p-4 sm:p-6 selection:bg-[var(--accent-soft,rgba(59,130,246,0.14))] selection:text-[var(--text-primary,#F4F4F6)]">
      {/* Top navigation bar */}
      <header className="w-full max-w-5xl mx-auto flex items-center justify-between gap-4 py-1 sm:py-2">
        <Link
          href="/"
          className="inline-flex items-center gap-2.5 rounded-lg px-2 py-1.5 -mx-2 -my-1.5 text-[var(--text-primary,#F4F4F6)] opacity-90 hover:opacity-100 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
          aria-label="WikiMe Home"
        >
          <WikiMeMark size={20} className="text-[var(--text-primary,#F4F4F6)]" />
          <span className="text-sm font-medium text-[var(--text-primary,#F4F4F6)]">WikiMe</span>
        </Link>

        <Link
          href="/"
          className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary,#A1A1AA)] hover:text-[var(--text-primary,#F4F4F6)] hover:bg-[var(--bg-raised,#16161B)] transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
          <span>Home</span>
        </Link>
      </header>

      {/* Centered Isolated Auth Card Shell */}
      <main className="w-full max-w-md mx-auto flex-1 py-6 flex flex-col items-center justify-center z-10">
        {children}
      </main>
    </div>
  );
}
