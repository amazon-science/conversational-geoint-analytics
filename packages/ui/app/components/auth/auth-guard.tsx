/** Gates children behind auth; unauthenticated users are redirected home. */

'use client';

import { ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/hooks/auth';
import { useAuthGuardRedirect } from '@/hooks/auth/use-auth-redirect';
import { LoadingIndicator, AuthError } from '@/components/auth/auth-ui';

interface AuthGuardProps {
  children: ReactNode;
  fallback?: ReactNode;
  showError?: boolean;
}

export function AuthGuard({
  children,
  fallback,
  showError = false,
}: AuthGuardProps) {
  const { isAuthenticated, isLoading } = useAuth();
  const router = useRouter();

  useAuthGuardRedirect(isAuthenticated, isLoading, router);

  if (isLoading) {
    return <LoadingIndicator message="Verifying authentication..." />;
  }

  if (!isAuthenticated) {
    if (showError) {
      return (
        <AuthError
          error="Not authenticated"
          onRetry={() => window.location.reload()}
        />
      );
    }
    if (fallback) {
      return <>{fallback}</>;
    }
    // Default: the session is empty or expired. useAuthGuardRedirect (above)
    // is already sending the browser back through sign-in — show a message rather
    // than a blank page while that full-page redirect happens.
    return (
      <LoadingIndicator message="Your session expired — signing you back in..." />
    );
  }

  return <>{children}</>;
}
