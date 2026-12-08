/**
 * Custom OIDC Provider Example
 *
 * This example shows how to add any OIDC-compliant provider as an authentication provider.
 * This template can be used for providers like:
 * - Custom identity servers
 * - Google Workspace
 * - GitLab
 * - Generic OIDC implementations
 *
 * Setup Instructions:
 * 1. Ensure your provider supports OIDC (OpenID Connect)
 * 2. Register your application with the provider
 * 3. Get the OIDC discovery URL (usually /.well-known/openid-configuration)
 * 4. Set the redirect URI to: https://yourdomain.com/api/auth/callback/your-provider
 * 5. Add the configuration below to your provider registry
 * 6. Set the required environment variables
 */

import { AuthProviderConfig } from '../providers';

export const customOidcProviderExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'custom-oidc', // Use your provider's name
  displayName: 'Custom OIDC', // Display name for UI

  // Environment variables required for this provider
  envVars: {
    clientId: 'NEXT_PUBLIC_CUSTOM_OIDC_CLIENT_ID',
    clientSecret: 'CUSTOM_OIDC_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_CUSTOM_OIDC_URL', // Base URL of your OIDC provider
    realm: 'CUSTOM_OIDC_REALM', // Optional: some providers use realms/tenants
  },

  // Better-Auth genericOAuth configuration
  defaultConfig: {
    realm: '', // Set if your provider uses realms
    scopes: ['openid', 'profile', 'email'], // Standard OIDC scopes
    pkce: true, // Enable if your provider supports PKCE
  },
};

/**
 * Environment Variables (.env):
 *
 * # Custom OIDC Provider
 * NEXT_PUBLIC_CUSTOM_OIDC_CLIENT_ID=your-client-id
 * CUSTOM_OIDC_CLIENT_SECRET=your-client-secret
 * NEXT_PUBLIC_CUSTOM_OIDC_URL=https://your-oidc-provider.com
 * CUSTOM_OIDC_REALM=your-realm-or-tenant  # Optional
 */

/**
 * OIDC Provider Requirements:
 *
 * Your OIDC provider must support:
 * 1. OIDC Discovery: /.well-known/openid-configuration endpoint
 * 2. Authorization Code Flow
 * 3. Standard OIDC scopes: openid, profile, email
 * 4. PKCE support (recommended for security)
 *
 * Required endpoints (auto-discovered):
 * - authorization_endpoint
 * - token_endpoint
 * - userinfo_endpoint (optional)
 * - jwks_uri
 * - issuer
 */

/**
 * Common OIDC Provider Examples:
 */

// Google Workspace / Google Identity
export const googleOidcExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'google',
  displayName: 'Google',
  envVars: {
    clientId: 'NEXT_PUBLIC_GOOGLE_CLIENT_ID',
    clientSecret: 'GOOGLE_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_GOOGLE_URL',
    realm: 'GOOGLE_REALM',
  },
  defaultConfig: {
    realm: '', // Google doesn't use realms
    scopes: ['openid', 'profile', 'email'],
    pkce: true,
  },
};

// Custom configuration for Google (since it doesn't use realms)
export const googleCustomConfig = {
  providerId: 'google',
  clientId: process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID!,
  clientSecret: process.env.GOOGLE_CLIENT_SECRET!,
  discoveryUrl: 'https://accounts.google.com/.well-known/openid-configuration',
  scopes: ['openid', 'profile', 'email'],
  pkce: true,
};

// GitLab OIDC
export const gitlabOidcExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'gitlab',
  displayName: 'GitLab',
  envVars: {
    clientId: 'NEXT_PUBLIC_GITLAB_CLIENT_ID',
    clientSecret: 'GITLAB_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_GITLAB_URL', // https://gitlab.com or your self-hosted instance
    realm: 'GITLAB_REALM',
  },
  defaultConfig: {
    realm: '', // GitLab doesn't use realms
    scopes: ['openid', 'profile', 'email'],
    pkce: true,
  },
};

// Generic Enterprise OIDC
export const enterpriseOidcExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'enterprise',
  displayName: 'Enterprise SSO',
  envVars: {
    clientId: 'NEXT_PUBLIC_ENTERPRISE_CLIENT_ID',
    clientSecret: 'ENTERPRISE_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_ENTERPRISE_URL',
    realm: 'ENTERPRISE_REALM',
  },
  defaultConfig: {
    realm: 'default', // Your enterprise realm/tenant
    scopes: ['openid', 'profile', 'email', 'groups'], // Include groups if available
    pkce: true,
  },
};

/**
 * Testing Your OIDC Configuration:
 *
 * 1. Check OIDC Discovery:
 *    curl https://your-provider.com/.well-known/openid-configuration
 *
 * 2. Verify required endpoints are present:
 *    - authorization_endpoint
 *    - token_endpoint
 *    - jwks_uri
 *    - issuer
 *
 * 3. Test authorization URL generation:
 *    Look for PKCE parameters (code_challenge, code_challenge_method)
 *
 * 4. Check token response:
 *    Ensure id_token contains required claims (sub, email, name)
 */

/**
 * Advanced OIDC Configuration:
 *
 * For complex OIDC setups, you might need additional parameters:
 */

export const advancedOidcConfig = {
  providerId: 'advanced-oidc',
  clientId: process.env.NEXT_PUBLIC_ADVANCED_OIDC_CLIENT_ID!,
  clientSecret: process.env.ADVANCED_OIDC_CLIENT_SECRET!,
  discoveryUrl: 'https://your-provider.com/.well-known/openid-configuration',
  scopes: ['openid', 'profile', 'email', 'custom_scope'],
  pkce: true,

  // Additional OAuth parameters
  additionalParams: {
    // Force prompt for authentication
    prompt: 'login',
    // Specify max age for authentication
    max_age: 3600,
    // Request specific claims
    claims: JSON.stringify({
      id_token: {
        email: { essential: true },
        name: { essential: true },
        groups: { essential: false },
      },
    }),
  },

  // Custom token validation
  validateTokens: true,

  // Custom user info mapping
  userInfoMapping: {
    id: 'sub',
    email: 'email',
    name: 'name',
    groups: 'groups', // or 'roles', 'authorities', etc.
  },
};
