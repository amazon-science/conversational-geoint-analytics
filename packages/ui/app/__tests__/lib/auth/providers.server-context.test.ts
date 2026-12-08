/**
 * @jest-environment ./__tests__/test-env/node-with-dom-stubs.cjs
 */

/**
 * Contract under test (lib/auth/providers.ts) — SERVER-SIDE context.
 *
 * This suite runs in the node jest environment (no `window`), exercising the
 * server-side branch of getAvailableProviders that the jsdom suites cannot
 * reach. Server-side semantics differ from client-side in one crucial way:
 * the client secret is actually checked (client-side it is assumed present
 * whenever the client id is).
 *
 * - keycloak/microsoft require BOTH clientId AND clientSecret env vars to be
 *   considered available (clientId alone is NOT enough).
 * - cognito is special-cased: the secret is optional (public clients), so
 *   NEXT_PUBLIC_COGNITO_CLIENT_ID alone makes it available.
 * - isDevelopment is derived from NODE_ENV === 'development':
 *   - dev + nothing configured => keycloak defaulted.
 *   - dev + another provider configured => keycloak NOT defaulted.
 * - Outside development, nothing configured => no providers at all.
 */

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

type Providers = typeof import('@/lib/auth/providers');

describe('lib/auth/providers (server-side / node context)', () => {
  const originalEnv = process.env;
  let providers: Providers;
  const setEnv = (key: string, value: string) => {
    (process.env as Record<string, string | undefined>)[key] = value;
  };

  const loadModule = () => {
    jest.resetModules();
    jest.isolateModules(() => {
      providers = require('@/lib/auth/providers');
    });
  };

  beforeEach(() => {
    process.env = { ...originalEnv };
    for (const key of AUTH_ENV_KEYS) {
      delete process.env[key];
    }
    setEnv('NODE_ENV', 'test');
    loadModule();
  });

  afterAll(() => {
    process.env = originalEnv;
  });

  it('runs without a window object (sanity check)', () => {
    expect(typeof window).toBe('undefined');
  });

  describe('getAvailableProviders (server-side secret checking)', () => {
    it('does NOT make keycloak available with clientId but no secret', () => {
      // Server-side, unlike client-side, the secret is genuinely required.
      // Kills the mutant `hasClientId || hasClientSecret`.
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      expect(providers.getAvailableProviders()).toEqual([]);
    });

    it('does NOT make microsoft available with clientId but no secret', () => {
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      expect(providers.getAvailableProviders()).toEqual([]);
    });

    it('does NOT make providers available from the secret alone', () => {
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      setEnv('MICROSOFT_CLIENT_SECRET', 'ms-secret');
      expect(providers.getAvailableProviders()).toEqual([]);
    });

    it('makes keycloak/microsoft available when both id and secret are set', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      setEnv('MICROSOFT_CLIENT_SECRET', 'ms-secret');
      expect(providers.getAvailableProviders()).toEqual([
        'keycloak',
        'microsoft',
      ]);
    });

    it('treats the cognito secret as optional (public client)', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.getAvailableProviders()).toEqual(['cognito']);
    });

    it('returns no providers when nothing is configured outside development', () => {
      expect(providers.getAvailableProviders()).toEqual([]);
    });

    it('defaults to keycloak in development when nothing is configured', () => {
      setEnv('NODE_ENV', 'development');
      loadModule();
      expect(providers.getAvailableProviders()).toEqual(['keycloak']);
    });

    it('does not default keycloak in development when another provider has a client id', () => {
      setEnv('NODE_ENV', 'development');
      loadModule();
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.getAvailableProviders()).toEqual(['cognito']);
    });
  });

  describe('getNativeProvidersConfig (server-side)', () => {
    it('excludes microsoft when its secret is missing server-side', () => {
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      expect(providers.getNativeProvidersConfig()).toEqual({});
    });

    it('builds cognito without a clientSecret key when the secret is unset', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      const config = providers.getNativeProvidersConfig();
      expect(Object.keys(config)).toEqual(['cognito']);
      expect(config.cognito.clientId).toBe('cog-client');
      expect(config.cognito).not.toHaveProperty('clientSecret');
    });
  });

  describe('getOidcProvidersConfig (server-side)', () => {
    it('yields nothing when keycloak lacks a secret even with url/realm set', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('NEXT_PUBLIC_KEYCLOAK_URL', 'https://kc.example.com');
      setEnv('NEXT_PUBLIC_KEYCLOAK_REALM', 'my-realm');
      expect(providers.getOidcProvidersConfig()).toEqual([]);
    });
  });
});
