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

  if (!mounted) {
    return <AuthLoadingState />;
  }

  if (isCallbackRoute) {
    return <>{children}</>;
  }

  if (!authChecked && !isGuestOnlyAuthRoute) {
    return <AuthLoadingState />;
  }

  if (!isAuthenticated && !isGuestOnlyAuthRoute) {
    return <AuthLoadingState />;
  }

  if (isAuthenticated && isGuestOnlyAuthRoute) {
    return <AuthLoadingState />;
  }

  return <>{children}</>;
}

export default AuthGuard;
