/**
 * Contract of hooks/auth/use-email-validation.ts (useEmailValidation):
 *
 * Debounced (500ms) validation of a typed email against the current auth
 * session. Nothing happens before the debounce elapses; retyping (changing
 * `email`) cancels the pending check.
 *
 * After the debounce:
 * - Email is "checkable" iff it is truthy, contains '@', and is longer than
 *   5 chars. Non-checkable emails => setAuthConflict(false) and nothing else
 *   (no fetch, no setAttemptedEmail).
 * - Authenticated with a user email: case-insensitive comparison.
 *   - Mismatch => setAuthConflict(true) AND setAttemptedEmail(<typed email>).
 *   - Match (any casing) => setAuthConflict(false); attempted email untouched.
 *   - No fetch is made on this path.
 * - Not authenticated (or user email missing) AND the email has a dotted
 *   domain (text after '@' contains '.'): fetches /api/auth/get-session with
 *   credentials included.
 *   - Session email mismatch => window.location.reload() is invoked.
 *   - Session email match, no session user, or non-OK response => no reload.
 *   - Fetch rejection is swallowed (logged), never throws.
 * - Not authenticated and the domain has no '.' => no fetch at all.
 */
import { renderHook } from '@testing-library/react';
import { useEmailValidation } from '@/hooks/auth/use-email-validation';

const mockFetch = jest.fn();
const setAuthConflict = jest.fn();
const setAttemptedEmail = jest.fn();

let logSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;

// jsdom's window.location.reload is non-configurable and cannot be spied on,
// but invoking it makes jsdom emit
// 'Error: Not implemented: navigation (except hash changes)' through
// console.error. We capture console.error and use that emission as the
// observable signal that the hook forced a reload.
function reloadWasTriggered(): boolean {
  return errorSpy.mock.calls.some((call) =>
    call.map(String).join(' ').includes('Not implemented: navigation'),
  );
}

function renderValidation(
  email: string,
  isAuthenticated: boolean,
  user: { email?: string } | null,
) {
  return renderHook(
    (props: {
      email: string;
      isAuthenticated: boolean;
      user: { email?: string } | null;
    }) =>
      useEmailValidation(
        props.email,
        props.isAuthenticated,
        props.user,
        setAuthConflict,
        setAttemptedEmail,
      ),
    { initialProps: { email, isAuthenticated, user } },
  );
}

async function flushDebounce() {
  // Advance past the 500ms debounce and flush the promise chain the hook
  // may have kicked off (fetch().then().then()).
  jest.advanceTimersByTime(500);
  for (let i = 0; i < 5; i += 1) {
    await Promise.resolve();
  }
}

beforeEach(() => {
  jest.useFakeTimers();
  global.fetch = mockFetch as unknown as typeof fetch;
  mockFetch.mockReset();
  setAuthConflict.mockReset();
  setAttemptedEmail.mockReset();
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  logSpy.mockRestore();
  errorSpy.mockRestore();
});

describe('useEmailValidation — debounce', () => {
  it('does nothing before 500ms have elapsed', () => {
    renderValidation('other@example.com', true, { email: 'me@example.com' });

    jest.advanceTimersByTime(499);
    expect(setAuthConflict).not.toHaveBeenCalled();
    expect(setAttemptedEmail).not.toHaveBeenCalled();
  });

  it('cancels the pending check when the email changes (retyping)', async () => {
    const { rerender } = renderValidation('other@example.com', true, {
      email: 'me@example.com',
    });

    jest.advanceTimersByTime(400);
    // User keeps typing — the old timeout must be cancelled.
    rerender({
      email: 'me@example.com',
      isAuthenticated: true,
      user: { email: 'me@example.com' },
    });

    await flushDebounce();

    // Only the final email is evaluated: it matches, so no conflict.
    expect(setAuthConflict).toHaveBeenCalledTimes(1);
    expect(setAuthConflict).toHaveBeenCalledWith(false);
    expect(setAttemptedEmail).not.toHaveBeenCalled();
  });
});

describe('useEmailValidation — non-checkable emails clear the conflict', () => {
  it.each([
    ['empty string', ''],
    ['no @ sign', 'plainaddress'],
    ['too short (<=5 chars)', 'a@b.c'.slice(0, 5)],
  ])('%s => setAuthConflict(false), no fetch', async (_label, email) => {
    renderValidation(email, true, { email: 'me@example.com' });

    await flushDebounce();

    expect(setAuthConflict).toHaveBeenCalledWith(false);
    expect(setAttemptedEmail).not.toHaveBeenCalled();
    expect(mockFetch).not.toHaveBeenCalled();
  });
});

describe('useEmailValidation — authenticated user comparison', () => {
  it('flags a conflict and records the attempted email on mismatch', async () => {
    renderValidation('other@example.com', true, { email: 'me@example.com' });

    await flushDebounce();

    expect(setAuthConflict).toHaveBeenCalledWith(true);
    expect(setAttemptedEmail).toHaveBeenCalledWith('other@example.com');
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('clears the conflict on a case-insensitive match', async () => {
    renderValidation('ME@Example.COM', true, { email: 'me@example.com' });

    await flushDebounce();

    expect(setAuthConflict).toHaveBeenCalledWith(false);
    expect(setAuthConflict).not.toHaveBeenCalledWith(true);
    expect(setAttemptedEmail).not.toHaveBeenCalled();
  });
});

describe('useEmailValidation — session probe when unauthenticated', () => {
  it('only probes the session for a complete email (dotted domain)', async () => {
    renderValidation('someone@nodomain', false, null);

    await flushDebounce();

    expect(mockFetch).not.toHaveBeenCalled();
    // Checkable email but incomplete domain: neither branch fires setters.
    expect(setAuthConflict).not.toHaveBeenCalled();
  });

  it('probes get-session with credentials and reloads on session mismatch', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ user: { email: 'session-user@example.com' } }),
    });

    renderValidation('typed@example.com', false, null);

    await flushDebounce();

    expect(mockFetch).toHaveBeenCalledWith('/api/auth/get-session', {
      credentials: 'include',
    });
    expect(reloadWasTriggered()).toBe(true);
  });

  it('does not reload when the session email matches (case-insensitive)', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ user: { email: 'Typed@Example.com' } }),
    });

    renderValidation('typed@example.com', false, null);

    await flushDebounce();

    expect(mockFetch).toHaveBeenCalled();
    expect(reloadWasTriggered()).toBe(false);
  });

  it('does not reload when there is no session user', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) });

    renderValidation('typed@example.com', false, null);

    await flushDebounce();

    expect(reloadWasTriggered()).toBe(false);
  });

  it('does not reload on a non-OK session response', async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      json: async () => ({ user: { email: 'other@example.com' } }),
    });

    renderValidation('typed@example.com', false, null);

    await flushDebounce();

    expect(reloadWasTriggered()).toBe(false);
  });

  it('swallows fetch errors without throwing', async () => {
    mockFetch.mockRejectedValue(new Error('network down'));

    renderValidation('typed@example.com', false, null);

    await expect(flushDebounce()).resolves.toBeUndefined();
    expect(reloadWasTriggered()).toBe(false);
  });

  it('uses the session probe when authenticated but user email is missing', async () => {
    mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) });

    // isAuthenticated true but user has no email => falls through to the
    // session-probe branch instead of the direct comparison.
    renderValidation('typed@example.com', true, {});

    await flushDebounce();

    expect(mockFetch).toHaveBeenCalledWith('/api/auth/get-session', {
      credentials: 'include',
    });
    expect(setAttemptedEmail).not.toHaveBeenCalled();
  });
});
