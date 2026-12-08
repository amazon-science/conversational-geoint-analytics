import { useEffect, type MutableRefObject } from 'react';
import type { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime';
import type { ReadonlyURLSearchParams } from 'next/navigation';

/**
 * Server route that starts the IdP (Keycloak) OAuth login flow. Hitting it
 * returns a 302 to the identity provider, so it must be reached with a real
 * browser navigation — not client-side routing.
 */
export const LOGIN_REDIRECT_PATH = '/api/auth/oauth-start';

/** Full-page navigation into the login flow (no-op outside the browser). */
export function redirectToLogin(): void {
  if (typeof window !== 'undefined') {
    window.location.href = LOGIN_REDIRECT_PATH;
  }
}

/**
 * Leaf hook: start the login flow while `expired` is true. Component files
 * cannot call useEffect directly (lint bans it), so an expired-session
 * redirect side effect is expressed through this hook instead.
 */
export function useLoginRedirect(expired: boolean): void {
  useEffect(() => {
    if (expired) {
      redirectToLogin();
    }
  }, [expired]);
}

/**
 * Redirects authenticated users to /home and optionally triggers IDP login
 * when the landing page is disabled.
 *
 * Used by the root page (`app/page.tsx`).
 */
export function useAuthRedirect(
  isAuthenticated: boolean,
  isLoading: boolean,
  router: AppRouterInstance,
  login: () => void,
  hasRedirectedRef: MutableRefObject<boolean>,
  showLandingPage: boolean,
): void {
  useEffect(() => {
    if (isLoading) return;

    if (isAuthenticated && !hasRedirectedRef.current) {
      hasRedirectedRef.current = true;
      router.replace('/home');
      return;
    }

    // When landing page is disabled, redirect straight to default IDP
    if (!isAuthenticated && !showLandingPage && !hasRedirectedRef.current) {
      hasRedirectedRef.current = true;
      login();
    }
  }, [isLoading, isAuthenticated, router, login, hasRedirectedRef, showLandingPage]);
}

/**
 * Redirects non-admin users back to the root route.
 *
 * Used by the admin layout (`app/admin/layout.tsx`).
 */
export function useAdminGuard(
  isAdmin: boolean,
  isLoading: boolean,
  router: AppRouterInstance,
): void {
  useEffect(() => {
    if (!isLoading && !isAdmin) {
      router.push('/');
    }
  }, [isLoading, isAdmin, router]);
}

/**
 * Sends unauthenticated users back through `/` with a full-page navigation.
 *
 * The request has to reach the proxy, which validates the session
 * server-side: a stale session cookie is HttpOnly, so only that response can
 * expire it before handing off to sign-in. Going straight to the OAuth start
 * route would keep the stale cookie, and client-side routing can be answered
 * from the router cache without reaching the proxy at all. The AuthGuard
 * shows a "signing you back in" message while the navigation happens.
 *
 * Used by the AuthGuard component (`components/auth/auth-guard.tsx`).
 */
export function useAuthGuardRedirect(
  isAuthenticated: boolean,
  isLoading: boolean,
  router: AppRouterInstance,
): void {
  useEffect(() => {
    if (!isLoading && !isAuthenticated) {
      console.debug('User not authenticated, re-checking the session at /');
      window.location.assign('/');
    }
    // `router` retained in deps for signature stability across callers.
  }, [isAuthenticated, isLoading, router]);
}

/**
 * Handles the OAuth callback: checks for error params, email conflicts,
 * and redirects appropriately after authentication completes.
 *
 * Used by the auth callback page (`app/auth/callback/page.tsx`).
 */
export function useAuthCallback(
  isAuthenticated: boolean,
  isLoading: boolean,
  user: { email?: string } | null | undefined,
  router: AppRouterInstance,
  searchParams: ReadonlyURLSearchParams,
  conflictDetected: boolean,
  setError: (error: string | null) => void,
  setConflictDetected: (detected: boolean) => void,
  setAttemptedEmail: (email: string | null) => void,
): void {
  useEffect(() => {
    const errorParam = searchParams.get('error');
    if (errorParam) {
      setError(errorParam);
      setTimeout(() => {
        router.push('/');
      }, 3000);
      return;
    }

    // Check for email conflict after authentication
    if (!isLoading && isAuthenticated && user?.email) {
      const storedAttemptedEmail = sessionStorage.getItem('attemptedAuthEmail');

      if (storedAttemptedEmail) {
        const normalizedUserEmail = user.email.toLowerCase();

        if (storedAttemptedEmail !== normalizedUserEmail) {
          console.log('[AUTH CALLBACK] Email conflict detected:', {
            attempted: storedAttemptedEmail,
            authenticated: normalizedUserEmail,
          });

          setConflictDetected(true);
          setAttemptedEmail(storedAttemptedEmail);

          // Don't auto-redirect when conflict is detected
          return;
        }

        sessionStorage.removeItem('attemptedAuthEmail');
      }
    }

    if (!isLoading && isAuthenticated && !conflictDetected) {
      // Check if there's a stored return URL from a 401 redirect
      const returnUrl = sessionStorage.getItem('returnUrl');
      if (returnUrl) {
        sessionStorage.removeItem('returnUrl');
        router.push(returnUrl);
      } else {
        router.push('/');
      }
    }

    if (!isLoading && !isAuthenticated && !conflictDetected) {
      setError('Authentication failed. Please try again.');
      setTimeout(() => {
        router.push('/');
      }, 3000);
    }
  }, [
    isAuthenticated,
    isLoading,
    user,
    router,
    searchParams,
    conflictDetected,
    setError,
    setConflictDetected,
    setAttemptedEmail,
  ]);
}
