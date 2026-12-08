# Authentication Provider Examples

This directory contains example configurations for adding new authentication providers to the Chat Workbench application.

## Overview

The Chat Workbench uses a centralized provider registry: adding an authentication provider is one registry entry. Each example file shows exactly how to configure a specific provider type.

## Provider Types

### Native Better-Auth Providers

These providers have built-in support in Better-Auth and require minimal configuration:

- **[Microsoft Azure Entra ID](./microsoft.example.ts)** - Enterprise Microsoft authentication
- **Amazon Cognito** - Already configured in the main system
- **GitHub, Google, Discord, etc.** - Follow similar patterns to Microsoft

### Generic OIDC Providers

These providers use the OpenID Connect standard and require the `genericOAuth` plugin:

- **[Auth0](./auth0.example.ts)** - Popular identity platform
- **[Okta](./okta.example.ts)** - Enterprise identity provider
- **[Custom OIDC](./custom-oidc.example.ts)** - Generic template for any OIDC provider
- **Keycloak** - Already configured in the main system

## How to Add a New Provider

### Step 1: Choose Your Provider Type

- **Native Provider**: If Better-Auth has built-in support, use the native configuration
- **OIDC Provider**: If your provider supports OpenID Connect, use the generic OIDC configuration

### Step 2: Add to Provider Registry

Copy the appropriate example and add it to `/ui/lib/auth/providers.ts`:

```typescript
export const AUTH_PROVIDERS: Record<string, AuthProviderConfig> = {
  // ... existing providers

  // Your new provider
  mynewprovider: {
    type: 'native', // or 'oidc'
    name: 'mynewprovider',
    displayName: 'My New Provider',
    envVars: {
      clientId: 'NEXT_PUBLIC_MYNEWPROVIDER_CLIENT_ID',
      clientSecret: 'MYNEWPROVIDER_CLIENT_SECRET',
      // ... other required env vars
    },
    defaultConfig: {
      // ... Better-Auth specific config
    },
  },
};
```

### Step 3: Set Environment Variables

Add the required environment variables to your `.env` file:

```bash
# My New Provider
NEXT_PUBLIC_MYNEWPROVIDER_CLIENT_ID=your-client-id
MYNEWPROVIDER_CLIENT_SECRET=your-client-secret
# ... other variables as needed
```

### Step 4: Test the Configuration

1. Restart your development server
2. The new provider should automatically appear on the login page
3. Test the authentication flow

## Available Examples

### [microsoft.example.ts](./microsoft.example.ts)

Complete setup for Microsoft Azure Entra ID including:

- App registration instructions
- Tenant configuration options
- CIAM support
- Multi-tenant setup

### [okta.example.ts](./okta.example.ts)

Okta enterprise identity provider setup including:

- App integration configuration
- Group-based authorization
- Custom claims setup

### [auth0.example.ts](./auth0.example.ts)

Auth0 identity platform setup (Generic OIDC) including:

- Application configuration
- Custom OIDC discovery setup
- Custom claims and rules
- Multi-tenant support
- Organizations feature

### [custom-oidc.example.ts](./custom-oidc.example.ts)

Generic OIDC provider template including:

- Google Workspace example
- GitLab OIDC example
- Enterprise OIDC example
- Advanced configuration options

## Configuration Notes

The provider configuration has been simplified to focus on the essential elements:

- **type**: Either 'native' (for built-in Better-Auth providers) or 'oidc' (for generic OIDC providers)
- **name**: Internal identifier for the provider
- **displayName**: Human-readable name shown in the UI
- **envVars**: Environment variable mappings for credentials and configuration
- **defaultConfig**: Better-Auth specific configuration options

Previous UI-specific properties (icon, color, description) have been removed as they are not used in the current implementation.

## Troubleshooting

### Provider Not Appearing

1. Check that all required environment variables are set
2. Restart the development server
3. Check the console for configuration errors

### Authentication Fails

1. Verify redirect URIs match exactly in your provider configuration
2. Check that scopes are correct for your provider
3. Ensure PKCE is enabled if supported by your provider
4. Verify client secret is correct

### Token Issues

1. Check that your provider returns standard OIDC claims (sub, email, name)
2. Verify JWT signature validation is working
3. Check token expiration times

## Getting Help

1. Check the [Authentication section](../../../README.md#authentication) of the UI README
2. Review the Better-Auth documentation for your provider type
3. Check your provider's documentation for OIDC/OAuth setup
4. Look at existing working configurations (Keycloak, Cognito) for reference

## Contributing

When adding a new provider example:

1. Include complete setup instructions
2. Provide environment variable examples
3. Document any provider-specific configuration
4. Test with a real provider setup
5. Add troubleshooting notes for common issues
