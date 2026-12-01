import type { Metadata } from 'next';
import Link from 'next/link';
import { Brain } from 'lucide-react';

export const metadata: Metadata = {
  title: 'Authentication — WikiMe',
  description: 'Monochromatic dark authentication for WikiMe second brain',
};

export default function AuthLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <div className="min-h-screen w-full bg-[#000000] text-[#EDEDED] flex flex-col items-center justify-center relative p-4 sm:p-6 selection:bg-[#222222] selection:text-[#EDEDED]">
      {/* Subtle top logo */}
      <header className="absolute top-8 left-8 flex items-center">
        <Link
          href="/"
          className="flex items-center gap-2.5 rounded-lg opacity-80 hover:opacity-100 transition-opacity focus:outline-none focus-visible:ring-1 focus-visible:ring-[#444444]"
          aria-label="WikiMe Home"
        >
          <div className="w-8 h-8 rounded-lg bg-[#0D0D0D] border border-[#1A1A1A] flex items-center justify-center text-[#EDEDED] shadow-sm">
            <Brain className="w-4 h-4 text-[#EDEDED]" />
          </div>
          <span className="text-sm font-semibold tracking-tight text-[#EDEDED]">
            WikiMe
          </span>
        </Link>
      </header>

      {/* Centered Isolated Auth Card Shell */}
      <main className="w-full max-w-md my-auto flex flex-col items-center justify-center z-10">
        {children}
      </main>
    </div>
  );
}
