import { createAuthClient } from 'better-auth/react';
import { adminClient } from 'better-auth/client/plugins';
import { handleSessionExpired } from '@/lib/auth/session-token';

/**
 * Better-Auth client configuration with Cognito and Keycloak support.
 *
 * Note: genericOAuthClient was removed in better-auth v1.7. The genericOAuth
 * server plugin now registers providers through the standard signIn.social()
 * core endpoint — no client-side plugin is needed.
 */
export const authClient = createAuthClient({
  // Use dynamic URL detection - window.location.origin in browser, empty string for relative URLs on server
  baseURL: typeof window !== 'undefined' ? window.location.origin : '',

  plugins: [adminClient()],

  session: {
    // Auto-refresh session when it's about to expire
    enableRefresh: true,

    // Refresh session 5 minutes before expiry
    refreshThreshold: 5 * 60, // 5 minutes in seconds
  },

  fetchOptions: {
    credentials: 'include', // Include cookies in requests
  },

  onError: (error: any) => {
    console.error('Authentication error:', error);

    // On 401, run the app's one session-expired flow. It clears the token
    // cache and records the re-auth flags; wiping all of localStorage and
    // sessionStorage here would erase those flags (and user settings).
    if (error.status === 401) {
      void handleSessionExpired();
    }
  },
});

export const signIn = authClient.signIn;
export const signOut = authClient.signOut;
export const useSession = authClient.useSession;
