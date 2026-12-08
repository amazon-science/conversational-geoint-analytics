/**
 * Contract under test — lib/react-query.ts:
 *
 * queryClient (module singleton)
 *   - Default query options: staleTime 5 min, gcTime 10 min, retry 3 EXCEPT for
 *     a "gone" error (never retried), refetchOnWindowFocus false.
 *
 * isGone / httpStatus / pollUnlessGone — the one spelling of "gone":
 *   - isGone is shape-tolerant (`.status`, `.response.status`, NotFoundError)
 *     because the app throws all three shapes.
 *   - pollUnlessGone backs a poll off to a slow re-check on a gone row instead
 *     of stopping, so a transient 404 recovers without a remount.
 *
 * Global 401 handling (wired into BOTH the QueryCache and MutationCache):
 *   - When a query or mutation error carries HTTP status 401 — either as
 *     `error.status` or `error.response.status` (axios-style) — the handler
 *     runs the app's one session-expired flow (lib/auth/session-token):
 *       1. clears the shared token cache (so the next getOrRefreshToken()
 *          re-exchanges instead of reusing a stale token),
 *       2. records the re-auth flags (returnUrl, authExpired) so the landing
 *          page re-authenticates automatically, and
 *       3. navigates the browser to the landing page.
 *   - Errors with any other status (or no status at all) are left alone:
 *     no token-cache clearing, no navigation.
 *
 * Testing notes:
 *   - clearTokenCache's effect is observed through the REAL lib/api/client
 *     token cache: prime it with a mocked fetch, fire the error, then check
 *     whether a subsequent getOrRefreshToken() re-fetches (cache cleared)
 *     or not (cache intact). fetch is the only mocked boundary.
 *   - jsdom 30 locks window.location, so the redirect cannot be stubbed or
 *     read back. jsdom reports the attempted navigation asynchronously via
 *     the virtual console as a "Not implemented: navigation" console.error —
 *     observing that (while console.error is spied) proves the handler
 *     assigned window.location.href.
 */
import { MutationObserver } from '@tanstack/react-query';

import {
  GONE_RECHECK_MS,
  httpStatus,
  isGone,
  pollUnlessGone,
  queryClient,
} from '@/lib/react-query';
import { getOrRefreshToken, clearTokenCache } from '@/lib/api/client';
import { resetSessionExpiredForTesting } from '@/lib/auth/session-token';

// Boundary mock: better-auth network client (the flow signs out).
jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: { signOut: jest.fn().mockResolvedValue(undefined) },
}));

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

function tokenResponse(token: string): Pick<Response, 'ok' | 'status' | 'json'> {
  return {
    ok: true,
    status: 200,
    json: async () => ({ access_token: token, expires_in: 3600 }),
  };
}

// jsdom delivers the "Not implemented: navigation" report on a later
// macrotask; give it a beat, then scan the spy.
async function sawNavigationAttempt(
  errorSpy: jest.SpyInstance,
): Promise<boolean> {
  await new Promise((resolve) => setTimeout(resolve, 20));
  return errorSpy.mock.calls.some((args) =>
    args.some((a) => String(a).includes('Not implemented: navigation')),
  );
}

let queryKeyCounter = 0;

/** Run a query through the real queryClient that rejects with `error`. */
async function failQuery(error: unknown): Promise<void> {
  await expect(
    queryClient.fetchQuery({
      queryKey: ['react-query-test', ++queryKeyCounter],
      queryFn: () => Promise.reject(error),
      retry: false,
    }),
  ).rejects.toBe(error);
}

/** Run a mutation through the real queryClient that rejects with `error`. */
async function failMutation(error: unknown): Promise<void> {
  const observer = new MutationObserver(queryClient, {
    mutationFn: () => Promise.reject(error),
    retry: false,
  });
  await expect(observer.mutate()).rejects.toBe(error);
}

/**
 * Prime the token cache with one exchange, then return how many ADDITIONAL
 * fetches a follow-up getOrRefreshToken() performs (0 = cache intact,
 * 1 = cache was cleared).
 */
async function fetchesAfter(trigger: () => Promise<void>): Promise<number> {
  mockFetch.mockResolvedValue(tokenResponse('cached-token'));
  await getOrRefreshToken();
  expect(mockFetch).toHaveBeenCalledTimes(1);

  await trigger();

  await getOrRefreshToken();
  return mockFetch.mock.calls.length - 1;
}

let consoleErrorSpy: jest.SpyInstance;

beforeEach(() => {
  mockFetch.mockReset();
  clearTokenCache();
  resetSessionExpiredForTesting();
  window.sessionStorage.clear();
  queryClient.clear();
  consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  // Start each test away from '/' so the handler's redirect to '/' is a real
  // navigation jsdom will report (a same-URL assignment would be silent).
  window.history.replaceState({}, '', '/workspaces/ws-1/chat');
});

afterEach(() => {
  consoleErrorSpy.mockRestore();
  window.history.replaceState({}, '', '/');
});

