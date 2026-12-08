/**
 * Auth0 Provider Example
 *
 * This example shows how to add Auth0 as an authentication provider.
 * Auth0 uses the generic OIDC configuration since it's not a native Better-Auth provider.
 *
 * Setup Instructions:
 * 1. Create an application in your Auth0 Dashboard
 * 2. Choose "Regular Web Applications"
 * 3. Set the allowed callback URL to: https://yourdomain.com/api/auth/callback/auth0
 * 4. Set the allowed logout URL to: https://yourdomain.com/
 * 5. Add the configuration below to your provider registry
 * 6. Set the required environment variables
 */

import { AuthProviderConfig } from '../providers';

export const auth0ProviderExample: AuthProviderConfig = {
  type: 'oidc',
  name: 'auth0',
  displayName: 'Auth0',

  // Environment variables required for this provider
  envVars: {
    clientId: 'NEXT_PUBLIC_AUTH0_CLIENT_ID',
    clientSecret: 'AUTH0_CLIENT_SECRET',
    url: 'NEXT_PUBLIC_AUTH0_DOMAIN', // your-tenant.auth0.com
    realm: 'AUTH0_REALM', // Not used by Auth0, but required by interface
  },

  // Better-Auth genericOAuth configuration
  defaultConfig: {
    realm: '', // Not used by Auth0
    scopes: ['openid', 'profile', 'email'],
    pkce: true, // Auth0 supports PKCE
  },
};

/**
 * Custom Auth0 Configuration
 *
 * Since Auth0 doesn't use realms like Keycloak, you'll need to override
 * the getOidcProvidersConfig function or create a custom configuration:
 */

export const auth0CustomConfig = {
  providerId: 'auth0',
  clientId: process.env.NEXT_PUBLIC_AUTH0_CLIENT_ID!,
  clientSecret: process.env.AUTH0_CLIENT_SECRET!,
  // Auth0's OIDC discovery URL format
  discoveryUrl: `https://${process.env.NEXT_PUBLIC_AUTH0_DOMAIN}/.well-known/openid-configuration`,
  scopes: ['openid', 'profile', 'email'],
  pkce: true,
};

/**
 * Environment Variables (.env):
 *
 * # Auth0
 * NEXT_PUBLIC_AUTH0_CLIENT_ID=your-auth0-client-id
 * AUTH0_CLIENT_SECRET=your-auth0-client-secret
 * NEXT_PUBLIC_AUTH0_DOMAIN=your-tenant.auth0.com
 * AUTH0_ISSUER=https://your-tenant.auth0.com/  # Optional
 */

/**
 * Auth0 Application Settings:
 *
 * 1. Basic Information:
 *    - Name: Your Application Name
 *    - Domain: your-tenant.auth0.com
 *    - Application Type: Regular Web Applications
 *
 * 2. Application URIs:
 *    - Allowed Callback URLs:
 *      - Development: http://localhost:3000/api/auth/callback/auth0
 *      - Production: https://yourdomain.com/api/auth/callback/auth0
 *    - Allowed Logout URLs:
 *      - Development: http://localhost:3000/
 *      - Production: https://yourdomain.com/
 *    - Allowed Web Origins:
 *      - Development: http://localhost:3000
 *      - Production: https://yourdomain.com
 *
 * 3. Advanced Settings > Grant Types:
 *    - Authorization Code: Checked
 *    - Refresh Token: Checked (optional)
 *
 * 4. JWT Settings (under Applications > APIs):
 *    - JSON Web Token Signature Algorithm: RS256
 *    - OIDC Conformant: Enabled
 */

/**
 * Auth0 Tenant Settings:
 *
 * 1. Branding:
 *    - Configure your login page branding
 *    - Upload logo and customize colors
 *
 * 2. Universal Login:
 *    - Experience: New Universal Login (recommended)
 *    - Customize login page if needed
 *
 * 3. Social Connections:
 *    - Enable Google, GitHub, etc. if needed
 *    - Configure social provider credentials
 */

/**
 * Custom Claims and Rules:
 *
 * Auth0 allows custom claims through Rules or Actions:
 */

export const auth0WithCustomClaims = {
  // In your Auth0 tenant, create an Action or Rule to add custom claims:
  /*
  exports.onExecutePostLogin = async (event, api) => {
    const namespace = 'https://yourdomain.com/';
    if (event.authorization) {
      // Add user metadata to token
      api.idToken.setCustomClaim(`${namespace}user_metadata`, event.user.user_metadata);
      api.accessToken.setCustomClaim(`${namespace}user_metadata`, event.user.user_metadata);

      // Add roles/groups
      if (event.user.app_metadata && event.user.app_metadata.roles) {
        api.idToken.setCustomClaim(`${namespace}roles`, event.user.app_metadata.roles);
        api.accessToken.setCustomClaim(`${namespace}roles`, event.user.app_metadata.roles);
      }
    }
  };
  */
};

/**
 * Auth0 with Management API:
 *
 * If you need to interact with Auth0's Management API:
 */

export const auth0ManagementApiConfig = {
  // Machine to Machine application for Management API access
  managementApiClientId: process.env.AUTH0_M2M_CLIENT_ID!,
  managementApiClientSecret: process.env.AUTH0_M2M_CLIENT_SECRET!,
  managementApiAudience: `https://${process.env.NEXT_PUBLIC_AUTH0_DOMAIN}/api/v2/`,
};

/**
 * Multi-tenant Auth0 Setup:
 *
 * For multi-tenant applications with multiple Auth0 tenants:
 */

export const auth0MultiTenantExample = {
  // You can dynamically determine the domain based on the user's organization
  // This would require custom logic in your authentication flow
  getDomainForUser: (userEmail: string) => {
    const domain = userEmail.split('@')[1];
    const tenantMapping: Record<string, string> = {
      'company1.com': 'company1.auth0.com',
      'company2.com': 'company2.auth0.com',
    };
    return tenantMapping[domain] || 'default.auth0.com';
  },
};

/**
 * Auth0 Organizations Feature:
 *
 * If using Auth0 Organizations (B2B feature):
 */

export const auth0OrganizationsConfig = {
  // Add organization parameter to login
  additionalParams: {
    organization: 'org_abc123', // Specific organization
    // or prompt user to select organization
    // organization: 'prompt',
  },
};
