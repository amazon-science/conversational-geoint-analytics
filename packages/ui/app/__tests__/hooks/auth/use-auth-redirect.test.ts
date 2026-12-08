/**
 * Contract for hooks/auth/use-auth-redirect.ts:
 *
 * useAuthRedirect(isAuthenticated, isLoading, router, login, hasRedirectedRef, showLandingPage):
 * - Does nothing while isLoading.
 * - When authenticated and not yet redirected: sets hasRedirectedRef.current
 *   and calls router.replace('/home') exactly once (ref guards re-runs).
 * - When unauthenticated and the landing page is disabled and not yet
 *   redirected: sets the ref and calls login() once.
 * - Unauthenticated with landing page shown: no redirect and no login.
 *
 * useAdminGuard(isAdmin, isLoading, router):
 * - Pushes '/' when loading has finished and the user is not an admin;
 *   otherwise does nothing.
 *
 * useAuthGuardRedirect(isAuthenticated, isLoading, router):
 * - Navigates the browser into the login flow (window.location.href to the
 *   OAuth start route) when loading has finished and the user is
 *   unauthenticated; otherwise does nothing.
 *
 * useAuthCallback(isAuthenticated, isLoading, user, router, searchParams,
 *                 conflictDetected, setError, setConflictDetected, setAttemptedEmail):
 * - If searchParams has 'error': setError(error) and push '/' after 3s;
 *   nothing else runs.
 * - When authenticated with a user email and sessionStorage
 *   'attemptedAuthEmail' differs from the (lowercased) user email:
 *   setConflictDetected(true), setAttemptedEmail(stored), and NO redirect.
 * - When the attempted email matches: it is removed from sessionStorage and
 *   the normal redirect proceeds.
 * - Authenticated without conflict: push sessionStorage 'returnUrl' (and
 *   remove it) if present, else push '/'.
 * - Not loading and not authenticated (no conflict): setError('Authentication
 *   failed. Please try again.') and push '/' after 3s.
 * - While loading (no error param): nothing happens.
 */

