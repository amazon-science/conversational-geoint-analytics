/**
 * Contract under test — lib/auth/session-token.ts:
 *
 * sessionTokenProvider
 *   - The app's one NextAuthTokenProvider; its 401 path runs
 *     handleSessionExpired.
 *
 * handleSessionExpired()
 *   - Always clears the shared token cache.
 *   - Off the landing page: records sessionStorage returnUrl (current
 *     pathname) and authExpired = "true", signs out via the auth client,
 *     then navigates to "/?reauth=<lastOAuthProvider || keycloak>".
 *   - Runs once: repeat calls while the flow is under way (e.g. the
 *     sign-out's own 401 reaching Better-Auth's onError) do nothing more.
 *   - On the landing page itself it only clears the cache (navigating
 *     there again would loop).
 *   - Storage errors never stop the sign-out and navigation.
 *
 * jsdom locks window.location; the attempted navigation is observed via
 * jsdom's "Not implemented: navigation" console.error report.
 */

import {
  handleSessionExpired,
  resetSessionExpiredForTesting,
  sessionTokenProvider,
} from '@/lib/auth/session-token';

jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: { signOut: jest.fn().mockResolvedValue(undefined) },
}));

const { authClient } = require('@/lib/auth/better-auth-client');

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

let consoleErrorSpy: jest.SpyInstance;

async function sawNavigationAttempt(): Promise<boolean> {
  await new Promise((resolve) => setTimeout(resolve, 20));
  return consoleErrorSpy.mock.calls.some((args) =>
    args.some((a) => String(a).includes('Not implemented: navigation')),
  );
}

beforeEach(() => {
  mockFetch.mockReset();
  (authClient.signOut as jest.Mock).mockClear();
  resetSessionExpiredForTesting();
  sessionTokenProvider.clearCache();
  window.sessionStorage.clear();
  window.localStorage.clear();
  consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  window.history.replaceState({}, '', '/workspace/ws-1');
});

afterEach(() => {
  consoleErrorSpy.mockRestore();
  window.history.replaceState({}, '', '/');
});

describe('handleSessionExpired', () => {
  it('records the re-auth flags, signs out, then navigates', async () => {
    await handleSessionExpired();

    expect(window.sessionStorage.getItem('returnUrl')).toBe('/workspace/ws-1');
    expect(window.sessionStorage.getItem('authExpired')).toBe('true');
    expect(authClient.signOut).toHaveBeenCalledTimes(1);
    expect(await sawNavigationAttempt()).toBe(true);
  });

  it('runs the flow once for repeated calls', async () => {
    await Promise.all([handleSessionExpired(), handleSessionExpired()]);
    await handleSessionExpired();

    expect(authClient.signOut).toHaveBeenCalledTimes(1);
  });

  it('clears the shared token cache', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ access_token: 'tok', expires_in: 3600 }),
    });
    await sessionTokenProvider.getToken();
    expect(mockFetch).toHaveBeenCalledTimes(1);

    await handleSessionExpired();
    await sessionTokenProvider.getToken();

    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('only clears the cache when already on the landing page', async () => {
    window.history.replaceState({}, '', '/');

    await handleSessionExpired();

    expect(authClient.signOut).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem('authExpired')).toBeNull();
    expect(await sawNavigationAttempt()).toBe(false);
  });

  it('still signs out and navigates when storage is denied', async () => {
    const setItem = jest
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(() => {
        throw new Error('denied');
      });
    try {
      await handleSessionExpired();

      expect(authClient.signOut).toHaveBeenCalledTimes(1);
      expect(await sawNavigationAttempt()).toBe(true);
    } finally {
      setItem.mockRestore();
    }
  });
});
