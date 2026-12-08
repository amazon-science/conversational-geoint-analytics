/**
 * Contract of hooks/use-user-profile.ts (useUserProfile):
 *
 * Given the authenticated user from useAuth():
 * - userProfile: null when there is no user; otherwise
 *   { id, firstName, lastName, email, groups, role } where
 *   - firstName = first space-separated token of user.name ('' if no name)
 *   - lastName  = the remaining tokens joined by spaces ('' if single token)
 *   - email     = user.email or ''
 *   - groups    = user.groups or []
 *   - role      = user.role, defaulting to 'user'
 * - isLoading mirrors the auth loading flag; error is always null.
 * - isAdmin is true iff user.role === 'admin'.
 * - Convenience fields: userId/email/fullName/firstName/lastName are the
 *   corresponding values or null when absent; groups defaults to [];
 *   role defaults to 'user' (even when logged out).
 * - refreshToken is always null.
 * - getGreeting(): 'Hello' when logged out. When logged in, greets by first
 *   name (falling back to the email local-part, then 'there') with
 *   'Good morning' before 12:00, 'Good afternoon' from 12:00 to 17:59,
 *   and 'Good evening' from 18:00.
 */
import { renderHook } from '@testing-library/react';
import React, { type ReactNode } from 'react';
import { useUserProfile } from '@/hooks/use-user-profile';
import { AuthProvider } from '@/hooks/auth';

// ---- Boundary mock: the Better-Auth network client only ----
const mockUseSession = jest.fn();
jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: {
    signIn: { social: jest.fn() },
    signOut: jest.fn(),
  },
  useSession: () => mockUseSession(),
}));

type FakeUser = {
  id: string;
  name?: string;
  email?: string;
  groups?: string[];
  role?: string;
};

function setSession(user: FakeUser | null, isPending = false) {
  mockUseSession.mockReturnValue({
    data: user ? { user } : null,
    isPending,
    error: null,
  });
}

function Wrapper({ children }: { children: ReactNode }) {
  return <AuthProvider>{children}</AuthProvider>;
}

function renderProfile() {
  return renderHook(() => useUserProfile(), { wrapper: Wrapper });
}

function atHour(hour: number) {
  jest.setSystemTime(new Date(2026, 6, 7, hour, 30, 0));
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  atHour(10);
});

afterEach(() => {
  jest.useRealTimers();
});

describe('useUserProfile when logged out', () => {
  it('returns null profile and safe defaults', () => {
    setSession(null);
    const { result } = renderProfile();

    expect(result.current.userProfile).toBeNull();
    expect(result.current.isLoading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.isAdmin).toBe(false);
    expect(result.current.refreshToken).toBeNull();
    expect(result.current.userId).toBeNull();
    expect(result.current.email).toBeNull();
    expect(result.current.fullName).toBeNull();
    expect(result.current.firstName).toBeNull();
    expect(result.current.lastName).toBeNull();
    expect(result.current.groups).toEqual([]);
    expect(result.current.role).toBe('user');
    expect(result.current.getGreeting()).toBe('Hello');
  });

  it('mirrors the auth loading flag', () => {
    setSession(null, true);
    const { result } = renderProfile();
    expect(result.current.isLoading).toBe(true);
  });
});

describe('useUserProfile when logged in', () => {
  it('maps a full user into the profile shape', () => {
    setSession({
      id: 'u-42',
      name: 'Ana Maria Silva',
      email: 'ana@example.com',
      groups: ['analysts', 'admins'],
      role: 'admin',
    });

    const { result } = renderProfile();

    expect(result.current.userProfile).toEqual({
      id: 'u-42',
      firstName: 'Ana',
      lastName: 'Maria Silva',
      email: 'ana@example.com',
      groups: ['analysts', 'admins'],
      role: 'admin',
    });
    expect(result.current.isAdmin).toBe(true);
    expect(result.current.userId).toBe('u-42');
    expect(result.current.email).toBe('ana@example.com');
    expect(result.current.fullName).toBe('Ana Maria Silva');
    expect(result.current.firstName).toBe('Ana');
    expect(result.current.lastName).toBe('Maria Silva');
    expect(result.current.groups).toEqual(['analysts', 'admins']);
    expect(result.current.role).toBe('admin');
  });

  it('defaults missing name/email/groups/role', () => {
    setSession({ id: 'u-1' });

    const { result } = renderProfile();

    expect(result.current.userProfile).toEqual({
      id: 'u-1',
      firstName: '',
      lastName: '',
      email: '',
      groups: [],
      role: 'user',
    });
    expect(result.current.isAdmin).toBe(false);
    expect(result.current.role).toBe('user');
    // Convenience fields fall back to null when the profile values are empty.
    expect(result.current.firstName).toBeNull();
    expect(result.current.lastName).toBeNull();
    expect(result.current.email).toBeNull();
    expect(result.current.fullName).toBeNull();
  });

  it('single-token names have an empty lastName', () => {
    setSession({ id: 'u-2', name: 'Cher' });
    const { result } = renderProfile();
    expect(result.current.userProfile?.firstName).toBe('Cher');
    expect(result.current.userProfile?.lastName).toBe('');
  });

  it('non-admin roles are not admin', () => {
    setSession({ id: 'u-3', name: 'Bob Ross', role: 'user' });
    const { result } = renderProfile();
    expect(result.current.isAdmin).toBe(false);
  });
});

describe('getGreeting', () => {
  it.each([
    [0, 'Good morning'],
    [11, 'Good morning'],
    [12, 'Good afternoon'],
    [17, 'Good afternoon'],
    [18, 'Good evening'],
    [23, 'Good evening'],
  ])('at hour %i greets with "%s" and the first name', (hour, prefix) => {
    setSession({ id: 'u-5', name: 'Ana Maria Silva' });
    atHour(hour as number);
    const { result } = renderProfile();
    expect(result.current.getGreeting()).toBe(`${prefix}, Ana`);
  });

  it('falls back to the email local-part when there is no name', () => {
    setSession({ id: 'u-6', email: 'dana.k@example.com' });
    atHour(9);
    const { result } = renderProfile();
    expect(result.current.getGreeting()).toBe('Good morning, dana.k');
  });

  it('falls back to "there" when there is no name or email', () => {
    setSession({ id: 'u-7' });
    atHour(20);
    const { result } = renderProfile();
    expect(result.current.getGreeting()).toBe('Good evening, there');
  });
});
