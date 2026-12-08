/**
 * Centralized authentication provider registry
 *
 * This file contains all authentication provider configurations in one place,
 * making it extremely easy to add new providers. Each provider includes:
 * - Better-Auth configuration
 * - Environment variable mappings
 * - Default configuration values
 *
 * To add a new provider:
 * 1. Add an entry to AUTH_PROVIDERS below
 * 2. Set the corresponding environment variables
 * 3. The provider will automatically be available in the UI and auth system
 */

import { env } from '@/lib/env';

export type AuthProviderType = 'native' | 'oidc';

export interface AuthProviderConfig {
  type: AuthProviderType;
  name: string;
  displayName: string;

  envVars: {
    clientId: string;
    clientSecret: string;
    [key: string]: string; // Additional provider-specific env vars
  };

  defaultConfig: Record<string, any>;

  // Deliberately no role mapping. Warden owns the claims-to-role decision
  // (src/warden/fangorn/warden/auth/role_mapper.py): Better-Auth POSTs the
  // provider-signed id_token to /account, Warden resolves the role and writes
  // users.role, and the UI reads that back through useUserProfile. A second
  // declaration here would be a fork of a security decision that this package
  // does not make — and the copy that used to live here had already drifted
  // wider than the one that counts.

  // Returns the provider's logout URL with appropriate parameters
  getLogoutUrl?: (params: {
    clientId: string;
    domain?: string;
    realm?: string;
    logoutRedirectUri: string;
    [key: string]: string | undefined; // Allow provider-specific params
  }) => string;
}

/**
 * Authentication provider registry
 *
 * All supported authentication providers with their complete configuration.
 * The system automatically detects available providers based on environment variables.
 */