import { renderHook } from '@testing-library/react';
import { act } from 'react';
import type { MutableRefObject } from 'react';
import type { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime';
import type { ReadonlyURLSearchParams } from 'next/navigation';
import {
  useAuthRedirect,
  useAdminGuard,
  useAuthGuardRedirect,
  useAuthCallback,
} from '@/hooks/auth/use-auth-redirect';

function makeRouter() {
  return {
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  } as unknown as AppRouterInstance & {
    push: jest.Mock;
    replace: jest.Mock;
  };
}

const asSearchParams = (search: string) =>
  new URLSearchParams(search) as unknown as ReadonlyURLSearchParams;

describe('useAuthRedirect', () => {
  let router: ReturnType<typeof makeRouter>;
  let login: jest.Mock;
  let ref: MutableRefObject<boolean>;

  beforeEach(() => {
    router = makeRouter();
    login = jest.fn();
    ref = { current: false };
  });

  it('does nothing while loading', () => {
    renderHook(() => useAuthRedirect(true, true, router, login, ref, true));

    expect(router.replace).not.toHaveBeenCalled();
    expect(login).not.toHaveBeenCalled();
    expect(ref.current).toBe(false);
  });

  it('redirects authenticated users to /home once and marks the ref', () => {
    const { rerender } = renderHook(
      ({ loading }: { loading: boolean }) =>
        useAuthRedirect(true, loading, router, login, ref, true),
      { initialProps: { loading: false } },
    );

    expect(router.replace).toHaveBeenCalledTimes(1);
    expect(router.replace).toHaveBeenCalledWith('/home');
    expect(ref.current).toBe(true);

    // Re-running the effect must not redirect again (ref guard)
    rerender({ loading: false });
    expect(router.replace).toHaveBeenCalledTimes(1);
    expect(login).not.toHaveBeenCalled();
  });

  it('triggers IDP login when unauthenticated and landing page is disabled', () => {
    renderHook(() => useAuthRedirect(false, false, router, login, ref, false));

    expect(login).toHaveBeenCalledTimes(1);
    expect(ref.current).toBe(true);
    expect(router.replace).not.toHaveBeenCalled();
  });

  it('does nothing for unauthenticated users when the landing page is shown', () => {
    renderHook(() => useAuthRedirect(false, false, router, login, ref, true));

    expect(login).not.toHaveBeenCalled();
    expect(router.replace).not.toHaveBeenCalled();
    expect(ref.current).toBe(false);
  });

  it('skips login when a redirect already happened', () => {
    ref.current = true;
    renderHook(() => useAuthRedirect(false, false, router, login, ref, false));

    expect(login).not.toHaveBeenCalled();
  });
});

describe('useAdminGuard', () => {
  it('redirects non-admins to / once loading finishes', () => {
    const router = makeRouter();
    renderHook(() => useAdminGuard(false, false, router));

    expect(router.push).toHaveBeenCalledWith('/');
  });

  it('does not redirect while loading', () => {
    const router = makeRouter();
    renderHook(() => useAdminGuard(false, true, router));

    expect(router.push).not.toHaveBeenCalled();
  });

  it('does not redirect admins', () => {
    const router = makeRouter();
    renderHook(() => useAdminGuard(true, false, router));

    expect(router.push).not.toHaveBeenCalled();
  });
});

describe('useAuthGuardRedirect', () => {
  let consoleErrorSpy: jest.SpyInstance;

  // jsdom 30 locks window.location, so the redirect cannot be stubbed or read
  // back. jsdom reports the attempted navigation asynchronously via the virtual
  // console as a "Not implemented: navigation" console.error — observing that
  // proves the hook assigned window.location.href.
  const sawNavigationAttempt = async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
    return consoleErrorSpy.mock.calls.some((args) =>
      args.some((a) => String(a).includes('Not implemented: navigation')),
    );
  };

  beforeEach(() => {
    jest.spyOn(console, 'debug').mockImplementation(() => {});
    consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    // Start away from the login route so the assignment is a real navigation.
    window.history.replaceState({}, '', '/workspace/ws-1');
  });

  afterEach(() => {
    jest.restoreAllMocks();
    window.history.replaceState({}, '', '/');
  });

  it('sends unauthenticated users back through / with a full-page navigation once loading finishes', async () => {
    const router = makeRouter();
    renderHook(() => useAuthGuardRedirect(false, false, router));

    expect(await sawNavigationAttempt()).toBe(true);
    // The proxy must see the request, so this is not client routing.
    expect(router.push).not.toHaveBeenCalled();
  });

  it('targets / so the proxy validates the session, not the OAuth start route', async () => {
    // jsdom only completes same-document navigations: from `/#guard`, a
    // navigation to `/` drops the fragment, while any other path is reported
    // as an unimplemented cross-document navigation and leaves it in place.
    window.history.replaceState({}, '', '/#guard');
    renderHook(() => useAuthGuardRedirect(false, false, makeRouter()));

    expect(await sawNavigationAttempt()).toBe(false);
    expect(window.location.pathname).toBe('/');
    expect(window.location.hash).toBe('');
  });

  it('does not redirect while loading', async () => {
    const router = makeRouter();
    renderHook(() => useAuthGuardRedirect(false, true, router));

    expect(await sawNavigationAttempt()).toBe(false);
  });

  it('does not redirect authenticated users', async () => {
    const router = makeRouter();
    renderHook(() => useAuthGuardRedirect(true, false, router));

    expect(await sawNavigationAttempt()).toBe(false);
  });
});