describe('queryClient defaults', () => {
  it('uses a 5 minute stale time and 10 minute gc time', () => {
    const queries = queryClient.getDefaultOptions().queries!;
    expect(queries.staleTime).toBe(5 * 60 * 1000);
    expect(queries.gcTime).toBe(10 * 60 * 1000);
  });

  it('retries failed queries 3 times and does not refetch on window focus', () => {
    const queries = queryClient.getDefaultOptions().queries!;
    const retry = queries.retry as (n: number, e: unknown) => boolean;
    expect(retry(0, { status: 500 })).toBe(true);
    expect(retry(2, { status: 500 })).toBe(true);
    expect(retry(3, { status: 500 })).toBe(false);
    expect(queries.refetchOnWindowFocus).toBe(false);
  });

  it('never retries a gone row — re-asking cannot change the answer', () => {
    // Every 404 used to cost four requests before any interval guard could see
    // it, so a deleted row was asked for 4x per poll.
    const retry = queryClient.getDefaultOptions().queries!.retry as (
      n: number,
      e: unknown,
    ) => boolean;
    expect(retry(0, { status: 404 })).toBe(false);
    expect(retry(0, { response: { status: 404 } })).toBe(false);
  });
});

describe('isGone / httpStatus', () => {
  it('reads a status off either shape the app throws', () => {
    expect(httpStatus({ status: 404 })).toBe(404);
    expect(httpStatus({ response: { status: 500 } })).toBe(500);
    expect(httpStatus(new Error('network down'))).toBeUndefined();
    expect(httpStatus(null)).toBeUndefined();
    expect(httpStatus('boom')).toBeUndefined();
  });

  it('ignores a non-numeric status', () => {
    expect(httpStatus({ status: '404' })).toBeUndefined();
  });

  it('is true for a 404 in either shape and for NotFoundError', () => {
    expect(isGone({ status: 404 })).toBe(true);
    expect(isGone({ response: { status: 404 } })).toBe(true);
    expect(isGone(Object.assign(new Error('missing'), { name: 'NotFoundError' }))).toBe(
      true,
    );
  });

  it('is false for any other failure', () => {
    expect(isGone({ status: 500 })).toBe(false);
    expect(isGone({ status: 403 })).toBe(false);
    expect(isGone(new Error('network down'))).toBe(false);
    expect(isGone(null)).toBe(false);
    expect(isGone(undefined)).toBe(false);
  });
});

describe('pollUnlessGone', () => {
  it('keeps the normal interval while nothing is wrong', () => {
    const interval = pollUnlessGone(15_000);
    expect(interval({ state: { error: null } })).toBe(15_000);
    expect(interval({ state: { error: { status: 500 } } })).toBe(15_000);
  });

  it('backs a gone row off to the slow re-check instead of stopping', () => {
    // Stopping dead bricked the pane: a 404 from a route flap or a
    // workspace-switch race latched the failure until a remount.
    const interval = pollUnlessGone(15_000);
    expect(interval({ state: { error: { status: 404 } } })).toBe(GONE_RECHECK_MS);
    expect(GONE_RECHECK_MS).toBeGreaterThan(15_000);
  });
});

describe('global 401 handling — query errors', () => {
  it('clears the token cache when a query fails with error.status 401', async () => {
    const extraFetches = await fetchesAfter(() => failQuery({ status: 401 }));
    expect(extraFetches).toBe(1);
  });

  it('clears the token cache when the 401 is nested at error.response.status', async () => {
    const extraFetches = await fetchesAfter(() =>
      failQuery({ response: { status: 401 } }),
    );
    expect(extraFetches).toBe(1);
  });

  it('redirects to the landing page on a 401 query error', async () => {
    await failQuery({ status: 401 });
    expect(await sawNavigationAttempt(consoleErrorSpy)).toBe(true);
  });

  it('records the re-auth flags so the landing page re-authenticates', async () => {
    await failQuery({ status: 401 });
    expect(window.sessionStorage.getItem('authExpired')).toBe('true');
    expect(window.sessionStorage.getItem('returnUrl')).toBe(
      '/workspaces/ws-1/chat',
    );
  });

  it('leaves the token cache intact on non-401 query errors', async () => {
    const extraFetches = await fetchesAfter(() => failQuery({ status: 500 }));
    expect(extraFetches).toBe(0);
  });

  it('does not redirect on non-401 query errors', async () => {
    await failQuery({ status: 500 });
    expect(await sawNavigationAttempt(consoleErrorSpy)).toBe(false);
  });

  it('ignores errors that carry no status at all', async () => {
    const extraFetches = await fetchesAfter(() =>
      failQuery(new Error('network down')),
    );
    expect(extraFetches).toBe(0);
    expect(await sawNavigationAttempt(consoleErrorSpy)).toBe(false);
  });
});

describe('global 401 handling — mutation errors', () => {
  it('clears the token cache when a mutation fails with 401', async () => {
    const extraFetches = await fetchesAfter(() =>
      failMutation({ status: 401 }),
    );
    expect(extraFetches).toBe(1);
  });

  it('redirects to the landing page on a 401 mutation error', async () => {
    await failMutation({ response: { status: 401 } });
    expect(await sawNavigationAttempt(consoleErrorSpy)).toBe(true);
  });

  it('leaves the token cache intact on non-401 mutation errors', async () => {
    const extraFetches = await fetchesAfter(() =>
      failMutation({ status: 403 }),
    );
    expect(extraFetches).toBe(0);
    expect(await sawNavigationAttempt(consoleErrorSpy)).toBe(false);
  });
});
