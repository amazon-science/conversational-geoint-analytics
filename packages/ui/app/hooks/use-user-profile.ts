'use client';

import { useAuth } from '@/hooks/auth';

export type UserProfile = {
  id: string;
  firstName: string;
  lastName: string;
  email: string;
  groups: string[];
  role?: string; // From better-auth admin plugin: 'admin' | 'user' | custom roles
};

/**
 * Returns null when the user is not authenticated.
 */
export function useUserProfile() {
  const { user, isLoading } = useAuth();

  const userProfile = user
    ? {
        id: user.id,
        firstName: user.name?.split(' ')[0] || '',
        lastName: user.name?.split(' ').slice(1).join(' ') || '',
        email: user.email || '',
        groups: user.groups || [],
        role: user.role || 'user', // Default to 'user' if no role is set
      }
    : null;

  return {
    userProfile,
    isLoading,
    error: null, // New auth doesn't expose errors
    isAdmin: user?.role === 'admin', // Check if user has admin role
    refreshToken: null, // Not exposed in new auth
    userId: user?.id || null,
    email: user?.email || null,
    fullName: user?.name || null,
    firstName: userProfile?.firstName || null,
    lastName: userProfile?.lastName || null,
    groups: user?.groups || [],
    role: user?.role || 'user',
    getGreeting: () => {
      if (!user) return 'Hello';
      const name =
        user.name?.split(' ')[0] || user.email?.split('@')[0] || 'there';
      const hour = new Date().getHours();
      if (hour < 12) return `Good morning, ${name}`;
      if (hour < 18) return `Good afternoon, ${name}`;
      return `Good evening, ${name}`;
    },
  };
}
