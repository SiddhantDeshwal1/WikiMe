'use client';

import React, { useEffect, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { refreshSession } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';

interface AuthGuardProps {
  children: React.ReactNode;
}

const PUBLIC_ROUTES = ['/login'];

function AuthLoadingSpinner() {
  return (
    <div className="flex h-screen w-screen items-center justify-center bg-black text-[#A6A6A6]">
      <div className="h-6 w-6 animate-spin rounded-full border-2 border-[#63A8F8] border-t-transparent" />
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

  const isAuthRoute = PUBLIC_ROUTES.some(
    (route) => pathname === route || pathname?.startsWith(`${route}/`),
  );

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!mounted || authChecked) return;

    if (accessToken === null) {
      setBootstrapping(true);
      void refreshSession();
    } else {
      setAuthChecked(true);
    }
  }, [mounted, authChecked, accessToken, setBootstrapping, setAuthChecked]);

  useEffect(() => {
    if (!mounted || !authChecked) return;

    if (!isAuthenticated && !isAuthRoute) {
      router.replace('/login');
    } else if (isAuthenticated && isAuthRoute) {
      router.replace('/chat');
    }
  }, [mounted, authChecked, isAuthenticated, isAuthRoute, router]);

  // Keep loading spinner visible while bootstrapping on protected routes
  if (!mounted || (!authChecked && !isAuthRoute)) {
    return <AuthLoadingSpinner />;
  }

  // Prevent flash of protected content while redirecting to /login
  if (!isAuthenticated && !isAuthRoute) {
    return <AuthLoadingSpinner />;
  }

  // Prevent flash of /login while redirecting authenticated users to /chat
  if (isAuthenticated && isAuthRoute) {
    return <AuthLoadingSpinner />;
  }

  return <>{children}</>;
}

export default AuthGuard;
