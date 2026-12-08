/**
 * Contract under test — lib/api/client.ts (auth utilities):
 *
 * isServer()
 *   - Returns true iff `window` is undefined (false under jsdom).
 *
 * getHeaders(contentType?)
 *   - Always returns a Content-Type header (default "application/json",
 *     overridable via argument).
 *   - When a Warden token can be obtained, adds "Authorization: Bearer <token>".
 *   - When token acquisition fails, omits Authorization (does not throw).
 *   - When the workspace store has an active workspace, adds
 *     "X-Fangorn-Workspace: <workspaceId>"; omits it otherwise.
 *
 * getOrRefreshToken()
 *   - Exchanges the session cookie for an execution token by POSTing to
 *     /warden/api/v1/token/sessions with { workspace_id, scope: [user, read,
 *     write, execute, manage] } and credentials included.
 *   - Uses the active workspace id from the workspace store as the cache key,
 *     falling back to "system" when none is active.
 *   - Caches tokens per workspace: repeated calls within the token lifetime
 *     do not re-fetch; switching the active workspace triggers a separate
 *     exchange and separate cache entry.
 *   - Refreshes early: a cached token expiring within 5 minutes is treated
 *     as stale and re-exchanged.
 *   - Deduplicates concurrent refreshes for the same workspace (one fetch
 *     for N simultaneous callers) and allows a later retry after a failure.
 *   - Returns null (never throws) on network errors, non-ok responses, or
 *     malformed response bodies; failures are not cached.
 *   - Retries Warden's fail-closed 503 (bounded), like the SDK provider.
 *   - Shares ONE cache with the SDK's token provider (sessionTokenProvider):
 *     a token minted for either is reused by the other.
 *   - On HTTP 401: runs the app's one session-expired flow — clears the
 *     token cache, records returnUrl = current pathname and authExpired in
 *     sessionStorage, signs out via the auth client, and navigates to
 *     "/?reauth=<lastOAuthProvider, default keycloak>".
 *
 * clearTokenCache()
 *   - Empties the cache so the next getOrRefreshToken re-exchanges.
 */
import { waitFor } from '@testing-library/react';

import {
  isServer,
  getHeaders,
  getOrRefreshToken,
  clearTokenCache,
} from '@/lib/api/client';
import { useWorkspaceStore } from '@/lib/store/workspace-slice';
import {
  resetSessionExpiredForTesting,
  sessionTokenProvider,
} from '@/lib/auth/session-token';
import { createAppFangornConfig } from '@/lib/sdk/config';

// Boundary mock: better-auth network client (loaded dynamically on 401).
jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: {
    signOut: jest.fn().mockResolvedValue(undefined),
  },
}));


const { authClient } = require('@/lib/auth/better-auth-client');

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

function tokenResponse(
  token: string,
  expiresIn = 3600,
): Pick<Response, 'ok' | 'status' | 'json'> {
  return {
    ok: true,
    status: 200,
    json: async () => ({ access_token: token, expires_in: expiresIn }),
  };
}

function errorResponse(status: number): Pick<Response, 'ok' | 'status' | 'json'> {
  return { ok: false, status, json: async () => ({}) };
}

function setActiveWorkspace(id: string | null) {
  useWorkspaceStore.setState({ activeWorkspaceId: id });
}

