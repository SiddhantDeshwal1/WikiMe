import type { Metadata } from 'next';
import Link from 'next/link';
import { WikiMeMark } from '@/components/brand/WikiMeMark';

export const metadata: Metadata = {
  title: 'Authentication — WikiMe',
  description: 'Sign in to WikiMe',
};

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen w-full bg-[#141415] text-[#EDEDED] flex flex-col items-center justify-center relative p-4 sm:p-6 selection:bg-[#232325] selection:text-[#EDEDED]">
      {/* Top brand link */}
      <header className="absolute top-6 left-6 sm:top-8 sm:left-8 flex items-center">
        <Link
          href="/"
          className="flex items-center gap-2.5 rounded-lg px-2 py-1.5 -mx-2 -my-1.5 text-[#EDEDED] opacity-85 hover:opacity-100 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70"
          aria-label="WikiMe Home"
        >
          <WikiMeMark size={20} className="text-[#EDEDED]" />
          <span className="text-sm font-medium text-[#EDEDED]">WikiMe</span>
        </Link>
      </header>

      {/* Centered Isolated Auth Card Shell */}
      <main className="w-full max-w-md my-auto flex flex-col items-center justify-center z-10">
        {children}
      </main>
    </div>
  );
}
