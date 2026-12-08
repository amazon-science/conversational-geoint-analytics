/**
 * @jest-environment jsdom
 * @jest-environment-options {"url": "https://app.cloudfront.net/"}
 */

/**
 * Contract under test (lib/auth/providers.ts) — PRODUCTION client context.
 *
 * This suite runs with window.location = https://app.cloudfront.net/ (a
 * non-localhost HTTPS origin whose hostname marks an AWS deployment), which
 * makes the module treat the environment as production, not development:
 *
 * - getAvailableProviders:
 *   - keycloak is NOT defaulted (no development fallback in production).
 *   - With nothing configured, no providers are available even in an AWS
 *     context — cognito's production leniency still requires
 *     NEXT_PUBLIC_COGNITO_CLIENT_ID to be set.
 *   - With NEXT_PUBLIC_COGNITO_CLIENT_ID set, cognito is available.
 *   - Explicitly configured providers (client id present) are available.
 * - isProviderAvailable stays consistent with the above.
 * - getOidcProvidersConfig yields nothing for keycloak without full explicit
 *   config (no development defaults apply), but yields a discovery config
 *   when url/realm/clientId/clientSecret are all provided.
 */

type Providers = typeof import('@/lib/auth/providers');

const AUTH_ENV_KEYS = [
  'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
  'KEYCLOAK_CLIENT_SECRET',
  'NEXT_PUBLIC_KEYCLOAK_URL',
  'NEXT_PUBLIC_KEYCLOAK_REALM',
  'KEYCLOAK_INTERNAL_URL',
  'NEXT_PUBLIC_COGNITO_CLIENT_ID',
  'COGNITO_CLIENT_SECRET',
  'NEXT_PUBLIC_COGNITO_DOMAIN',
  'COGNITO_USER_POOL_ID',
  'COGNITO_REGION',
  'NEXT_PUBLIC_MICROSOFT_CLIENT_ID',
  'MICROSOFT_CLIENT_SECRET',
  'MICROSOFT_TENANT_ID',
  'MICROSOFT_AUTHORITY',
  'OIDC_REQUEST_OFFLINE_ACCESS',
  'AWS_REGION',
  'ECS_CONTAINER_METADATA_URI',
];

describe('lib/auth/providers (production client context: https + cloudfront host)', () => {
  const originalEnv = process.env;
  let providers: Providers;

  const setEnv = (key: string, value: string) => {
    (process.env as Record<string, string | undefined>)[key] = value;
  };

  beforeEach(() => {
    process.env = { ...originalEnv };
    for (const key of AUTH_ENV_KEYS) {
      delete process.env[key];
    }
    setEnv('NODE_ENV', 'test');
    jest.resetModules();
    jest.isolateModules(() => {

      providers = require('@/lib/auth/providers');
    });
  });

  afterAll(() => {
    process.env = originalEnv;
  });

  it('runs on a non-localhost https origin (sanity check)', () => {
    expect(window.location.hostname).toBe('app.cloudfront.net');
    expect(window.location.protocol).toBe('https:');
  });

  describe('getAvailableProviders', () => {
    it('returns no providers when nothing is configured (no keycloak dev default)', () => {
      expect(providers.getAvailableProviders()).toEqual([]);
    });

    it('does not assume cognito in AWS context without its client id', () => {
      // hostname includes cloudfront.net → AWS context, but the leniency
      // still requires NEXT_PUBLIC_COGNITO_CLIENT_ID.
      expect(providers.getAvailableProviders()).not.toContain('cognito');
    });

    it('includes cognito when its client id is configured', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.getAvailableProviders()).toEqual(['cognito']);
    });

    it('includes explicitly configured keycloak and microsoft', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      expect(providers.getAvailableProviders()).toEqual([
        'keycloak',
        'microsoft',
      ]);
    });
  });

  describe('isProviderAvailable', () => {
    it('is false for every provider when nothing is configured', () => {
      expect(providers.isProviderAvailable('keycloak')).toBe(false);
      expect(providers.isProviderAvailable('cognito')).toBe(false);
      expect(providers.isProviderAvailable('microsoft')).toBe(false);
    });
  });

  describe('getOidcProvidersConfig', () => {
    it('yields nothing for keycloak without explicit full configuration', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      // No URL/realm and no development fallbacks → no entry.
      expect(providers.getOidcProvidersConfig()).toEqual([]);
    });

    it('yields a discovery config when keycloak is fully configured', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      setEnv('NEXT_PUBLIC_KEYCLOAK_URL', 'https://kc.prod.example.com');
      setEnv('NEXT_PUBLIC_KEYCLOAK_REALM', 'prod-realm');
      const configs = providers.getOidcProvidersConfig();
      expect(configs).toHaveLength(1);
      expect(configs[0]).toMatchObject({
        providerId: 'keycloak',
        clientId: 'kc-client',
        clientSecret: 'kc-secret',
        discoveryUrl:
          'https://kc.prod.example.com/realms/prod-realm/.well-known/openid-configuration',
      });
    });
  });

  describe('getNativeProvidersConfig', () => {
    it('builds cognito config from env when available in production', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      setEnv('COGNITO_CLIENT_SECRET', 'cog-secret');
      setEnv('NEXT_PUBLIC_COGNITO_DOMAIN', 'auth.prod.example.com');
      const config = providers.getNativeProvidersConfig();
      expect(config.cognito).toEqual({
        clientId: 'cog-client',
        clientSecret: 'cog-secret',
        scope: ['openid', 'profile', 'email'],
        domain: 'auth.prod.example.com',
      });
    });
  });
});
