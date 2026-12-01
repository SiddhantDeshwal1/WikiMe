'use client';

import React, { useEffect, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { useAuthStore } from '@/stores/authStore';

interface AuthGuardProps {
  children: React.ReactNode;
}

const PUBLIC_ROUTES = ['/login', '/register', '/forgot-password'];

export function AuthGuard({ children }: AuthGuardProps) {
  const pathname = usePathname();
  const router = useRouter();
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const [mounted, setMounted] = useState(false);

  const isMockEnabled = process.env.NEXT_PUBLIC_ENABLE_MOCK_API === 'true';
  const isAuthRoute = PUBLIC_ROUTES.some((route) => pathname?.startsWith(route));

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!mounted) return;

    // In dev / mock mode, bypass authentication check
    if (isMockEnabled) return;

    // If not authenticated and attempting to view protected route, redirect to login
    if (!isAuthenticated && !isAuthRoute) {
      router.replace('/login');
    }
  }, [mounted, isAuthenticated, isAuthRoute, isMockEnabled, router]);

  // Prevent flash of protected content prior to initial client hydration
  if (!mounted) {
    return null;
  }

  // If mock mode is active, allow guest through
  if (isMockEnabled) {
    return <>{children}</>;
  }

  // If not authenticated and in protected route, don't show children while redirecting
  if (!isAuthenticated && !isAuthRoute) {
    return (
      <div className="flex h-screen w-screen items-center justify-center bg-black text-[#A6A6A6]">
        <div className="h-6 w-6 animate-spin rounded-full border-2 border-[#63A8F8] border-t-transparent" />
      </div>
    );
  }

  return <>{children}</>;
}

export default AuthGuard;
