'use client';

import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Shield, Loader2, AlertTriangle } from 'lucide-react';
import { useAuthProviders } from '@/hooks/auth/use-auth-providers';
import { useAuth } from '@/hooks/auth/use-auth';
import { useState } from 'react';
import { useTheme } from 'next-themes';
import { useAutoReauth } from '@/hooks/auth/use-auto-reauth';
import { useEmailValidation } from '@/hooks/auth/use-email-validation';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';

export function LandingPage() {
  const {
    providers,
    isLoading: providersLoading,
    hasProviders,
  } = useAuthProviders();
  const { appTitle, appSubtitle } = useRuntimeConfig();
  const { login, user, isAuthenticated, logout } = useAuth();
  const { theme, resolvedTheme } = useTheme();
  const [signingIn, setSigningIn] = useState<string | null>(null);
  const [email, setEmail] = useState(() => {
    if (typeof window !== 'undefined') {
      const storedEmail = sessionStorage.getItem('attemptedAuthEmail');
      if (storedEmail) {
        sessionStorage.removeItem('attemptedAuthEmail');
        return storedEmail;
      }
    }
    return '';
  });
  const [authConflict, setAuthConflict] = useState(false);
  const [attemptedEmail, setAttemptedEmail] = useState('');
  const [validationError, setValidationError] = useState('');

  const currentTheme = theme === 'system' ? resolvedTheme : theme;

  useAutoReauth(isAuthenticated, signingIn, login, setSigningIn);

  useEmailValidation(email, isAuthenticated, user, setAuthConflict, setAttemptedEmail);

  const handleSignIn = (providerId: string) => {
    setSigningIn(providerId);
    // If email is entered, store it for conflict detection
    if (email && email.includes('@')) {
      sessionStorage.setItem('attemptedAuthEmail', email.toLowerCase());
    }
    login(providerId);
  };

  const handleEmailSignIn = async () => {
    setValidationError('');

    if (!email || email.trim() === '') {
      setValidationError('Please enter your username or email address');
      return;
    }

    if (authConflict) {
      return;
    }

    if (isAuthenticated && user?.email) {
      const normalizedEmail = email.toLowerCase();
      const normalizedUserEmail = user.email.toLowerCase();

      if (normalizedEmail !== normalizedUserEmail) {
        setAuthConflict(true);
        setAttemptedEmail(email);
        return;
      }
    }

    // Also check for existing session before redirecting
    try {
      const response = await fetch('/api/auth/get-session', {
        credentials: 'include',
      });

      if (response.ok) {
        const sessionData = await response.json();
        if (sessionData?.user?.email) {
          const normalizedEmail = email.toLowerCase();
          const normalizedSessionEmail = sessionData.user.email.toLowerCase();

          if (normalizedEmail !== normalizedSessionEmail) {
            setAuthConflict(true);
            setAttemptedEmail(email);
            // Force refresh auth state
            window.location.reload();
            return;
          }
        }
      }
    } catch (error) {
      console.error('Error checking session:', error);
    }

    // Store the attempted email in sessionStorage for conflict detection after OAuth
    sessionStorage.setItem('attemptedAuthEmail', email.toLowerCase());

    const provider = providers[0]?.id || 'keycloak';
    setSigningIn('email');

    // Pass email as login_hint to pre-fill on OAuth provider's login page
    login(provider, email);
  };

  const handleSignOutAndReauth = async () => {
    setSigningIn('reauth');

    // Sign out from the app (this should clear cookies and reload)
    await logout();

    // The logout function already does window.location.href = '/'
    // So we'll store the attempted email in sessionStorage to use after reload
    if (typeof window !== 'undefined') {
      sessionStorage.setItem('attemptedAuthEmail', attemptedEmail);
    }
  };

  return (
    <div className="min-h-screen flex flex-col bg-background dark:bg-background">
      <div className="px-4 py-6">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={currentTheme === 'dark' ? '/logo-dark.png' : '/logo-light.png'}
          alt="Logo"
          className="h-10 mx-auto"
        />
      </div>

      <div className="flex-1 flex items-center justify-center px-4">
        <div className="w-full max-w-md">
          <div className="text-center mb-8">
            <h1 className="text-4xl font-semibold mb-2">
              {appTitle || 'Fangorn'}
            </h1>
            {appSubtitle && (
              <p className="text-lg text-muted-foreground">
                {appSubtitle}
              </p>
            )}
          </div>

          {authConflict && (
            <Alert className="mb-4 border-orange-200 bg-orange-50">
              <AlertTriangle className="h-4 w-4 text-orange-600" />
              <AlertTitle className="text-orange-900">
                Authentication Conflict Detected
              </AlertTitle>
              <AlertDescription className="text-orange-800">
                <div className="space-y-2 mt-2">
                  <p>
                    You are currently signed in as{' '}
                    <strong>{user?.email}</strong> but trying to authenticate as{' '}
                    <strong>{attemptedEmail}</strong>.
                  </p>
                  <p className="text-sm">
                    Your identity provider (Keycloak/Cognito) has an active
                    session that will automatically sign you in as{' '}
                    <strong>{user?.email}</strong> regardless of the email you
                    enter.
                  </p>
                  <p className="font-semibold">To switch accounts:</p>
                  <ol className="list-decimal list-inside text-sm space-y-1 ml-2">
                    <li>
                      Click &quot;Sign Out &amp; Clear Sessions&quot; below
                    </li>
                    <li>
                      When redirected to your identity provider, sign out there
                      as well
                    </li>
                    <li>Return here and sign in with your desired email</li>
                  </ol>
                  <div className="flex gap-2 mt-3">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={handleSignOutAndReauth}
                      disabled={signingIn === 'reauth'}
                      className="border-orange-300 hover:bg-orange-100"
                    >
                      {signingIn === 'reauth' ? (
                        <Loader2 className="h-4 w-4 mr-1 animate-spin" />
                      ) : null}
                      Sign Out & Clear Sessions
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        setEmail('');
                        setAuthConflict(false);
                      }}
                    >
                      Cancel
                    </Button>
                  </div>
                </div>
              </AlertDescription>
            </Alert>
          )}

          <Card className="shadow-lg border border-gray-200 dark:border-border">
            <CardContent className="space-y-3 pt-6">
              {isAuthenticated && user && !authConflict && (
                <Alert className="mb-3 border-green-200 bg-green-50">
                  <Shield className="h-4 w-4 text-green-600" />
                  <AlertDescription className="text-green-800">
                    You are currently signed in as <strong>{user.email}</strong>
                  </AlertDescription>
                </Alert>
              )}

              {providersLoading ? (
                <div className="flex items-center justify-center py-8">
                  <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
                </div>
              ) : !hasProviders ? (
                <div className="text-center py-8 space-y-4">
                  <div className="flex items-center justify-center mb-4">
                    <AlertTriangle className="h-8 w-8 text-orange-500" />
                  </div>
                  <div>
                    <p className="text-lg font-medium text-foreground mb-2">
                      No authentication providers configured
                    </p>
                    <p className="text-sm text-muted-foreground mb-4">
                      Unable to detect any configured authentication providers.
                    </p>
                  </div>

                  <div className="text-left bg-muted/30 p-4 rounded-lg space-y-2">
                    <p className="text-sm font-medium">
                      For localhost development:
                    </p>
                    <ul className="text-xs text-muted-foreground space-y-1 ml-4">
                      <li>
                        • Start Keycloak:{' '}
                        <code className="bg-muted px-1 rounded">
                          make dev-auth
                        </code>
                      </li>
                      <li>
                        • Or set environment variables in{' '}
                        <code className="bg-muted px-1 rounded">.env</code>
                      </li>
                    </ul>

                    <p className="text-sm font-medium pt-2">
                      For production deployment:
                    </p>
                    <ul className="text-xs text-muted-foreground space-y-1 ml-4">
                      <li>• Configure Amazon Cognito via CDK infrastructure</li>
                      <li>
                        • Set provider credentials in environment variables
                      </li>
                    </ul>
                  </div>
                </div>
              ) : (
                <>
                  {providers.length === 1 ? (
                    <>
                      <div className="space-y-3">
                        {validationError && (
                          <Alert className="border-orange-200 bg-orange-50 dark:border-orange-800 dark:bg-orange-900/20">
                            <AlertDescription className="text-orange-800 dark:text-orange-200">
                              {validationError}
                            </AlertDescription>
                          </Alert>
                        )}
                        <Input
                          type="text"
                          placeholder="Username or email address"
                          value={email}
                          onChange={(e) => {
                            setEmail(e.target.value);
                            if (validationError) {
                              setValidationError('');
                            }
                          }}
                          disabled={signingIn !== null}
                          className="w-full border-2 border-control focus:border-primary dark:focus:border-primary"
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              handleEmailSignIn();
                            }
                          }}
                        />

                        <Button
                          variant="default"
                          size="lg"
                          onClick={handleEmailSignIn}
                          disabled={signingIn !== null}
                          className="w-full"
                        >
                          {signingIn === 'email' ? (
                            <Loader2 className="h-5 w-5 mr-2 animate-spin" />
                          ) : null}
                          <span>Sign in with {providers[0].name}</span>
                        </Button>
                      </div>
                    </>
                  ) : (
                    <>
                      {providers
                        .filter((p) => p.id !== providers[0]?.id)
                        .map((provider) => {
                          const isSigningIn = signingIn === provider.id;

                          return (
                            <Button
                              key={provider.id}
                              variant="outline"
                              size="lg"
                              onClick={() => handleSignIn(provider.id)}
                              disabled={signingIn !== null}
                              className="w-full border transition-all duration-200"
                            >
                              {isSigningIn ? (
                                <Loader2 className="h-5 w-5 mr-2 animate-spin" />
                              ) : null}
                              <span>Sign in with {provider.name}</span>
                            </Button>
                          );
                        })}

                      <div className="relative">
                        <div className="absolute inset-0 flex items-center">
                          <span className="w-full border-t" />
                        </div>
                        <div className="relative flex justify-center text-xs uppercase">
                          <span className="px-2 text-muted-foreground">Or</span>
                        </div>
                      </div>

                      <div className="space-y-3">
                        {validationError && (
                          <Alert className="border-orange-200 bg-orange-50 dark:border-orange-800 dark:bg-orange-900/20">
                            <AlertDescription className="text-orange-800 dark:text-orange-200">
                              {validationError}
                            </AlertDescription>
                          </Alert>
                        )}
                        <Input
                          type="text"
                          placeholder="Username or email address"
                          value={email}
                          onChange={(e) => {
                            setEmail(e.target.value);
                            if (validationError) {
                              setValidationError('');
                            }
                          }}
                          disabled={signingIn !== null}
                          className="w-full border-2 border-control focus:border-primary dark:focus:border-primary"
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              handleEmailSignIn();
                            }
                          }}
                        />

                        <Button
                          variant="default"
                          size="lg"
                          onClick={handleEmailSignIn}
                          disabled={signingIn !== null}
                          className="w-full"
                        >
                          {signingIn === 'email' ? (
                            <Loader2 className="h-5 w-5 mr-2 animate-spin" />
                          ) : null}
                          <span>Sign in with {providers[0]?.name}</span>
                        </Button>
                      </div>
                    </>
                  )}
                </>
              )}
            </CardContent>
          </Card>
        </div>
      </div>

      <div className="px-4 py-6">
        <div className="flex items-center justify-center gap-6 text-sm text-muted-foreground">
          <a href="#" className="hover:text-foreground transition-colors">
            Support
          </a>
          <a href="#" className="hover:text-foreground transition-colors">
            About
          </a>
          <span className="text-xs">Fangorn</span>
        </div>
      </div>
    </div>
  );
}
