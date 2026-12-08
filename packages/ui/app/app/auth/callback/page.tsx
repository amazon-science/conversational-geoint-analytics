/**
 * OAuth2 callback page
 * Handles post-authentication redirects and error states
 */

'use client';

import { useState, Suspense } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useAuth } from '@/hooks/auth';
import { useAuthCallback } from '@/hooks/auth/use-auth-redirect';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';
import { Card, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Loader2, User } from 'lucide-react';
import { useTheme } from 'next-themes';

function AuthCallbackContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { isAuthenticated, isLoading, user, logout } = useAuth();
  const runtimeConfig = useRuntimeConfig();
  const [error, setError] = useState<string | null>(null);
  const [conflictDetected, setConflictDetected] = useState(false);
  const [attemptedEmail, setAttemptedEmail] = useState<string | null>(null);
  const [resolvingConflict, setResolvingConflict] = useState<
    'continue' | 'signout' | null
  >(null);

  useAuthCallback(
    isAuthenticated,
    isLoading,
    user,
    router,
    searchParams,
    conflictDetected,
    setError,
    setConflictDetected,
    setAttemptedEmail,
  );

  const handleContinueWithProvider = () => {
    setResolvingConflict('continue');
    // Clear the attempted email since user chose to continue with provider
    sessionStorage.removeItem('attemptedAuthEmail');
    router.push('/');
  };

  const handleSignOutAndReauth = async () => {
    setResolvingConflict('signout');

    // Store the attempted email for after logout
    if (attemptedEmail) {
      sessionStorage.setItem('attemptedAuthEmail', attemptedEmail);
    }

    const appUrl = typeof window !== 'undefined' ? window.location.origin : '';

    // Keycloak configuration from runtime config (read server-side from the
    // container env), falling back to local-dev defaults.
    const keycloakUrl = runtimeConfig.keycloakUrl || 'http://localhost:8080';
    const keycloakRealm = runtimeConfig.keycloakRealm || 'fangorn';

    // Try to get the ID token for proper logout
    let idToken = null;
    try {
      const response = await fetch('/api/auth/get-id-token', {
        credentials: 'include',
      });

      if (response.ok) {
        const data = await response.json();
        idToken = data.idToken;
        console.log('Retrieved ID token for logout');
      } else {
        console.warn('Could not retrieve ID token:', await response.text());
      }
    } catch (error) {
      console.error('Error fetching ID token:', error);
    }

    // Sign out from the app first
    await logout();

    let logoutUrl = `${keycloakUrl}/realms/${keycloakRealm}/protocol/openid-connect/logout`;
    const params = new URLSearchParams();

    // Add ID token hint if available (required by most OIDC providers)
    if (idToken) {
      params.append('id_token_hint', idToken);
    }

    params.append('post_logout_redirect_uri', appUrl);

    // Add client ID as fallback if no ID token
    if (!idToken) {
      const clientId = runtimeConfig.keycloakClientId || 'fangorn-ui';
      params.append('client_id', clientId);
    }

    logoutUrl += '?' + params.toString();

    console.log('Redirecting to Keycloak logout:', logoutUrl);
    window.location.href = logoutUrl;
  };

  const { theme, resolvedTheme } = useTheme();
  const currentTheme = theme === 'system' ? resolvedTheme : theme;

  return (
    <div className="flex flex-col items-center justify-center min-h-screen bg-gradient-to-b from-background to-muted/20">
      {/* Logo Header */}
      <div className="absolute top-6 w-full">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          suppressHydrationWarning
          src={
            currentTheme === 'dark'
              ? '/logo-dark.png'
              : '/logo-light.png'
          }
          alt="Logo"
          className="h-10 mx-auto"
        />
      </div>

      {/* Loading spinner */}
      {isLoading && !error && !conflictDetected && (
        <div className="text-center">
          <Loader2 className="h-12 w-12 animate-spin text-primary-text mb-4 mx-auto" />
          <p className="text-muted-foreground">Completing sign in...</p>
        </div>
      )}

      {/* Conflict Resolution Options */}
      {conflictDetected && !resolvingConflict && (
        <div className="max-w-md w-full px-4">
          <Card className="shadow-sm">
            <CardContent className="pt-6 space-y-4">
              {/* Simple User Icon */}
              <div className="flex justify-center">
                <div className="p-3 rounded-full bg-muted">
                  <User className="h-6 w-6 text-muted-foreground" />
                </div>
              </div>

              {/* Title */}
              <h2 className="text-xl font-semibold text-center">
                Choose Account
              </h2>

              {/* Simple explanation */}
              <div className="text-sm text-center text-muted-foreground space-y-1">
                <p>
                  You&apos;re already signed in as{' '}
                  <strong className="text-foreground">{user?.email}</strong>
                </p>
                <p>
                  Would you like to continue or switch to{' '}
                  <strong className="text-foreground">{attemptedEmail}</strong>?
                </p>
              </div>

              {/* Options with consistent styling */}
              <div className="space-y-3">
                <Button
                  onClick={handleContinueWithProvider}
                  className="w-full"
                  variant="default"
                  size="lg"
                >
                  Continue as {user?.email}
                </Button>

                <Button
                  onClick={handleSignOutAndReauth}
                  className="w-full"
                  variant="outline"
                  size="lg"
                >
                  Switch to {attemptedEmail}
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Resolving conflict spinner */}
      {resolvingConflict && (
        <div className="text-center">
          <Loader2 className="h-12 w-12 animate-spin text-primary-text mb-4 mx-auto" />
          <p className="text-muted-foreground">
            {resolvingConflict === 'continue'
              ? 'Continuing with provider account...'
              : 'Signing out and redirecting...'}
          </p>
        </div>
      )}

      {/* Error display (non-conflict) */}
      {error && !conflictDetected && (
        <Card className="max-w-lg">
          <CardContent className="pt-6">
            <div className="text-center">
              <p className="text-muted-foreground">{error}</p>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Status message */}
      {!error && !conflictDetected && !resolvingConflict && !isLoading && (
        <div className="text-center">
          <Loader2 className="h-12 w-12 animate-spin text-primary-text mb-4 mx-auto" />
          <p className="text-muted-foreground">
            {isAuthenticated
              ? 'Authentication complete! Redirecting...'
              : 'Completing sign in...'}
          </p>
        </div>
      )}
    </div>
  );
}

export default function AuthCallback() {
  return (
    <Suspense
      fallback={
        <div className="flex flex-col items-center justify-center min-h-screen bg-gradient-to-b from-background to-muted/20">
          <Loader2 className="h-12 w-12 animate-spin text-primary-text mb-4" />
          <p className="text-muted-foreground">Loading...</p>
        </div>
      }
    >
      <AuthCallbackContent />
    </Suspense>
  );
}
