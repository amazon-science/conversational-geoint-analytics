/**
 * Contract of hooks/auth/use-auth.tsx (AuthProvider + useAuth):
 *
 * Context shape (useAuth):
 * - user: the Better-Auth session user object, or null when no session.
 * - isAuthenticated: true iff a session user exists.
 * - isLoading: mirrors the Better-Auth session isPending flag.
 * - error: the session error object, passed through untouched.
 * - provider: the runtime-config default auth provider when a session user
 *   exists, null otherwise.
 * - useAuth() outside of an AuthProvider throws
 *   'useAuth must be used within AuthProvider'.
 *
 * login(provider?, email?):
 * - Defaults the provider to runtime config's defaultAuthProvider.
 * - Unknown provider id -> rejects with 'Unknown provider: <id>'.
 * - Every provider, OIDC ones like Keycloak included, signs in through
 *   authClient.signIn.social({ provider }), the core route Better-Auth 1.7
 *   serves for all of them, with the email as loginHint when one is given.
 *   The provider id is persisted to localStorage('lastOAuthProvider') for
 *   re-auth. Errors from signIn.social propagate to the caller.
 *
 * logout():
 * - Always clears the API token cache first and signs out via
 *   authClient.signOut() (signOut errors are swallowed, logout continues).
 * - Fetches /api/auth/provider-logout BEFORE signing out; if it returns a
 *   logoutUrl, clears local/session storage and redirects there — WITHOUT
 *   running the aggressive local cleanup (cookies survive, IndexedDB is
 *   left alone).
 * - If no provider logout URL is available (fetch failed, non-OK, or null),
 *   falls back to aggressive local cleanup: expires every cookie,
 *   clears localStorage + sessionStorage, deletes every named IndexedDB
 *   database, and reloads to '/'.
 * - logout never rejects for provider-logout/signOut failures.
 */
import { render, renderHook, screen } from '@testing-library/react';
import React, { type ReactNode } from 'react';
import { AuthProvider, useAuth } from '@/hooks/auth/use-auth';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
import { DEFAULT_RUNTIME_CONFIG } from '@/lib/runtime-config';

// ---- Boundary mocks: auth client (network) + token cache (API layer) ----

const mockSignInSocial = jest.fn();
const mockSignOut = jest.fn();
const mockUseSession = jest.fn();

jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: {
    signIn: {
      social: (...args: unknown[]) => mockSignInSocial(...args),
    },
    signOut: (...args: unknown[]) => mockSignOut(...args),
  },
  useSession: () => mockUseSession(),
}));

const mockClearTokenCache = jest.fn();
jest.mock('@/lib/api/client', () => ({
  clearTokenCache: (...args: unknown[]) => mockClearTokenCache(...args),
}));

// Network boundary
const mockFetch = jest.fn();

// The hook logs heavily and jsdom reports 'Not implemented: navigation'
// via console.error when window.location.href is assigned — silence both.
let logSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;

const mockDeleteDatabase = jest.fn();
const mockDatabases = jest.fn();

function makeSession(user: { id: string; email?: string } | null) {
  return { data: user ? { user } : null, isPending: false, error: null };
}

function wrapperWith(defaultAuthProvider: string) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <RuntimeConfigProvider
        config={{ ...DEFAULT_RUNTIME_CONFIG, defaultAuthProvider }}
      >
        <AuthProvider>{children}</AuthProvider>
      </RuntimeConfigProvider>
    );
  };
}