export const AUTH_PROVIDERS: Record<string, AuthProviderConfig> = {
  /**
   * Keycloak - Generic OIDC Provider
   * Used for local development and custom OIDC setups
   */
  keycloak: {
    type: 'oidc',
    name: 'keycloak',
    displayName: 'Keycloak',
    envVars: {
      clientId: 'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
      clientSecret: 'KEYCLOAK_CLIENT_SECRET',
      url: 'NEXT_PUBLIC_KEYCLOAK_URL',
      realm: 'NEXT_PUBLIC_KEYCLOAK_REALM',
      internalUrl: 'KEYCLOAK_INTERNAL_URL', // For server-side operations in isolated networks
    },
    defaultConfig: {
      realm: 'fangorn',
      scopes: ['openid', 'profile', 'email'],
      pkce: true,
    },
    getLogoutUrl: ({ realm, logoutRedirectUri, clientId, idTokenHint }) => {
      const baseUrl =
        process.env.NEXT_PUBLIC_KEYCLOAK_URL || 'http://localhost:8080';
      const realmName =
        realm || process.env.NEXT_PUBLIC_KEYCLOAK_REALM || 'fangorn';
      const client =
        clientId ||
        process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID ||
        'fangorn-ui';

      const params = new URLSearchParams();
      params.set('post_logout_redirect_uri', logoutRedirectUri);
      if (idTokenHint) {
        params.set('id_token_hint', idTokenHint);
      } else {
        params.set('client_id', client);
      }

      return `${baseUrl}/realms/${realmName}/protocol/openid-connect/logout?${params.toString()}`;
    },
  },

  /**
   * Amazon Cognito - Native Better-Auth Provider
   * Primary provider for production AWS deployments
   */
  cognito: {
    type: 'native',
    name: 'cognito',
    displayName: 'Amazon Cognito',
    envVars: {
      clientId: 'NEXT_PUBLIC_COGNITO_CLIENT_ID',
      clientSecret: 'COGNITO_CLIENT_SECRET',
      domain: 'NEXT_PUBLIC_COGNITO_DOMAIN',
      userPoolId: 'COGNITO_USER_POOL_ID',
      region: 'COGNITO_REGION',
    },
    defaultConfig: {
      scope: ['openid', 'profile', 'email'],
    },
    getLogoutUrl: ({ clientId, domain, logoutRedirectUri }) => {
      const cognitoDomain = domain || process.env.NEXT_PUBLIC_COGNITO_DOMAIN;
      if (!cognitoDomain) {
        console.warn('Cognito domain not configured for logout');
        return '';
      }
      // Remove protocol if present (Cognito domain should not have it)
      const cleanDomain = cognitoDomain.replace(/^https?:\/\//, '');
      // Use logout_uri parameter for simple logout (not redirect_uri which requires OAuth flow)
      return `https://${cleanDomain}/logout?client_id=${clientId}&logout_uri=${encodeURIComponent(logoutRedirectUri)}`;
    },
  },

  /**
   * Microsoft Azure Entra ID - Native Better-Auth Provider
   * Enterprise provider for Microsoft-based organizations
   */
  microsoft: {
    type: 'native',
    name: 'microsoft',
    displayName: 'Microsoft',
    envVars: {
      clientId: 'NEXT_PUBLIC_MICROSOFT_CLIENT_ID',
      clientSecret: 'MICROSOFT_CLIENT_SECRET',
      tenantId: 'MICROSOFT_TENANT_ID',
      authority: 'MICROSOFT_AUTHORITY',
    },
    defaultConfig: {
      tenantId: 'common',
      authority: 'https://login.microsoftonline.com',
      prompt: 'select_account',
    },
    getLogoutUrl: ({ logoutRedirectUri }) => {
      const authority =
        process.env.MICROSOFT_AUTHORITY || 'https://login.microsoftonline.com';
      const tenantId = process.env.MICROSOFT_TENANT_ID || 'common';
      // Microsoft uses post_logout_redirect_uri parameter
      return `${authority}/${tenantId}/oauth2/v2.0/logout?post_logout_redirect_uri=${encodeURIComponent(logoutRedirectUri)}`;
    },
  },
};

/**
 * Get available authentication providers based on environment variables
 * Works in both server-side and client-side contexts with development defaults
 *
 * @returns Array of provider IDs that have the required environment variables set
 */
export function getAvailableProviders(): string[] {
  const available: string[] = [];

  const isDevelopment =
    typeof window !== 'undefined'
      ? window.location.hostname === 'localhost' ||
        window.location.hostname === '127.0.0.1'
      : process.env.NODE_ENV === 'development';

  const isProduction =
    typeof window !== 'undefined'
      ? !isDevelopment && window.location.protocol === 'https:'
      : env.isProductionBuild;

  for (const [providerId, config] of Object.entries(AUTH_PROVIDERS)) {
    let hasClientId = false;
    let hasClientSecret = false;

    if (typeof window !== 'undefined') {
      // Client-side: NEXT_PUBLIC_* values aren't reliably available here
      // (dynamic process.env lookups aren't inlined by Next.js, and runtime
      // values live server-side). The authoritative source is the
      // /api/auth/providers route; this client path is only a best-effort
      // fallback that defers to the environment-specific defaults below.
      hasClientId = !!process.env[config.envVars.clientId];
      // Client secret is server-only, assume available if clientId is present
      hasClientSecret = hasClientId;
    } else {
      // Server-side: check process.env directly
      hasClientId = !!process.env[config.envVars.clientId];
      // For Cognito, client secret is optional (public clients don't have secrets)
      if (providerId === 'cognito') {
        hasClientSecret = true; // Cognito can work without a secret for public clients
      } else {
        hasClientSecret = !!process.env[config.envVars.clientSecret];
      }
    }

    if (isDevelopment && providerId === 'keycloak') {
      // Development defaults for Keycloak (the local k3s realm)
      if (!hasClientId) {
        const otherProviders = Object.keys(AUTH_PROVIDERS).filter(
          (id) => id !== 'keycloak',
        );
        const hasOtherProviders = otherProviders.some((id) => {
          const otherConfig = AUTH_PROVIDERS[id];
          return !!process.env[otherConfig.envVars.clientId];
        });

        // Default to Keycloak in development if no other providers
        if (!hasOtherProviders) {
          hasClientId = true;
          hasClientSecret = true;
        }
      }
    }

    // Production defaults for Cognito (when deployed to AWS)
    if (isProduction && providerId === 'cognito') {
      // In AWS production environments, Cognito is typically the primary provider
      // Environment variables should be set via CDK/ECS, but we can be more lenient
      if (!hasClientId) {
        // Check if this looks like an AWS deployment
        const hasAwsContext =
          typeof window !== 'undefined'
            ? window.location.hostname.includes('amazonaws.com') ||
              window.location.hostname.includes('cloudfront.net')
            : !!process.env.AWS_REGION ||
              !!process.env.ECS_CONTAINER_METADATA_URI;

        if (hasAwsContext) {
          // In AWS context, assume Cognito might be available
          // This is a soft assumption - Better-Auth config will still need actual credentials
          hasClientId = !!process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID;
          hasClientSecret = hasClientId; // Assume secret is available if client ID is set
        }
      }
    }

    if (hasClientId && hasClientSecret) {
      available.push(providerId);
    }
  }

  // Fallback: if no providers detected in development, add Keycloak as default
  if (available.length === 0 && isDevelopment) {
    available.push('keycloak');
  }

  return available;
}

export function getProviderConfig(
  providerId: string,
): AuthProviderConfig | null {
  return AUTH_PROVIDERS[providerId] || null;
}

/**
 * Check if a provider is available (has required env vars)
 * Works in both server-side and client-side contexts with development defaults
 */
export function isProviderAvailable(providerId: string): boolean {
  const config = AUTH_PROVIDERS[providerId];
  if (!config) return false;

  // Use the same logic as getAvailableProviders for consistency
  const available = getAvailableProviders();
  return available.includes(providerId);
}

/**
 * @returns Object suitable for socialProviders in Better-Auth config
 */
export function getNativeProvidersConfig(): Record<string, any> {
  const nativeProviders: Record<string, any> = {};

  for (const [providerId, config] of Object.entries(AUTH_PROVIDERS)) {
    if (config.type === 'native' && isProviderAvailable(providerId)) {
      const providerConfig: Record<string, any> = {
        clientId: process.env[config.envVars.clientId]!,
        ...config.defaultConfig,
      };

      // Only add clientSecret if it exists (Cognito public clients don't have secrets)
      const clientSecret = process.env[config.envVars.clientSecret];
      if (clientSecret) {
        providerConfig.clientSecret = clientSecret;
      }

      for (const [key, envVar] of Object.entries(config.envVars)) {
        if (
          key !== 'clientId' &&
          key !== 'clientSecret' &&
          process.env[envVar]
        ) {
          providerConfig[key] = process.env[envVar];
        }
      }

      nativeProviders[providerId] = providerConfig;
    }
  }

  return nativeProviders;
}

/**
 * Includes development defaults for Keycloak
 *
 * @returns Array suitable for genericOAuth plugin in Better-Auth config
 */
export function getOidcProvidersConfig(): any[] {
  const oidcProviders: any[] = [];
  const isDevelopment = process.env.NODE_ENV === 'development';

  for (const [providerId, config] of Object.entries(AUTH_PROVIDERS)) {
    if (config.type === 'oidc' && isProviderAvailable(providerId)) {
      let baseUrl = process.env[config.envVars.url];
      let realm =
        process.env[config.envVars.realm] || config.defaultConfig.realm;
      let clientId = process.env[config.envVars.clientId];
      let clientSecret = process.env[config.envVars.clientSecret];

      // Development defaults for Keycloak
      if (isDevelopment && providerId === 'keycloak') {
        baseUrl = baseUrl || 'http://localhost:8080';
        realm = realm || 'fangorn';
        clientId = clientId || 'fangorn-ui';
        clientSecret = clientSecret || 'fangorn-ui-secret';
      }

      if (baseUrl && realm && clientId && clientSecret) {
        const scopes = [...config.defaultConfig.scopes];
        // Only request offline_access if the env explicitly enables it
        // (requires Keycloak client to have offline access permission)
        if (process.env.OIDC_REQUEST_OFFLINE_ACCESS === 'true' && !scopes.includes('offline_access')) {
          scopes.push('offline_access');
        }

        // Use internal URL for server-side discovery when available
        // (e.g., in-cluster Keycloak URL vs port-forwarded localhost URL)
        const internalUrl = config.envVars.internalUrl
          ? process.env[config.envVars.internalUrl]
          : undefined;
        const discoveryBaseUrl = internalUrl || baseUrl;

        // Split-horizon DNS for k8s: the browser needs public URLs (localhost:8080)
        // but server-side token exchange needs an internal URL reachable from the pod.
        // When internalUrl is set, skip discoveryUrl and manually specify endpoints
        // so we can use different hosts for browser vs server-side operations.
        const providerConfig: Record<string, unknown> = {
          providerId,
          clientId,
          clientSecret,
          scopes,
          pkce: config.defaultConfig.pkce,
        };

        if (internalUrl && baseUrl && internalUrl !== baseUrl) {
          // Manual endpoint configuration for split-horizon
          const realmPath = `/realms/${realm}/protocol/openid-connect`;
          providerConfig.authorizationUrl = `${baseUrl}${realmPath}/auth`;          // browser redirect
          providerConfig.tokenUrl = `${internalUrl}${realmPath}/token`;             // server-side exchange
          providerConfig.userInfoUrl = `${internalUrl}${realmPath}/userinfo`;       // server-side
          providerConfig.jwksUrl = `${internalUrl}${realmPath}/certs`;              // server-side
          providerConfig.issuer = `${baseUrl}/realms/${realm}`;                     // must match token issuer
        } else {
          // No split-horizon needed — use discovery
          providerConfig.discoveryUrl = `${discoveryBaseUrl}/realms/${realm}/.well-known/openid-configuration`;
        }

        oidcProviders.push(providerConfig as any);
      }
    }
  }

  return oidcProviders;
}

export function isOidcProvider(config: AuthProviderConfig): boolean {
  return config.type === 'oidc';
}