beforeEach(() => {
  mockFetch.mockReset();
  (authClient.signOut as jest.Mock).mockClear();
  clearTokenCache();
  resetSessionExpiredForTesting();
  setActiveWorkspace(null);
  window.sessionStorage.clear();
  window.localStorage.clear();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('isServer', () => {
  it('returns false in a browser-like (jsdom) environment', () => {
    expect(isServer()).toBe(false);
  });
});

describe('getOrRefreshToken', () => {
  it('exchanges the session for a workspace-scoped token via Warden', async () => {
    setActiveWorkspace('ws-1');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-ws-1'));

    const token = await getOrRefreshToken();

    expect(token).toBe('tok-ws-1');
    const [url, init] = mockFetch.mock.calls[0];
    expect(url).toBe('/warden/api/v1/token/sessions');
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('include');
    expect(JSON.parse(init.body)).toEqual({
      workspace_id: 'ws-1',
      scope: ['user', 'read', 'write', 'execute', 'manage'],
    });
  });

  it('falls back to the "system" workspace when none is active', async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-system'));

    const token = await getOrRefreshToken();

    expect(token).toBe('tok-system');
    expect(JSON.parse(mockFetch.mock.calls[0][1].body).workspace_id).toBe(
      'system',
    );
  });

  it('serves subsequent calls from the cache without re-fetching', async () => {
    setActiveWorkspace('ws-1');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-a'));

    const first = await getOrRefreshToken();
    const second = await getOrRefreshToken();

    expect(first).toBe('tok-a');
    expect(second).toBe('tok-a');
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('keeps distinct token caches per workspace', async () => {
    setActiveWorkspace('ws-a');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-a'));
    const tokenA = await getOrRefreshToken();

    setActiveWorkspace('ws-b');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-b'));
    const tokenB = await getOrRefreshToken();

    // Flip back — must hit the ws-a cache, not fetch again
    setActiveWorkspace('ws-a');
    const tokenAAgain = await getOrRefreshToken();

    expect(tokenA).toBe('tok-a');
    expect(tokenB).toBe('tok-b');
    expect(tokenAAgain).toBe('tok-a');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('re-exchanges when the cached token expires within 5 minutes', async () => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-07-08T00:00:00Z'));
    setActiveWorkspace('ws-exp');

    mockFetch.mockResolvedValueOnce(tokenResponse('tok-old', 3600));
    await getOrRefreshToken();

    // 3400s later the token has 200s left (< 5min margin) → stale
    jest.setSystemTime(new Date('2026-07-08T00:56:40Z'));
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-new', 3600));
    const refreshed = await getOrRefreshToken();

    expect(refreshed).toBe('tok-new');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('does not refresh a token that still has more than 5 minutes left', async () => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-07-08T00:00:00Z'));
    setActiveWorkspace('ws-fresh');

    mockFetch.mockResolvedValueOnce(tokenResponse('tok-fresh', 3600));
    await getOrRefreshToken();

    // 3000s later there are 600s left (> 5min margin) → still fresh
    jest.setSystemTime(new Date('2026-07-08T00:50:00Z'));
    const stillCached = await getOrRefreshToken();

    expect(stillCached).toBe('tok-fresh');
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('deduplicates concurrent refreshes for the same workspace', async () => {
    setActiveWorkspace('ws-concurrent');
    // Keep every fetch pending until both callers are in flight; give each
    // fetch a DIFFERENT token so a broken dedup path yields mismatched tokens.
    const resolvers: Array<(r: unknown) => void> = [];
    mockFetch.mockImplementation(
      () => new Promise((resolve) => resolvers.push(resolve)),
    );

    const p1 = getOrRefreshToken();
    const p2 = getOrRefreshToken();
    // Let both callers pass the dynamic import + in-flight check (macrotask)
    await new Promise((resolve) => setTimeout(resolve, 0));
    resolvers.forEach((resolve, i) => resolve(tokenResponse(`tok-call-${i}`)));

    const [t1, t2] = await Promise.all([p1, p2]);
    expect(t1).toBe('tok-call-0');
    expect(t2).toBe('tok-call-0');
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('returns null on network failure without caching the failure', async () => {
    setActiveWorkspace('ws-err');
    mockFetch.mockRejectedValueOnce(new Error('network down'));

    const failed = await getOrRefreshToken();
    expect(failed).toBeNull();

    // Recovery: a later call retries and succeeds
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-recovered'));
    const recovered = await getOrRefreshToken();
    expect(recovered).toBe('tok-recovered');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('returns null on a non-401 error response', async () => {
    setActiveWorkspace('ws-500');
    mockFetch.mockResolvedValueOnce(errorResponse(500));

    expect(await getOrRefreshToken()).toBeNull();
    expect(authClient.signOut).not.toHaveBeenCalled();
  });

  it('returns null when the response body lacks an access token', async () => {
    setActiveWorkspace('ws-bad-body');
    mockFetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ message: 'no token here' }),
    });

    expect(await getOrRefreshToken()).toBeNull();
  });

  describe('on HTTP 401', () => {
    // jsdom 30 locks window.location, so the final `window.location.href = '/'`
    // assignment cannot be stubbed or read back; jsdom reports the attempted
    // navigation via console.error ("Not implemented: navigation"). We assert
    // the observable pre-navigation contract (sessionStorage reauth state,
    // cache clearing, sign-out) and silence jsdom's navigation noise.
    let consoleErrorSpy: jest.SpyInstance;

    beforeEach(() => {
      consoleErrorSpy = jest
        .spyOn(console, 'error')
        .mockImplementation(() => {});
      window.history.replaceState({}, '', '/workspaces/ws-1/chat');
    });

    afterEach(() => {
      consoleErrorSpy.mockRestore();
      window.history.replaceState({}, '', '/');
    });

    it('records reauth state, clears the cache, and signs the user out', async () => {
      setActiveWorkspace('ws-401');
      window.localStorage.setItem('lastOAuthProvider', 'cognito');
      const getItemSpy = jest.spyOn(Storage.prototype, 'getItem');

      // Prime the cache with a good token first
      mockFetch.mockResolvedValueOnce(tokenResponse('tok-doomed', 60));
      await getOrRefreshToken();

      // Token is within the 5-minute margin, so this call re-exchanges → 401
      mockFetch.mockResolvedValueOnce(errorResponse(401));
      const result = await getOrRefreshToken();

      expect(result).toBeNull();
      expect(window.sessionStorage.getItem('authExpired')).toBe('true');
      expect(window.sessionStorage.getItem('returnUrl')).toBe(
        '/workspaces/ws-1/chat',
      );
      // The re-auth provider comes from lastOAuthProvider (?reauth=cognito).
      expect(getItemSpy).toHaveBeenCalledWith('lastOAuthProvider');
      getItemSpy.mockRestore();

      await waitFor(() => {
        expect(authClient.signOut).toHaveBeenCalled();
      });

      // Cache was cleared — the next call must re-exchange, not reuse tok-doomed
      mockFetch.mockResolvedValueOnce(tokenResponse('tok-after-login'));
      expect(await getOrRefreshToken()).toBe('tok-after-login');
    });

    it('signs out and navigates once even when several 401s arrive', async () => {
      setActiveWorkspace('ws-401-many');
      mockFetch.mockResolvedValue(errorResponse(401));

      await getOrRefreshToken();
      clearTokenCache();
      await getOrRefreshToken();

      await waitFor(() => expect(authClient.signOut).toHaveBeenCalled());
      expect(authClient.signOut).toHaveBeenCalledTimes(1);
    });

    it('does not throw when sign-out itself fails (still attempts redirect)', async () => {
      (authClient.signOut as jest.Mock).mockRejectedValueOnce(
        new Error('signout broke'),
      );
      setActiveWorkspace('ws-401-signout-fail');
      mockFetch.mockResolvedValueOnce(errorResponse(401));

      const result = await getOrRefreshToken();

      expect(result).toBeNull();
      await waitFor(() => expect(authClient.signOut).toHaveBeenCalled());
      // The 401 path still records the reauth state even when sign-out fails
      expect(window.sessionStorage.getItem('authExpired')).toBe('true');
      await new Promise((resolve) => setTimeout(resolve, 20));
      const navigated = consoleErrorSpy.mock.calls.some((args) =>
        args.some((a) => String(a).includes('Not implemented: navigation')),
      );
      expect(navigated).toBe(true);
    });
  });

  it("retries Warden's fail-closed 503 before giving up", async () => {
    setActiveWorkspace('ws-503');
    mockFetch
      .mockResolvedValueOnce(errorResponse(503))
      .mockResolvedValueOnce(tokenResponse('tok-after-503'));

    expect(await getOrRefreshToken()).toBe('tok-after-503');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("shares one token cache with the SDK's token provider", async () => {
    setActiveWorkspace('ws-shared');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-shared'));

    const sdkAuth = createAppFangornConfig('ws-shared').auth;
    expect(await sdkAuth.getToken()).toBe('tok-shared');
    // getHeaders()/getOrRefreshToken() reuse the SDK's token, and vice versa.
    expect(await getOrRefreshToken()).toBe('tok-shared');
    expect(sdkAuth).toBe(sessionTokenProvider);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

describe('getHeaders', () => {
  it('returns JSON content type plus bearer token and workspace header', async () => {
    setActiveWorkspace('ws-h');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-h'));

    const headers = await getHeaders();

    expect(headers).toEqual({
      'Content-Type': 'application/json',
      Authorization: 'Bearer tok-h',
      'X-Fangorn-Workspace': 'ws-h',
    });
  });

  it('honors a custom content type', async () => {
    setActiveWorkspace('ws-h2');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-h2'));

    const headers = await getHeaders('text/plain');

    expect(headers['Content-Type']).toBe('text/plain');
  });

  it('omits Authorization and workspace headers when unavailable', async () => {
    // No active workspace; token exchange fails
    mockFetch.mockRejectedValueOnce(new Error('offline'));

    const headers = await getHeaders();

    expect(headers).toEqual({ 'Content-Type': 'application/json' });
    expect(headers).not.toHaveProperty('Authorization');
    expect(headers).not.toHaveProperty('X-Fangorn-Workspace');
  });
});

describe('clearTokenCache', () => {
  it('forces the next token request to re-exchange', async () => {
    setActiveWorkspace('ws-clear');
    mockFetch.mockResolvedValueOnce(tokenResponse('tok-1'));
    await getOrRefreshToken();

    clearTokenCache();

    mockFetch.mockResolvedValueOnce(tokenResponse('tok-2'));
    const fresh = await getOrRefreshToken();

    expect(fresh).toBe('tok-2');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });
});