function renderAuth(defaultAuthProvider = 'keycloak') {
  return renderHook(() => useAuth(), {
    wrapper: wrapperWith(defaultAuthProvider),
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  global.fetch = mockFetch as unknown as typeof fetch;
  mockUseSession.mockReturnValue(makeSession(null));
  mockSignOut.mockResolvedValue(undefined);
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  localStorage.clear();
  sessionStorage.clear();
  mockDatabases.mockResolvedValue([{ name: 'geo-cache' }, { name: null }]);
  Object.defineProperty(window, 'indexedDB', {
    value: { databases: mockDatabases, deleteDatabase: mockDeleteDatabase },
    configurable: true,
    writable: true,
  });
});

afterEach(() => {
  logSpy.mockRestore();
  errorSpy.mockRestore();
});

describe('useAuth context shape', () => {
  it('throws when used outside an AuthProvider', () => {
    function Bare() {
      useAuth();
      return null;
    }
    expect(() => render(<Bare />)).toThrow(
      'useAuth must be used within AuthProvider',
    );
  });

  it('exposes the session user, authenticated state, and default provider', () => {
    const user = { id: 'u1', email: 'ana@example.com' };
    mockUseSession.mockReturnValue(makeSession(user));

    const { result } = renderAuth('cognito');

    expect(result.current.user).toEqual(user);
    expect(result.current.isAuthenticated).toBe(true);
    expect(result.current.isLoading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.provider).toBe('cognito');
  });

  it('reports unauthenticated with null user and null provider when no session', () => {
    mockUseSession.mockReturnValue(makeSession(null));

    const { result } = renderAuth('cognito');

    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.provider).toBeNull();
  });

  it('mirrors isPending as isLoading and passes the session error through', () => {
    const sessionError = { status: 500, message: 'boom' };
    mockUseSession.mockReturnValue({
      data: null,
      isPending: true,
      error: sessionError,
    });

    const { result } = renderAuth();

    expect(result.current.isLoading).toBe(true);
    expect(result.current.error).toBe(sessionError);
  });

  it('renders its children', () => {
    render(
      <RuntimeConfigProvider config={DEFAULT_RUNTIME_CONFIG}>
        <AuthProvider>
          <div>protected-child</div>
        </AuthProvider>
      </RuntimeConfigProvider>,
    );
    expect(screen.getByText('protected-child')).toBeInTheDocument();
  });
});

