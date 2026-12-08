/**
 * @jest-environment ./__tests__/test-env/node-with-dom-stubs.cjs
 */

/**
 * Server-side contract for lib/auth/providers.ts (no `window`), as consumed by
 * the Better-Auth server config and /api/auth/providers route:
 *
 * - getAvailableProviders():
 *   - development (NODE_ENV=development): keycloak is included by default when
 *     no other provider is explicitly configured, even without env vars.
 *   - outside development: keycloak and microsoft require BOTH client id and
 *     client secret env vars; cognito requires only the client id (public
 *     clients have no secret).
 *   - production + AWS context (AWS_REGION / ECS metadata): cognito is
 *     considered only if NEXT_PUBLIC_COGNITO_CLIENT_ID is actually set.
 *   - no keycloak fallback outside development: empty env → empty list.
 */

const ENV_KEYS = [
  'NODE_ENV',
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
  'AWS_REGION',
  'ECS_CONTAINER_METADATA_URI',
];

const originalEnv = { ...process.env };

function setEnv(overrides: Record<string, string | undefined>) {
  for (const key of ENV_KEYS) {
    delete process.env[key];
  }
  for (const [key, value] of Object.entries(overrides)) {
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
}

function loadProviders() {
  let mod: typeof import('@/lib/auth/providers');
  jest.isolateModules(() => {
    mod = require('@/lib/auth/providers');
  });
  return mod!;
}

afterEach(() => {
  process.env = { ...originalEnv };
});

describe('getAvailableProviders (server-side, node environment)', () => {
  it('defaults to keycloak in development when nothing is configured', () => {
    setEnv({ NODE_ENV: 'development' });
    const { getAvailableProviders } = loadProviders();

    expect(getAvailableProviders()).toEqual(['keycloak']);
  });

  it('skips the keycloak dev default when another provider is explicitly configured', () => {
    setEnv({
      NODE_ENV: 'development',
      NEXT_PUBLIC_COGNITO_CLIENT_ID: 'cog-client',
    });
    const { getAvailableProviders } = loadProviders();

    const available = getAvailableProviders();
    expect(available).toContain('cognito');
    expect(available).not.toContain('keycloak');
  });

  it('requires both client id and secret for keycloak outside development', () => {
    setEnv({
      NODE_ENV: 'production',
      NEXT_PUBLIC_KEYCLOAK_CLIENT_ID: 'kc-client',
    });
    expect(loadProviders().getAvailableProviders()).toEqual([]);

    setEnv({
      NODE_ENV: 'production',
      NEXT_PUBLIC_KEYCLOAK_CLIENT_ID: 'kc-client',
      KEYCLOAK_CLIENT_SECRET: 'kc-secret',
    });
    expect(loadProviders().getAvailableProviders()).toEqual(['keycloak']);
  });

  it('treats the cognito client secret as optional (public clients)', () => {
    setEnv({
      NODE_ENV: 'production',
      NEXT_PUBLIC_COGNITO_CLIENT_ID: 'cog-client',
    });
    const { getAvailableProviders } = loadProviders();

    expect(getAvailableProviders()).toEqual(['cognito']);
  });

  it('requires both client id and secret for microsoft', () => {
    setEnv({
      NODE_ENV: 'production',
      NEXT_PUBLIC_MICROSOFT_CLIENT_ID: 'ms-client',
    });
    expect(loadProviders().getAvailableProviders()).toEqual([]);

    setEnv({
      NODE_ENV: 'production',
      NEXT_PUBLIC_MICROSOFT_CLIENT_ID: 'ms-client',
      MICROSOFT_CLIENT_SECRET: 'ms-secret',
    });
    expect(loadProviders().getAvailableProviders()).toEqual(['microsoft']);
  });

  it('returns no providers in production AWS context when cognito client id is unset', () => {
    setEnv({
      NODE_ENV: 'production',
      AWS_REGION: 'us-east-1',
    });
    const { getAvailableProviders } = loadProviders();

    expect(getAvailableProviders()).toEqual([]);
  });

  it('includes cognito in production AWS context when the client id is set', () => {
    setEnv({
      NODE_ENV: 'production',
      ECS_CONTAINER_METADATA_URI: 'http://169.254.170.2/v3/task',
      NEXT_PUBLIC_COGNITO_CLIENT_ID: 'cog-client',
    });
    const { getAvailableProviders } = loadProviders();

    expect(getAvailableProviders()).toEqual(['cognito']);
  });

  it('returns no providers and no keycloak fallback outside development', () => {
    setEnv({ NODE_ENV: 'production' });
    const { getAvailableProviders } = loadProviders();

    expect(getAvailableProviders()).toEqual([]);
  });
});
