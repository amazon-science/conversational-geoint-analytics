/**
 * Contract of hooks/auth/use-auto-reauth.ts (useAutoReauth):
 *
 * On mount (and when auth state changes), decides whether to auto-initiate a
 * re-login. Two triggers, both gated on !isAuthenticated && !signingIn:
 *
 * 1. sessionStorage 'reauthProvider' (post-logout OAuth-account-missing flow),
 *    checked only when there is NO ?reauth= URL param:
 *    - The stored key is removed immediately.
 *    - After a 500ms delay: setSigningIn(<provider>) then login(<provider>).
 *    - This path does NOT consult/require the 'authExpired' flag, and it
 *      short-circuits the URL-param branch entirely.
 *
 * 2. URL query param ?reauth=<provider> (session-expired flow):
 *    - Fires ONLY if sessionStorage 'authExpired' === 'true'; the flag is
 *      removed, then setSigningIn(<provider>) and login(<provider>) run
 *      synchronously (no delay).
 *    - Without the authExpired flag, nothing happens (and the flag is the
 *      only thing consumed).
 *
 * Gating: if the user is already authenticated, or a sign-in is already in
 * flight (signingIn set), neither trigger fires and stored state is left
 * intact (reauthProvider is not consumed when a URL param is present or
 * when gated by isAuthenticated/signingIn).
 */
import { renderHook } from '@testing-library/react';
import { useAutoReauth } from '@/hooks/auth/use-auto-reauth';

const login = jest.fn();
const setSigningIn = jest.fn();

let logSpy: jest.SpyInstance;

function setUrl(search: string) {
  window.history.replaceState({}, '', `/${search}`);
}

function renderReauth(isAuthenticated: boolean, signingIn: string | null) {
  return renderHook(() =>
    useAutoReauth(isAuthenticated, signingIn, login, setSigningIn),
  );
}

beforeEach(() => {
  jest.useFakeTimers();
  login.mockReset();
  setSigningIn.mockReset();
  window.sessionStorage.clear();
  setUrl('');
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  logSpy.mockRestore();
});

describe('useAutoReauth — stored reauthProvider (post-logout) flow', () => {
  it('consumes the stored provider and logs in after a 500ms delay', () => {
    window.sessionStorage.setItem('reauthProvider', 'keycloak');

    renderReauth(false, null);

    // Key is consumed immediately, but login is delayed.
    expect(window.sessionStorage.getItem('reauthProvider')).toBeNull();
    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();

    jest.advanceTimersByTime(499);
    expect(login).not.toHaveBeenCalled();

    jest.advanceTimersByTime(1);
    expect(setSigningIn).toHaveBeenCalledWith('keycloak');
    expect(login).toHaveBeenCalledWith('keycloak');
    expect(login).toHaveBeenCalledTimes(1);
  });

  it('does not require the authExpired flag', () => {
    window.sessionStorage.setItem('reauthProvider', 'cognito');
    // authExpired intentionally NOT set.

    renderReauth(false, null);
    jest.advanceTimersByTime(500);

    expect(setSigningIn).toHaveBeenCalledWith('cognito');
    expect(login).toHaveBeenCalledWith('cognito');
  });

  it('is skipped entirely when a ?reauth= URL param is present', () => {
    setUrl('?reauth=keycloak');
    window.sessionStorage.setItem('reauthProvider', 'cognito');
    // No authExpired flag either, so the URL branch also stays quiet.

    renderReauth(false, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();
    // The stored provider must NOT be consumed by the URL-param run.
    expect(window.sessionStorage.getItem('reauthProvider')).toBe('cognito');
  });

  it('fires exactly once (delayed) even when authExpired is also set', () => {
    // The stored-provider branch short-circuits: it must NOT fall through to
    // the authExpired/URL branch and double-fire the login.
    window.sessionStorage.setItem('reauthProvider', 'keycloak');
    window.sessionStorage.setItem('authExpired', 'true');

    renderReauth(false, null);

    // Nothing synchronous — only the delayed invocation.
    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();
    // The authExpired flag is untouched by this branch.
    expect(window.sessionStorage.getItem('authExpired')).toBe('true');

    jest.advanceTimersByTime(500);
    expect(login).toHaveBeenCalledTimes(1);
    expect(setSigningIn).toHaveBeenCalledTimes(1);
    expect(login).toHaveBeenCalledWith('keycloak');
  });

  it('does not fire when already authenticated', () => {
    window.sessionStorage.setItem('reauthProvider', 'keycloak');

    renderReauth(true, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();
    // Left intact for a later unauthenticated visit.
    expect(window.sessionStorage.getItem('reauthProvider')).toBe('keycloak');
  });

  it('does not fire when a sign-in is already in flight', () => {
    window.sessionStorage.setItem('reauthProvider', 'keycloak');

    renderReauth(false, 'keycloak');
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem('reauthProvider')).toBe('keycloak');
  });
});

describe('useAutoReauth — ?reauth= URL param (session expired) flow', () => {
  it('logs in synchronously when authExpired flag is set, consuming the flag', () => {
    setUrl('?reauth=keycloak');
    window.sessionStorage.setItem('authExpired', 'true');

    renderReauth(false, null);

    // No delay on this path.
    expect(setSigningIn).toHaveBeenCalledWith('keycloak');
    expect(login).toHaveBeenCalledWith('keycloak');
    expect(window.sessionStorage.getItem('authExpired')).toBeNull();

    // And no extra delayed invocation sneaks in later.
    jest.advanceTimersByTime(1000);
    expect(login).toHaveBeenCalledTimes(1);
    expect(setSigningIn).toHaveBeenCalledTimes(1);
  });

  it('does nothing without the authExpired flag', () => {
    setUrl('?reauth=keycloak');

    renderReauth(false, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();
  });

  it('does nothing when authExpired has a non-true value', () => {
    setUrl('?reauth=keycloak');
    window.sessionStorage.setItem('authExpired', 'false');

    renderReauth(false, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    // Non-true flag is not consumed.
    expect(window.sessionStorage.getItem('authExpired')).toBe('false');
  });

  it('does not fire when already authenticated even with flag set', () => {
    setUrl('?reauth=keycloak');
    window.sessionStorage.setItem('authExpired', 'true');

    renderReauth(true, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem('authExpired')).toBe('true');
  });

  it('does not fire while a sign-in is in flight even with flag set', () => {
    setUrl('?reauth=cognito');
    window.sessionStorage.setItem('authExpired', 'true');

    renderReauth(false, 'cognito');
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem('authExpired')).toBe('true');
  });
});

describe('useAutoReauth — idle state', () => {
  it('does nothing with no URL param and no stored state', () => {
    renderReauth(false, null);
    jest.advanceTimersByTime(1000);

    expect(login).not.toHaveBeenCalled();
    expect(setSigningIn).not.toHaveBeenCalled();
  });
});
