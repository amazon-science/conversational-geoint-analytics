/**
 * @jest-environment jsdom
 * @jest-environment-options {"url": "http://localhost/chat"}
 *
 * The non-root URL matters: the 401 handler redirects to '/', and jsdom only
 * reports a navigation attempt when the target differs from the current URL.
 */

/**
 * CONTRACT under test: lib/auth/better-auth-client.ts
 *
 * Exports `authClient` (a better-auth react client) plus the convenience
 * re-exports `signIn`, `signOut`, `useSession` which must be the exact same
 * references as the corresponding authClient members.
 *
 * Client configuration contract (observable via the better-auth boundary):
 * 1. baseURL: window.location.origin in the browser (this test env).
 * 2. Plugins: adminClient is installed (genericOAuthClient was removed in
 *    better-auth v1.7 — the core client handles signIn.social natively).
 * 3. fetchOptions.credentials === 'include' (cookies ride along).
 * 4. session: refresh enabled with a 5-minute (300s) refresh threshold.
 * 5. onError:
 *    - logs the error;
 *    - for a 401: runs the app's one session-expired flow
 *      (lib/auth/session-token): records returnUrl/authExpired, signs out
 *      and navigates to the landing page's re-auth — WITHOUT wiping
 *      localStorage/sessionStorage, which would erase those flags;
 *    - any non-401 error leaves cookies/storage/location untouched.
 *
 * better-auth is a third-party boundary; we mock it to capture the config
 * and exercise the onError handler — the module's own logic — directly.
 */

// NOTE: uses Jest's injected globals (describe/it/expect/jest) rather than
// importing from '@jest/globals' — importing `jest` interferes with
// babel-plugin-jest-hoist and the jest.mock calls below would not be applied.

// ---- better-auth boundary mocks (capture config, return a fake client) ----

jest.mock('better-auth/react', () => {
  const fakeClient = {
    signIn: { social: jest.fn() },
    signOut: jest.fn(),
    useSession: jest.fn(),
  };
  const capturedConfigs: any[] = [];
  return {
    createAuthClient: (config: any) => {
      capturedConfigs.push(config);
      return fakeClient;
    },
    __capturedConfigs: capturedConfigs,
    __fakeClient: fakeClient,
  };
});

jest.mock('better-auth/client/plugins', () => ({
  adminClient: () => ({ id: 'admin-plugin' }),
}));

// Import AFTER mocks so module init goes through the captured factory
import {
  authClient,
  signIn,
  signOut,
  useSession,
} from '@/lib/auth/better-auth-client';
import { resetSessionExpiredForTesting } from '@/lib/auth/session-token';
import { waitFor } from '@testing-library/react';

const betterAuthReactMock = require('better-auth/react') as {
  __capturedConfigs: any[];
  __fakeClient: {
    signIn: unknown;
    signOut: unknown;
    useSession: unknown;
  };
};
const mockCapturedConfigs = betterAuthReactMock.__capturedConfigs;
const mockFakeClient = betterAuthReactMock.__fakeClient;

// jsdom 30 locks window.location, so the redirect cannot be stubbed or read
// back from location.href. jsdom reports the attempted navigation through the
// virtual console as an asynchronous "Not implemented: navigation" error —
// observing that (while console.error is spied) proves the handler assigned
// window.location.href.
async function sawNavigationAttempt(
  errorSpy: jest.SpyInstance,
): Promise<boolean> {
  // The virtual-console report is delivered on a later macrotask.
  await new Promise((resolve) => setTimeout(resolve, 20));
  return errorSpy.mock.calls.some((args) =>
    args.some((a) => String(a).includes('Not implemented: navigation')),
  );
}

function getConfig() {
  expect(mockCapturedConfigs).toHaveLength(1);
  return mockCapturedConfigs[0];
}

function clearAllCookies() {
  document.cookie.split(';').forEach((c) => {
    const name = c.split('=')[0]?.trim();
    if (name) {
      document.cookie = `${name}=;expires=${new Date(0).toUTCString()};path=/`;
    }
  });
}

