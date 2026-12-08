/**
 * Okta Provider Example
 *
 * This example shows how to add Okta as an authentication provider.
 * Okta uses the generic OIDC configuration since it's not a native Better-Auth provider.
 *
 * Setup Instructions:
 * 1. Create an app integration in your Okta Admin Console
 * 2. Choose "OIDC - OpenID Connect" and "Web Application"
 * 3. Set the sign-in redirect URI to: https://yourdomain.com/api/auth/callback/okta
 * 4. Set the sign-out redirect URI to: https://yourdomain.com/
 * 5. Add the configuration below to your provider registry
 * 6. Set the required environment variables
 */

import { AuthProviderConfig } from '../providers';

export const oktaProviderExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'okta',
  displayName: 'Okta',

  // Environment variables required for this provider
  envVars: {
    clientId: 'NEXT_PUBLIC_OKTA_CLIENT_ID',
    clientSecret: 'OKTA_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_OKTA_URL', // Your Okta domain
    realm: 'OKTA_REALM', // Not used for Okta, but required by interface
  },

  // Better-Auth genericOAuth configuration
  defaultConfig: {
    realm: '', // Not used for Okta
    scopes: ['openid', 'profile', 'email'],
    pkce: true, // Okta supports PKCE
  },
};

/**
 * Custom OIDC Configuration for Okta
 *
 * Since Okta doesn't use realms like Keycloak, you'll need to override
 * the getOidcProvidersConfig function or create a custom configuration:
 */

export const oktaCustomConfig = {
  providerId: 'okta',
  clientId: process.env.NEXT_PUBLIC_OKTA_CLIENT_ID!,
  clientSecret: process.env.OKTA_CLIENT_SECRET!,
  // Okta's OIDC discovery URL format
  discoveryUrl: `${process.env.NEXT_PUBLIC_OKTA_URL}/.well-known/openid-configuration`,
  scopes: ['openid', 'profile', 'email'],
  pkce: true,
};

/**
 * Environment Variables (.env):
 *
 * # Okta
 * NEXT_PUBLIC_OKTA_CLIENT_ID=your-okta-client-id
 * OKTA_CLIENT_SECRET=your-okta-client-secret
 * NEXT_PUBLIC_OKTA_URL=https://your-org.okta.com
 */

/**
 * Okta App Integration Settings:
 *
 * 1. General Settings:
 *    - App integration name: Your App Name
 *    - Grant type: Authorization Code
 *    - Sign-in redirect URIs:
 *      - Development: http://localhost:3000/api/auth/callback/okta
 *      - Production: https://yourdomain.com/api/auth/callback/okta
 *    - Sign-out redirect URIs:
 *      - Development: http://localhost:3000/
 *      - Production: https://yourdomain.com/
 *
 * 2. Assignments:
 *    - Assign to users or groups who should have access
 *    - Configure group claims if using group-based authorization
 *
 * 3. Sign On:
 *    - OpenID Connect ID Token:
 *      - Groups claim filter: Matches regex .* (if you want all groups)
 *      - Groups claim type: Expression
 *      - Groups claim name: groups
 */

/**
 * Advanced Configuration:
 *
 * If you need custom claims or specific Okta features, you can extend the configuration:
 */

export const oktaAdvancedConfig = {
  providerId: 'okta',
  clientId: process.env.NEXT_PUBLIC_OKTA_CLIENT_ID!,
  clientSecret: process.env.OKTA_CLIENT_SECRET!,
  discoveryUrl: `${process.env.NEXT_PUBLIC_OKTA_URL}/.well-known/openid-configuration`,
  scopes: ['openid', 'profile', 'email', 'groups'], // Include groups scope
  pkce: true,
  // Additional parameters for Okta
  additionalParams: {
    // Force prompt for authentication
    prompt: 'login',
    // Specify which identity provider to use (if you have multiple)
    // idp: 'your-idp-id',
  },
};

/**
 * Group-Based Authorization with Okta:
 *
 * To use Okta groups for authorization:
 * 1. Configure groups claim in Okta (see Sign On settings above)
 * 2. Groups will be available in the JWT token under the 'groups' claim
 * 3. Use the groups in your application for role-based access control
 */
