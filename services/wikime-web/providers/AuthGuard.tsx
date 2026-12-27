'use client';

import React, { useEffect, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { clearWorkspaceAndSessionCaches, refreshSession } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';

interface AuthGuardProps {
  children: React.ReactNode;
}

const PUBLIC_ROUTES = ['/'];
const GUEST_ONLY_AUTH_ROUTES = ['/login', '/signup'];
const CALLBACK_ROUTES = ['/auth/callback'];

function AuthLoadingState() {
  return (
    <div className="flex h-screen w-screen items-center justify-center bg-[var(--bg-page,#141415)] text-[var(--text-muted,#85858B)]">
      <div
        className="h-5 w-5 animate-spin rounded-full border-2 border-[var(--border-strong,rgba(237,237,237,0.14))] border-t-[var(--accent-ring,#7CA6F8)]"
        role="status"
        aria-label="Checking session"
      />
    </div>
  );
}

function DashboardShellSkeleton() {
  return (
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-black text-[var(--gx-text,#EDEDED)]">
      {/* Desktop 64px rail skeleton */}
      <div
        aria-hidden="true"
        className="hidden md:flex w-16 shrink-0 h-full flex-col items-center border-r border-[var(--border)] bg-black"
      >
        <div className="h-14 pt-4 flex items-center justify-center shrink-0">
          <div className="h-7 w-7 rounded-lg bg-white/[0.05]" />
        </div>
        <div className="mt-3 flex flex-col items-center gap-2">
          <div className="h-9 w-9 rounded-xl bg-white/[0.04]" />
          <div className="h-9 w-9 rounded-xl bg-white/[0.04]" />
          <div className="h-9 w-9 rounded-xl bg-white/[0.04]" />
          <div className="h-9 w-9 rounded-xl bg-white/[0.04]" />
        </div>
      </div>

      {/* Main canvas with 56px top bar + centered spinner */}
      <div className="flex flex-1 min-w-0 flex-col h-[100dvh] bg-black">
        <div
          aria-hidden="true"
          className="flex h-14 shrink-0 items-center justify-end px-4 md:px-5"
        >
          <div className="h-9 w-9 rounded-full bg-white/[0.04]" />
        </div>
        <div className="flex flex-1 items-center justify-center text-[var(--text-muted,#85858B)]">
          <div
            className="h-5 w-5 animate-spin rounded-full border-2 border-[var(--border-strong,rgba(237,237,237,0.14))] border-t-[var(--accent-ring,#7CA6F8)]"
            role="status"
            aria-label="Checking session"
          />
        </div>
      </div>
    </div>
  );
}

export function AuthGuard({ children }: AuthGuardProps) {
  const pathname = usePathname();
  const router = useRouter();
  const accessToken = useAuthStore((s) => s.accessToken);
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const authChecked = useAuthStore((s) => s.authChecked);
  const setBootstrapping = useAuthStore((s) => s.setBootstrapping);
  const setAuthChecked = useAuthStore((s) => s.setAuthChecked);
  const [mounted, setMounted] = useState(false);

  const isPublicRoute = PUBLIC_ROUTES.includes(pathname ?? '');
  const isGuestOnlyAuthRoute = GUEST_ONLY_AUTH_ROUTES.some(
    (route) => pathname === route || pathname?.startsWith(`${route}/`),
  );
  const isCallbackRoute = CALLBACK_ROUTES.some(
    (route) => pathname === route || pathname?.startsWith(`${route}/`),
  );

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!mounted || isCallbackRoute || authChecked) return;

    if (accessToken === null) {
      setBootstrapping(true);
      void refreshSession();
    } else {
      setAuthChecked(true);
    }
  }, [mounted, isCallbackRoute, authChecked, accessToken, setBootstrapping, setAuthChecked]);

  useEffect(() => {
    if (!mounted || isCallbackRoute || isPublicRoute || !authChecked) return;

    if (!isAuthenticated && !isGuestOnlyAuthRoute) {
      clearWorkspaceAndSessionCaches();
      router.replace('/login');
    } else if (isAuthenticated && isGuestOnlyAuthRoute) {
      router.replace('/chat');
    }
  }, [
    mounted,
    isCallbackRoute,
    isPublicRoute,
    authChecked,
    isAuthenticated,
    isGuestOnlyAuthRoute,
    router,
  ]);

  if (isPublicRoute) {
    return <>{children}</>;
  }

  if (isGuestOnlyAuthRoute) {
    if (mounted && isAuthenticated) {
      return <AuthLoadingState />;
    }
    return <>{children}</>;
  }

  if (!mounted) {
    return isCallbackRoute ? <AuthLoadingState /> : <DashboardShellSkeleton />;
  }

  if (isCallbackRoute) {
    return <>{children}</>;
  }

  if (!authChecked || !isAuthenticated) {
    return <DashboardShellSkeleton />;
  }

  return <>{children}</>;
}

export default AuthGuard;