describe('better-auth-client module exports', () => {
  it('exposes the created client and re-exports its members by reference', () => {
    expect(authClient).toBe(mockFakeClient);
    expect(signIn).toBe(mockFakeClient.signIn);
    expect(signOut).toBe(mockFakeClient.signOut);
    expect(useSession).toBe(mockFakeClient.useSession);
  });
});

describe('better-auth-client configuration', () => {
  it('uses the browser origin as baseURL', () => {
    // jsdom test env default origin (config was captured at import time)
    expect(getConfig().baseURL).toBe('http://localhost');
  });

  it('installs the admin plugin', () => {
    expect(getConfig().plugins).toEqual([
      { id: 'admin-plugin' },
    ]);
  });

  it('includes credentials on fetches and enables session refresh 5 minutes before expiry', () => {
    const config = getConfig();
    expect(config.fetchOptions).toEqual({ credentials: 'include' });
    expect(config.session).toEqual({
      enableRefresh: true,
      refreshThreshold: 300,
    });
  });
});

describe('onError handler', () => {
  let errorSpy: jest.SpiedFunction<typeof console.error>;
  let logSpy: jest.SpiedFunction<typeof console.log>;

  beforeEach(() => {
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    clearAllCookies();
    localStorage.clear();
    sessionStorage.clear();
    resetSessionExpiredForTesting();
    (mockFakeClient.signOut as jest.Mock).mockClear();
  });

  afterEach(() => {
    errorSpy.mockRestore();
    logSpy.mockRestore();
  });

  it('on 401: runs the shared session-expired flow and keeps storage', async () => {
    localStorage.setItem('cached-workspace', 'ws-1');
    localStorage.setItem('lastOAuthProvider', 'cognito');
    sessionStorage.setItem('draft', 'hello');

    getConfig().onError({ status: 401, message: 'Unauthorized' });

    await waitFor(() =>
      expect(mockFakeClient.signOut).toHaveBeenCalledTimes(1),
    );
    expect(await sawNavigationAttempt(errorSpy)).toBe(true);
    // The re-auth flags are written and survive; nothing else is wiped.
    expect(sessionStorage.getItem('authExpired')).toBe('true');
    expect(sessionStorage.getItem('returnUrl')).toBe('/chat');
    expect(localStorage.getItem('cached-workspace')).toBe('ws-1');
    expect(sessionStorage.getItem('draft')).toBe('hello');
  });

  it('on 401: keeps the flags another 401 handler already wrote', async () => {
    // e.g. the token exchange's 401 ran the flow; the sign-out it triggers
    // can 401 too and land here.
    sessionStorage.setItem('authExpired', 'true');
    sessionStorage.setItem('returnUrl', '/workspace/ws-1');

    getConfig().onError({ status: 401, message: 'Unauthorized' });
    await sawNavigationAttempt(errorSpy);

    expect(sessionStorage.getItem('authExpired')).toBe('true');
    expect(sessionStorage.getItem('returnUrl')).not.toBeNull();
  });

  it('on non-401 errors: leaves cookies, storage, and location alone', async () => {
    document.cookie = 'fangorn_session_token=abc123;path=/';
    localStorage.setItem('cached-workspace', 'ws-1');
    sessionStorage.setItem('draft', 'hello');

    getConfig().onError({ status: 500, message: 'Server exploded' });

    expect(document.cookie).toContain('fangorn_session_token=abc123');
    expect(localStorage.getItem('cached-workspace')).toBe('ws-1');
    expect(sessionStorage.getItem('draft')).toBe('hello');
    expect(await sawNavigationAttempt(errorSpy)).toBe(false);
  });

  it('logs every error it receives, regardless of status', async () => {
    const err = { status: 503, message: 'unavailable' };
    getConfig().onError(err);
    expect(errorSpy).toHaveBeenCalledWith('Authentication error:', err);
    // No 401 => no navigation side effect
    expect(await sawNavigationAttempt(errorSpy)).toBe(false);
  });
});
