'use client';

import { useQuery } from '@tanstack/react-query';
import { AUTH_PROVIDERS, getAvailableProviders } from '@/lib/auth/providers';

export interface AuthProviderInfo {
  id: string;
  name: string;
  available: boolean;
  type: 'native' | 'oidc';
}

export function useAuthProviders() {
  const { data: providers = [], isLoading } = useQuery({
    queryKey: ['auth-providers'],
    queryFn: async (): Promise<AuthProviderInfo[]> => {
      try {
        // First try runtime API for most accurate results
        const response = await fetch('/api/auth/providers', {
          method: 'GET',
          headers: {
            'Content-Type': 'application/json',
          },
        });

        if (response.ok) {
          const data = await response.json();
          console.log('Available auth providers from API:', data);

          return data.providers.map(
            (provider: any) => ({
              id: provider.id,
              name: provider.displayName,
              available: provider.available,
              type: provider.type,
            }),
          );
        }

        console.warn(
          'Auth providers API failed, falling back to client-side detection',
        );
      } catch (error) {
        console.warn(
          'Auth providers API error, falling back to client-side detection:',
          error,
        );
      }

      // Fallback to client-side detection
      const availableProviderIds = getAvailableProviders();

      const availableProviders: AuthProviderInfo[] = availableProviderIds.map(
        (providerId) => {
          const config = AUTH_PROVIDERS[providerId];
          return {
            id: providerId,
            name: config.displayName,
            available: true,
            type: config.type,
          };
        },
      );

      console.log(
        'Available auth providers from client-side fallback:',
        availableProviders,
      );
      return availableProviders;
    },
  });

  return {
    providers,
    isLoading,
    hasProviders: providers.length > 0,
    defaultProvider: providers[0]?.id,
  };
}