describe('useAuthCallback', () => {
  let router: ReturnType<typeof makeRouter>;
  let setError: jest.Mock;
  let setConflictDetected: jest.Mock;
  let setAttemptedEmail: jest.Mock;

  const renderCallback = ({
    isAuthenticated = false,
    isLoading = false,
    user = null as { email?: string } | null,
    search = '',
    conflictDetected = false,
  } = {}) =>
    renderHook(() =>
      useAuthCallback(
        isAuthenticated,
        isLoading,
        user,
        router,
        asSearchParams(search),
        conflictDetected,
        setError,
        setConflictDetected,
        setAttemptedEmail,
      ),
    );

  beforeEach(() => {
    jest.useFakeTimers();
    router = makeRouter();
    setError = jest.fn();
    setConflictDetected = jest.fn();
    setAttemptedEmail = jest.fn();
    sessionStorage.clear();
    jest.spyOn(console, 'log').mockImplementation(() => {});
  });

  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  it('surfaces an error query param and redirects home after 3 seconds', () => {
    renderCallback({
      isAuthenticated: true,
      user: { email: 'me@example.com' },
      search: '?error=access_denied',
    });

    expect(setError).toHaveBeenCalledWith('access_denied');
    // Error path short-circuits everything else
    expect(setConflictDetected).not.toHaveBeenCalled();
    expect(router.push).not.toHaveBeenCalled();

    act(() => {
      jest.advanceTimersByTime(3000);
    });
    expect(router.push).toHaveBeenCalledWith('/');
  });

  it('detects an email conflict against the stored attempted email and does not redirect', () => {
    sessionStorage.setItem('attemptedAuthEmail', 'attempted@example.com');

    renderCallback({
      isAuthenticated: true,
      user: { email: 'Actual@Example.com' },
    });

    expect(setConflictDetected).toHaveBeenCalledWith(true);
    expect(setAttemptedEmail).toHaveBeenCalledWith('attempted@example.com');
    expect(router.push).not.toHaveBeenCalled();
    expect(setError).not.toHaveBeenCalled();
    // Attempted email is retained for the conflict UI
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
      'attempted@example.com',
    );
  });

  it('clears the attempted email and redirects home when emails match case-insensitively', () => {
    sessionStorage.setItem('attemptedAuthEmail', 'me@example.com');

    renderCallback({
      isAuthenticated: true,
      user: { email: 'ME@Example.com' },
    });

    expect(setConflictDetected).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
    expect(router.push).toHaveBeenCalledWith('/');
  });

  it('redirects to the stored returnUrl and consumes it', () => {
    sessionStorage.setItem('returnUrl', '/workspaces/ws-1');

    renderCallback({
      isAuthenticated: true,
      user: { email: 'me@example.com' },
    });

    expect(router.push).toHaveBeenCalledWith('/workspaces/ws-1');
    expect(sessionStorage.getItem('returnUrl')).toBeNull();
    expect(setError).not.toHaveBeenCalled();
  });

  it('redirects home when authenticated with no stored returnUrl', () => {
    renderCallback({
      isAuthenticated: true,
      user: { email: 'me@example.com' },
    });

    expect(router.push).toHaveBeenCalledTimes(1);
    expect(router.push).toHaveBeenCalledWith('/');
  });

  it('does not auto-redirect when a conflict has already been detected', () => {
    renderCallback({
      isAuthenticated: true,
      user: { email: 'me@example.com' },
      conflictDetected: true,
    });

    expect(router.push).not.toHaveBeenCalled();
    expect(setError).not.toHaveBeenCalled();
  });

  it('sets a failure error and redirects home after 3s when unauthenticated', () => {
    renderCallback({ isAuthenticated: false });

    expect(setError).toHaveBeenCalledWith(
      'Authentication failed. Please try again.',
    );
    expect(router.push).not.toHaveBeenCalled();

    act(() => {
      jest.advanceTimersByTime(3000);
    });
    expect(router.push).toHaveBeenCalledWith('/');
  });

  it('does nothing while loading with no error param', () => {
    renderCallback({ isLoading: true });

    act(() => {
      jest.advanceTimersByTime(5000);
    });

    expect(setError).not.toHaveBeenCalled();
    expect(router.push).not.toHaveBeenCalled();
    expect(setConflictDetected).not.toHaveBeenCalled();
  });
});
