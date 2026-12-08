/**
 * API endpoint to get available authentication providers
 * This runs server-side and can access all environment variables
 */

import { NextResponse } from 'next/server';
import { getAvailableProviders, AUTH_PROVIDERS } from '@/lib/auth/providers';

export const dynamic = 'force-dynamic';

interface ProviderInfo {
  id: string;
  name: string;
  displayName: string;
  type: 'native' | 'oidc';
  available: boolean;
}

export async function GET() {
  try {
    const availableProviderIds = getAvailableProviders();

    const providers: ProviderInfo[] = availableProviderIds.map((providerId) => {
      const config = AUTH_PROVIDERS[providerId];
      return {
        id: providerId,
        name: config.name,
        displayName: config.displayName,
        type: config.type,
        available: true,
      };
    });

    const debugInfo =
      process.env.NODE_ENV === 'development'
        ? {
            allProviders: Object.keys(AUTH_PROVIDERS),
            availableProviders: availableProviderIds,
            environmentVariables: {
              NODE_ENV: process.env.NODE_ENV,
              // Only show existence of sensitive vars, not their values
              NEXT_PUBLIC_KEYCLOAK_CLIENT_ID:
                !!process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID,
              KEYCLOAK_CLIENT_SECRET: !!process.env.KEYCLOAK_CLIENT_SECRET,
              NEXT_PUBLIC_KEYCLOAK_URL: process.env.NEXT_PUBLIC_KEYCLOAK_URL,
              NEXT_PUBLIC_KEYCLOAK_REALM:
                process.env.NEXT_PUBLIC_KEYCLOAK_REALM,
              NEXT_PUBLIC_COGNITO_CLIENT_ID:
                !!process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID,
              COGNITO_CLIENT_SECRET: !!process.env.COGNITO_CLIENT_SECRET,
              NEXT_PUBLIC_MICROSOFT_CLIENT_ID:
                !!process.env.NEXT_PUBLIC_MICROSOFT_CLIENT_ID,
              MICROSOFT_CLIENT_SECRET: !!process.env.MICROSOFT_CLIENT_SECRET,
            },
          }
        : {};

    return NextResponse.json({
      providers,
      hasProviders: providers.length > 0,
      defaultProvider: providers[0]?.id || null,
      debug: debugInfo,
    });
  } catch (error) {
    console.error('Error getting auth providers:', error);
    return NextResponse.json(
      {
        error: 'Failed to get authentication providers',
        providers: [],
        hasProviders: false,
        defaultProvider: null,
      },
      { status: 500 },
    );
  }
}
