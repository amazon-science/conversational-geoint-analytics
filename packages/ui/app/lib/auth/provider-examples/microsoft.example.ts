/**
 * Microsoft Azure Entra ID Provider Example
 *
 * This example shows how to add Microsoft as an authentication provider.
 * Microsoft is a native Better-Auth provider with built-in support.
 *
 * Setup Instructions:
 * 1. Register your app in Azure Entra ID (formerly Active Directory)
 * 2. Set the redirect URL to: https://yourdomain.com/api/auth/callback/microsoft
 * 3. Get your Client ID and Client Secret from the app registration
 * 4. Add the configuration below to your provider registry
 * 5. Set the required environment variables
 */

import { AuthProviderConfig } from '../providers';

export const microsoftProviderExample: AuthProviderConfig = {
  type: 'native',
  name: 'microsoft',
  displayName: 'Microsoft',

  // Environment variables required for this provider
  envVars: {
    clientId: 'NEXT_PUBLIC_MICROSOFT_CLIENT_ID',
    clientSecret: 'MICROSOFT_CLIENT_SECRET',
    tenantId: 'MICROSOFT_TENANT_ID', // Optional: defaults to 'common'
    authority: 'MICROSOFT_AUTHORITY', // Optional: defaults to login.microsoftonline.com
  },

  // Better-Auth configuration
  defaultConfig: {
    tenantId: 'common', // 'common' for multi-tenant, specific tenant ID for single-tenant
    authority: 'https://login.microsoftonline.com', // Standard authority
    prompt: 'select_account', // Forces account selection dialog
  },
};

/**
 * Environment Variables (.env):
 *
 * # Microsoft Azure Entra ID
 * NEXT_PUBLIC_MICROSOFT_CLIENT_ID=your-client-id-here
 * MICROSOFT_CLIENT_SECRET=your-client-secret-here
 * MICROSOFT_TENANT_ID=common  # or your specific tenant ID
 * MICROSOFT_AUTHORITY=https://login.microsoftonline.com
 */

/**
 * Azure Entra ID App Registration Settings:
 *
 * 1. Authentication:
 *    - Platform: Web
 *    - Redirect URIs:
 *      - Development: http://localhost:3000/api/auth/callback/microsoft
 *      - Production: https://yourdomain.com/api/auth/callback/microsoft
 *    - Logout URL: https://yourdomain.com/
 *    - Access tokens (used for implicit flows): Checked
 *    - ID tokens (used for implicit and hybrid flows): Checked
 *
 * 2. API Permissions:
 *    - Microsoft Graph:
 *      - openid (Sign in and read user profile)
 *      - profile (View users' basic profile)
 *      - email (View users' email address)
 *    - Grant admin consent if required by your organization
 *
 * 3. Certificates & secrets:
 *    - Create a new client secret
 *    - Copy the secret value (not the ID) to MICROSOFT_CLIENT_SECRET
 *
 * 4. Token configuration (Optional):
 *    - Add optional claims if needed (name, email, etc.)
 */

/**
 * Tenant Configuration Options:
 *
 * - 'common': Multi-tenant app (personal and work accounts)
 * - 'organizations': Work/school accounts only
 * - 'consumers': Personal Microsoft accounts only
 * - '{tenant-id}': Specific tenant/organization only
 */

/**
 * CIAM (Customer Identity and Access Management) Configuration:
 *
 * For CIAM scenarios, use a different authority:
 *
 * defaultConfig: {
 *   tenantId: 'your-tenant-id',
 *   authority: 'https://your-tenant-name.ciamlogin.com',
 *   prompt: 'select_account',
 * }
 */
