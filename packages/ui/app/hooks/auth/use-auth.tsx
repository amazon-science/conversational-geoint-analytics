/**
 * Authentication hook backed by Better-Auth.
 */

'use client';

import { useCallback, createContext, useContext, ReactNode } from 'react';
import {
  authClient,
  useSession as useBetterAuthSession,
} from '@/lib/auth/better-auth-client';
import { getProviderConfig } from '@/lib/auth/providers';
import { clearTokenCache } from '@/lib/api/client';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';

export type User = any; // Better-Auth user object type

export interface AuthContextType {
  user: User | null; // Better-Auth user object
  isAuthenticated: boolean;
  isLoading: boolean;
  error: any;
  provider: string | null;
  /**
   * Sign in through Better-Auth's core social route, which serves every
   * provider (OIDC ones like Keycloak included); `email` is the IdP login hint.
   */
  login: (provider?: string, email?: string) => void;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const sessionData = useBetterAuthSession();
  const { data: session, isPending, error } = sessionData;

  // 401 handling has been removed from this component. Session-level 401s
  // are handled by the Better-Auth client's onError callback
  // (see lib/auth/better-auth-client.ts). Data-fetching 401s are handled
  // by the QueryClient global error handler (see lib/react-query.ts).

  // Default auth provider comes from runtime config (read server-side from the
  // container's env and injected via context), so a single image works across
  // environments — see lib/runtime-config.ts.
  const { defaultAuthProvider: defaultProvider } = useRuntimeConfig();
  const provider = session?.user ? defaultProvider : null;

  const login = useCallback(
    async (provider: string = defaultProvider, email?: string) => {
      console.log('Login called with provider:', provider, 'email:', email);

      try {
        if (!getProviderConfig(provider)) {
          throw new Error(`Unknown provider: ${provider}`);
        }

        localStorage.setItem('lastOAuthProvider', provider);
        await authClient.signIn.social({
          provider: provider as any,
          ...(email ? { loginHint: email } : {}),
        });
      } catch (error) {
        console.error('[AUTH DEBUG] Login error caught:', error);
        console.error('[AUTH DEBUG] Error type:', typeof error);
        console.error(
          '[AUTH DEBUG] Error constructor:',
          error?.constructor?.name,
        );
        console.error(
          '[AUTH DEBUG] Full error object:',
          JSON.stringify(error, null, 2),
        );

        if (error instanceof TypeError && error.message.includes('fetch')) {
          console.error('[AUTH DEBUG] Network/fetch error detected');
        }

        if (typeof error === 'object' && error !== null) {
          const errorObj = error as any;
          console.error(
            '[AUTH DEBUG] Error properties:',
            Object.keys(errorObj),
          );
          if (errorObj.status) {
            console.error('[AUTH DEBUG] HTTP status:', errorObj.status);
          }
          if (errorObj.response) {
            console.error('[AUTH DEBUG] Response:', errorObj.response);
          }
        }

        throw error;
      }
    },
    [defaultProvider],
  );

  const logout = useCallback(async () => {
    clearTokenCache();

    // Fetch provider logout URL BEFORE signing out (needs valid session)
    let providerLogoutUrl: string | null = null;
    try {
      const response = await fetch('/api/auth/provider-logout');
      if (response.ok) {
        const data = await response.json();
        providerLogoutUrl = data.logoutUrl;
      }
    } catch (error) {
      console.error('Failed to get provider logout URL:', error);
    }

    // Sign out from better-auth — deletes session in Warden, clears cookie
    try {
      await authClient.signOut();
    } catch (err) {
      console.error('SignOut error:', err);
    }

    // Redirect to provider logout (end IdP session)
    if (providerLogoutUrl) {
      if (typeof window !== 'undefined') {
        localStorage.clear();
        sessionStorage.clear();
      }
      window.location.href = providerLogoutUrl;
      return;
    }

    // Fallback: Aggressively clear all possible auth storage
    if (typeof window !== 'undefined') {
      console.log('Clearing all auth data locally...');

      const cookies = document.cookie.split(';');

      // Clear each cookie with all possible path and domain combinations
      cookies.forEach((cookie) => {
        const eqPos = cookie.indexOf('=');
        const name =
          eqPos > -1 ? cookie.substring(0, eqPos).trim() : cookie.trim();

        if (name) {
          // Clear cookie for current path
          document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;

          // Clear cookie for current path with domain
          document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; domain=${window.location.hostname}`;

          // Clear cookie for parent domain (handles subdomains)
          document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; domain=.${window.location.hostname}`;

          // Clear with all paths up to root
          const pathParts = window.location.pathname.split('/');
          while (pathParts.length > 0) {
            const currentPath = pathParts.join('/') || '/';
            document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=${currentPath}`;
            document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=${currentPath}; domain=${window.location.hostname}`;
            pathParts.pop();
          }

          // Also try localhost specifically if that's where we are
          if (window.location.hostname === 'localhost') {
            document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; domain=localhost`;
            document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; domain=.localhost`;
          }
        }
      });

      try {
        localStorage.clear();
        ['auth_session', 'auth_token', 'auth_user', 'better-auth'].forEach(
          (key) => {
            try {
              localStorage.removeItem(key);
            } catch (_e) {}
          },
        );
      } catch (e) {
        console.error('Failed to clear localStorage:', e);
      }

      try {
        sessionStorage.clear();
        ['auth_session', 'auth_token', 'auth_user', 'better-auth'].forEach(
          (key) => {
            try {
              sessionStorage.removeItem(key);
            } catch (_e) {}
          },
        );
      } catch (e) {
        console.error('Failed to clear sessionStorage:', e);
      }

      if (window.indexedDB) {
        try {
          const databases = await window.indexedDB.databases?.();
          if (databases) {
            databases.forEach((db) => {
              if (db.name) {
                window.indexedDB.deleteDatabase(db.name);
              }
            });
          }
        } catch (e) {
          console.error('Failed to clear IndexedDB:', e);
        }
      }

      // Use location.href for a complete page reload
      console.log('Forcing page reload...');
      window.location.href = '/';
    }
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user: session?.user || null,
        isAuthenticated: !!session?.user,
        isLoading: isPending,
        error,
        provider,
        login,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return context;
}