describe('login', () => {
  it('rejects for an unknown provider and touches no auth boundary', async () => {
    const { result } = renderAuth();

    await expect(result.current.login('not-a-provider')).rejects.toThrow(
      'Unknown provider: not-a-provider',
    );
    expect(mockSignInSocial).not.toHaveBeenCalled();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it.each(['cognito', 'keycloak'])(
    'signs in to %s through the core social route Better-Auth serves',
    async (provider) => {
      mockSignInSocial.mockResolvedValue({ ok: true });
      const { result } = renderAuth();

      await result.current.login(provider);

      expect(mockSignInSocial).toHaveBeenCalledTimes(1);
      expect(mockSignInSocial.mock.calls[0][0]).toEqual({ provider });
      expect(mockFetch).not.toHaveBeenCalled();
      expect(localStorage.getItem('lastOAuthProvider')).toBe(provider);
    },
  );

  it('defaults to the runtime-config provider when none is passed', async () => {
    mockSignInSocial.mockResolvedValue({ ok: true });
    const { result } = renderAuth('cognito');

    await result.current.login();

    expect(mockSignInSocial).toHaveBeenCalledTimes(1);
    expect(mockSignInSocial.mock.calls[0][0]).toEqual({
      provider: 'cognito',
    });
  });

  it('passes the email to the IdP as its login hint', async () => {
    mockSignInSocial.mockResolvedValue({ ok: true });
    const { result } = renderAuth();

    await result.current.login('keycloak', 'ana@example.com');

    expect(mockSignInSocial.mock.calls[0][0]).toEqual({
      provider: 'keycloak',
      loginHint: 'ana@example.com',
    });
  });

  it('propagates sign-in failures to the caller', async () => {
    const oauthError = new TypeError('fetch failed underneath');
    mockSignInSocial.mockRejectedValue(oauthError);
    const { result } = renderAuth();

    await expect(result.current.login('keycloak')).rejects.toBe(oauthError);
  });

  it('propagates non-Error failures (objects with status/response)', async () => {
    const weirdError = { status: 502, response: 'bad gateway' };
    mockSignInSocial.mockRejectedValue(weirdError);
    const { result } = renderAuth();

    await expect(result.current.login('cognito')).rejects.toBe(weirdError);
  });
});

describe('logout', () => {
  it('redirects to the IdP logout URL and skips the aggressive local cleanup', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ logoutUrl: 'https://idp.example.com/logout' }),
    });
    document.cookie = 'survivor=1';
    localStorage.setItem('some-key', 'v');
    sessionStorage.setItem('other-key', 'v');
    const { result } = renderAuth();

    await result.current.logout();

    expect(mockClearTokenCache).toHaveBeenCalledTimes(1);
    expect(mockSignOut).toHaveBeenCalledTimes(1);
    expect(mockFetch).toHaveBeenCalledWith('/api/auth/provider-logout');
    // provider-logout must be fetched BEFORE signOut (it needs the session).
    expect(mockFetch.mock.invocationCallOrder[0]).toBeLessThan(
      mockSignOut.mock.invocationCallOrder[0],
    );
    // Storage is wiped before the IdP redirect…
    expect(localStorage.getItem('some-key')).toBeNull();
    expect(sessionStorage.getItem('other-key')).toBeNull();
    // …but the fallback cleanup must NOT run: cookies and IndexedDB survive.
    expect(document.cookie).toContain('survivor=1');
    expect(mockDeleteDatabase).not.toHaveBeenCalled();
    // cleanup
    document.cookie = 'survivor=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
  });

  it('falls back to aggressive local cleanup when no provider logout URL exists', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ logoutUrl: null }),
    });
    document.cookie = 'stale_auth=abc';
    localStorage.setItem('auth_token', 'tok');
    sessionStorage.setItem('auth_session', 'sess');
    const { result } = renderAuth();

    await result.current.logout();

    expect(mockSignOut).toHaveBeenCalledTimes(1);
    expect(document.cookie).not.toContain('stale_auth=abc');
    expect(localStorage.getItem('auth_token')).toBeNull();
    expect(sessionStorage.getItem('auth_session')).toBeNull();
    // Only named IndexedDB databases are deleted.
    expect(mockDeleteDatabase).toHaveBeenCalledTimes(1);
    expect(mockDeleteDatabase).toHaveBeenCalledWith('geo-cache');
  });

  it('falls back to local cleanup when the provider-logout endpoint is non-OK', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 401 });
    document.cookie = 'stale2=xyz';
    const { result } = renderAuth();

    await result.current.logout();

    expect(document.cookie).not.toContain('stale2=xyz');
    expect(mockDeleteDatabase).toHaveBeenCalledWith('geo-cache');
  });

  it('does not reject when the provider-logout fetch throws', async () => {
    mockFetch.mockRejectedValue(new TypeError('network down'));
    const { result } = renderAuth();

    await expect(result.current.logout()).resolves.toBeUndefined();
    // Fallback cleanup still runs.
    expect(mockDeleteDatabase).toHaveBeenCalledWith('geo-cache');
  });

  it('continues past signOut failures and still cleans up', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ logoutUrl: null }),
    });
    mockSignOut.mockRejectedValue(new Error('signout exploded'));
    localStorage.setItem('auth_user', 'u');
    const { result } = renderAuth();

    await expect(result.current.logout()).resolves.toBeUndefined();
    expect(localStorage.getItem('auth_user')).toBeNull();
    expect(mockDeleteDatabase).toHaveBeenCalledWith('geo-cache');
  });

  it('tolerates an IndexedDB implementation without databases()', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 500 });
    Object.defineProperty(window, 'indexedDB', {
      value: { deleteDatabase: mockDeleteDatabase },
      configurable: true,
      writable: true,
    });
    const { result } = renderAuth();

    await expect(result.current.logout()).resolves.toBeUndefined();
    expect(mockDeleteDatabase).not.toHaveBeenCalled();
  });
});
