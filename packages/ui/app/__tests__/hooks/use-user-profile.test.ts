/**
 * Contract of useUserProfile (derived from its export signature and call sites):
 *
 * Given the auth boundary state { user, isLoading } from useAuth():
 * - When user is null/undefined:
 *   - userProfile is null; userId/email/fullName/firstName/lastName are null
 *   - groups is []; role defaults to 'user'; isAdmin is false
 *   - getGreeting() returns plain 'Hello'
 * - When user is present:
 *   - userProfile.id === user.id
 *   - firstName is the first space-separated token of user.name;
 *     lastName is everything after the first token joined by spaces
 *     (empty string for a single-token name; both '' when name is missing)
 *   - email/groups pass through, defaulting to '' / []
 *   - role passes through, defaulting to 'user' when unset
 *   - isAdmin is true iff user.role === 'admin' (not for other roles)
 *   - convenience fields: userId=user.id, email=user.email, fullName=user.name,
 *     firstName/lastName mirror userProfile but null when empty
 *   - getGreeting() addresses the user by first name, falling back to the
 *     email local-part, then 'there'; the salutation depends on local hour:
 *     <12 'Good morning', 12-17 'Good afternoon', >=18 'Good evening'
 * - isLoading passes through from useAuth; error is always null;
 *   refreshToken is always null.
 */

import { renderHook } from '@testing-library/react';

// Mock only the auth boundary (session provider), as other tests do.
let mockUser: Record<string, unknown> | null = null;
let mockIsLoading = false;

jest.mock('@/hooks/auth', () => ({
  useAuth: () => ({ user: mockUser, isLoading: mockIsLoading }),
}));

import { useUserProfile } from '@/hooks/use-user-profile';

const renderProfile = () => renderHook(() => useUserProfile()).result.current;

afterEach(() => {
  mockUser = null;
  mockIsLoading = false;
  jest.useRealTimers();
});

const setHour = (hour: number) => {
  jest.useFakeTimers();
  const d = new Date();
  d.setHours(hour, 30, 0, 0);
  jest.setSystemTime(d);
};

describe('useUserProfile', () => {
  describe('unauthenticated', () => {
    it('returns null profile and safe defaults when there is no user', () => {
      mockUser = null;
      const result = renderProfile();

      expect(result.userProfile).toBeNull();
      expect(result.userId).toBeNull();
      expect(result.email).toBeNull();
      expect(result.fullName).toBeNull();
      expect(result.firstName).toBeNull();
      expect(result.lastName).toBeNull();
      expect(result.groups).toEqual([]);
      expect(result.role).toBe('user');
      expect(result.isAdmin).toBe(false);
      expect(result.error).toBeNull();
      expect(result.refreshToken).toBeNull();
    });

    it('greets with plain "Hello" when there is no user', () => {
      mockUser = null;
      setHour(9); // would be "Good morning" if user branch were taken
      expect(renderProfile().getGreeting()).toBe('Hello');
    });

    it('passes through isLoading from auth', () => {
      mockIsLoading = true;
      expect(renderProfile().isLoading).toBe(true);
      mockIsLoading = false;
      expect(renderProfile().isLoading).toBe(false);
    });
  });

  describe('authenticated profile mapping', () => {
    it('maps a full user into UserProfile fields', () => {
      mockUser = {
        id: 'u-123',
        name: 'Ada King Lovelace',
        email: 'ada@example.com',
        groups: ['analysts', 'admins'],
        role: 'admin',
      };
      const result = renderProfile();

      expect(result.userProfile).toEqual({
        id: 'u-123',
        firstName: 'Ada',
        lastName: 'King Lovelace',
        email: 'ada@example.com',
        groups: ['analysts', 'admins'],
        role: 'admin',
      });
      expect(result.userId).toBe('u-123');
      expect(result.email).toBe('ada@example.com');
      expect(result.fullName).toBe('Ada King Lovelace');
      expect(result.firstName).toBe('Ada');
      expect(result.lastName).toBe('King Lovelace');
      expect(result.groups).toEqual(['analysts', 'admins']);
      expect(result.role).toBe('admin');
    });

    it('handles a single-token name: lastName is empty', () => {
      mockUser = { id: 'u-1', name: 'Cher', email: 'c@x.io' };
      const result = renderProfile();

      expect(result.userProfile?.firstName).toBe('Cher');
      expect(result.userProfile?.lastName).toBe('');
      expect(result.firstName).toBe('Cher');
      // convenience lastName is null when the mapped value is empty
      expect(result.lastName).toBeNull();
    });

    it('defaults name-derived, email, groups, and role fields when absent', () => {
      mockUser = { id: 'u-2' };
      const result = renderProfile();

      expect(result.userProfile).toEqual({
        id: 'u-2',
        firstName: '',
        lastName: '',
        email: '',
        groups: [],
        role: 'user',
      });
      expect(result.role).toBe('user');
      expect(result.groups).toEqual([]);
      expect(result.email).toBeNull();
      expect(result.fullName).toBeNull();
    });

    it('isAdmin is true only for the admin role', () => {
      mockUser = { id: 'u-3', name: 'A B', role: 'admin' };
      expect(renderProfile().isAdmin).toBe(true);

      mockUser = { id: 'u-3', name: 'A B', role: 'editor' };
      const editor = renderProfile();
      expect(editor.isAdmin).toBe(false);
      expect(editor.role).toBe('editor');

      mockUser = { id: 'u-3', name: 'A B' };
      expect(renderProfile().isAdmin).toBe(false);
    });
  });

  describe('getGreeting', () => {
    const user = { id: 'u-9', name: 'Grace Hopper', email: 'gh@navy.mil' };

    it('says good morning before noon', () => {
      mockUser = { ...user };
      setHour(8);
      expect(renderProfile().getGreeting()).toBe('Good morning, Grace');
    });

    it('says good afternoon from noon until 18:00', () => {
      mockUser = { ...user };
      setHour(12);
      expect(renderProfile().getGreeting()).toBe('Good afternoon, Grace');
      setHour(17);
      expect(renderProfile().getGreeting()).toBe('Good afternoon, Grace');
    });

    it('says good evening at 18:00 and later', () => {
      mockUser = { ...user };
      setHour(18);
      expect(renderProfile().getGreeting()).toBe('Good evening, Grace');
      setHour(23);
      expect(renderProfile().getGreeting()).toBe('Good evening, Grace');
    });

    it('falls back to the email local-part when name is missing', () => {
      mockUser = { id: 'u-9', email: 'grace.h@navy.mil' };
      setHour(9);
      expect(renderProfile().getGreeting()).toBe('Good morning, grace.h');
    });

    it('falls back to "there" when name and email are missing', () => {
      mockUser = { id: 'u-9' };
      setHour(9);
      expect(renderProfile().getGreeting()).toBe('Good morning, there');
    });
  });
});
