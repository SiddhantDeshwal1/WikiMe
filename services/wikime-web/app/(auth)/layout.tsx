import type { Metadata } from 'next';
import { AuthDotBackground } from '@/components/auth/AuthDotBackground';
import { authInter } from '@/components/auth/fonts';

export const metadata: Metadata = {
  title: 'Authentication — WikiMe',
  description: 'Sign in or create your WikiMe workspace account',
};

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div
      className={`wm-auth ${authInter.variable} relative min-h-screen min-h-[100svh] w-full bg-black text-white flex flex-col items-center justify-center px-4 py-8 overflow-y-auto overflow-x-clip selection:bg-white/20 selection:text-white`}
    >
      <AuthDotBackground />
      <main className="relative z-10 w-full flex flex-col items-center justify-center my-auto">
        {children}
      </main>
    </div>
  );
}
