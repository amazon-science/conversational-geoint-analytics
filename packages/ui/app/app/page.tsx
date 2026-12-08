'use client';

import { useRef } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/hooks/auth';
import { useAuthRedirect } from '@/hooks/auth/use-auth-redirect';
import { LandingPage } from '@/components/landing/landing-page';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';

export default function Home() {
  const { isAuthenticated, isLoading, login } = useAuth();
  const router = useRouter();
  const hasRedirectedRef = useRef(false);
  const SHOW_LANDING_PAGE = useRuntimeConfig().showLandingPage;

  // TODO(Phase 6): Move auth redirect logic to Next.js middleware
  useAuthRedirect(
    isAuthenticated,
    isLoading,
    router,
    login,
    hasRedirectedRef,
    SHOW_LANDING_PAGE,
  );

  // When landing page is disabled, render nothing while auth loads and redirects
  if (!SHOW_LANDING_PAGE) {
    return null;
  }

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center bg-gradient-to-b from-background to-muted/20">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-4 border-t-transparent border-primary mx-auto mb-4"></div>
          <p className="text-muted-foreground">Loading...</p>
        </div>
      </div>
    );
  }

  if (isAuthenticated) {
    return null;
  }

  return <LandingPage />;
}
