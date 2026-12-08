/**
 * Contract under test (lib/auth/providers.ts), exercised in a browser-like
 * (jsdom) context on localhost — i.e. the "development" client environment.
 * A sibling file (providers.production-context.test.ts) covers the
 * production-hostname client context.
 *
 * - AUTH_PROVIDERS registry exposes keycloak (oidc), cognito (native) and
 *   microsoft (native), each with envVar mappings, defaultConfig and a
 *   getLogoutUrl builder. Deliberately no role mapping — Warden owns the
 *   claims-to-role decision (src/warden/fangorn/warden/auth/role_mapper.py).
 * - getLogoutUrl builders:
 *   - keycloak: `<url>/realms/<realm>/protocol/openid-connect/logout` with
 *     post_logout_redirect_uri always set; id_token_hint when provided,
 *     otherwise client_id; falls back to env vars, then to
 *     localhost:8080 / fangorn / fangorn-ui defaults.
 *   - cognito: `https://<domain>/logout?client_id=...&logout_uri=<encoded>`;
 *     strips a leading http(s):// from the domain; returns '' (and warns)
 *     when no domain is configured anywhere.
 *   - microsoft: `<authority>/<tenant>/oauth2/v2.0/logout?post_logout_redirect_uri=<encoded>`
 *     defaulting to login.microsoftonline.com/common, overridable via
 *     MICROSOFT_AUTHORITY / MICROSOFT_TENANT_ID.
 * - getAvailableProviders (client, localhost => development context):
 *   a provider is available when its clientId env var is set (client secrets
 *   are server-only and assumed present). When no provider is explicitly
 *   configured, keycloak is available as the development default; when any
 *   other provider's clientId is configured, keycloak is NOT defaulted.
 * - getProviderConfig: returns the registry entry or null for unknown ids.
 * - isProviderAvailable: false for unknown ids; otherwise consistent with
 *   getAvailableProviders membership.
 * - getNativeProvidersConfig: for each available native provider, returns
 *   { clientId, ...defaultConfig, [clientSecret], ...extra env-mapped keys };
 *   the clientSecret key is omitted when the secret env var is unset; oidc
 *   providers are never included.
 * - getOidcProvidersConfig: for each available oidc provider with a full
 *   (url, realm, clientId, clientSecret) config, emits a Better-Auth
 *   genericOAuth entry. When NODE_ENV=development, keycloak falls back to
 *   http://localhost:8080 / fangorn / fangorn-ui / fangorn-ui-secret;
 *   otherwise an incompletely-configured keycloak yields no entry.
 *   Adds offline_access to scopes only when OIDC_REQUEST_OFFLINE_ACCESS=true.
 *   When KEYCLOAK_INTERNAL_URL is set and differs from the public URL, emits
 *   manual split-horizon endpoints (authorizationUrl/issuer on the public
 *   URL; token/userinfo/jwks on the internal URL) instead of a discoveryUrl;
 *   otherwise emits a discoveryUrl on the (internal || public) URL.
 * - isOidcProvider: type discriminator on config.type.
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

describe('lib/auth/providers (localhost / development client context)', () => {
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

  describe('AUTH_PROVIDERS registry', () => {
    it('registers keycloak as oidc and cognito/microsoft as native', () => {
      expect(providers.AUTH_PROVIDERS.keycloak.type).toBe('oidc');
      expect(providers.AUTH_PROVIDERS.cognito.type).toBe('native');
      expect(providers.AUTH_PROVIDERS.microsoft.type).toBe('native');
    });

    it('maps clientId env vars per provider', () => {
      expect(providers.AUTH_PROVIDERS.keycloak.envVars.clientId).toBe(
        'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
      );
      expect(providers.AUTH_PROVIDERS.cognito.envVars.clientId).toBe(
        'NEXT_PUBLIC_COGNITO_CLIENT_ID',
      );
      expect(providers.AUTH_PROVIDERS.microsoft.envVars.clientId).toBe(
        'NEXT_PUBLIC_MICROSOFT_CLIENT_ID',
      );
    });

    it('declares no role mapping for any provider', () => {
      // Warden resolves claims to users.role
      // (src/warden/fangorn/warden/auth/role_mapper.py) and /authorize enforces
      // platform_admin_roles behind it. A declaration here would fork that
      // decision, which is how the copy this replaces came to recognise more
      // admin names than the gate does.
      for (const config of Object.values(providers.AUTH_PROVIDERS)) {
        expect(config).not.toHaveProperty('roleMapping');
      }
    });
  });

  describe('keycloak getLogoutUrl', () => {
    it('builds logout URL from env with client_id when no id token hint', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_URL', 'https://kc.example.com');
      const url = providers.AUTH_PROVIDERS.keycloak.getLogoutUrl!({
        clientId: 'my-client',
        realm: 'my-realm',
        logoutRedirectUri: 'https://app.example.com/logged-out',
      });
      const parsed = new URL(url);
      expect(parsed.origin).toBe('https://kc.example.com');
      expect(parsed.pathname).toBe(
        '/realms/my-realm/protocol/openid-connect/logout',
      );
      expect(parsed.searchParams.get('post_logout_redirect_uri')).toBe(
        'https://app.example.com/logged-out',
      );
      expect(parsed.searchParams.get('client_id')).toBe('my-client');
      expect(parsed.searchParams.has('id_token_hint')).toBe(false);
    });

    it('prefers id_token_hint over client_id when provided', () => {
      const url = providers.AUTH_PROVIDERS.keycloak.getLogoutUrl!({
        clientId: 'my-client',
        logoutRedirectUri: 'http://localhost:3000/',
        idTokenHint: 'the-id-token',
      });
      const parsed = new URL(url);
      expect(parsed.searchParams.get('id_token_hint')).toBe('the-id-token');
      expect(parsed.searchParams.has('client_id')).toBe(false);
      expect(parsed.searchParams.get('post_logout_redirect_uri')).toBe(
        'http://localhost:3000/',
      );
    });

    it('falls back to localhost/fangorn/fangorn-ui defaults', () => {
      const url = providers.AUTH_PROVIDERS.keycloak.getLogoutUrl!({
        clientId: '',
        logoutRedirectUri: 'http://localhost:3000/',
      });
      const parsed = new URL(url);
      expect(parsed.origin).toBe('http://localhost:8080');
      expect(parsed.pathname).toBe(
        '/realms/fangorn/protocol/openid-connect/logout',
      );
      expect(parsed.searchParams.get('client_id')).toBe('fangorn-ui');
    });

    it('reads realm and client id from env vars when params are empty', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_REALM', 'env-realm');
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'env-client');
      const url = providers.AUTH_PROVIDERS.keycloak.getLogoutUrl!({
        clientId: '',
        logoutRedirectUri: 'http://localhost:3000/',
      });
      const parsed = new URL(url);
      expect(parsed.pathname).toBe(
        '/realms/env-realm/protocol/openid-connect/logout',
      );
      expect(parsed.searchParams.get('client_id')).toBe('env-client');
    });
  });

  describe('cognito getLogoutUrl', () => {
    it('builds logout URL with client_id and encoded logout_uri', () => {
      const url = providers.AUTH_PROVIDERS.cognito.getLogoutUrl!({
        clientId: 'abc123',
        domain: 'auth.example.com',
        logoutRedirectUri: 'https://app.example.com/bye?x=1',
      });
      expect(url).toBe(
        'https://auth.example.com/logout?client_id=abc123&logout_uri=' +
          encodeURIComponent('https://app.example.com/bye?x=1'),
      );
    });

    it('strips protocol prefix from the domain', () => {
      const url = providers.AUTH_PROVIDERS.cognito.getLogoutUrl!({
        clientId: 'abc123',
        domain: 'https://auth.example.com',
        logoutRedirectUri: 'https://app.example.com/',
      });
      expect(url.startsWith('https://auth.example.com/logout?')).toBe(true);
      expect(url).not.toContain('https://https://');
    });

    it('falls back to NEXT_PUBLIC_COGNITO_DOMAIN env var', () => {
      setEnv('NEXT_PUBLIC_COGNITO_DOMAIN', 'env-domain.example.com');
      const url = providers.AUTH_PROVIDERS.cognito.getLogoutUrl!({
        clientId: 'abc123',
        logoutRedirectUri: 'https://app.example.com/',
      });
      expect(url.startsWith('https://env-domain.example.com/logout?')).toBe(
        true,
      );
    });

    it('returns empty string and warns when no domain is configured', () => {
      const warnSpy = jest
        .spyOn(console, 'warn')
        .mockImplementation(() => {});
      const url = providers.AUTH_PROVIDERS.cognito.getLogoutUrl!({
        clientId: 'abc123',
        logoutRedirectUri: 'https://app.example.com/',
      });
      expect(url).toBe('');
      warnSpy.mockRestore();
    });
  });

  describe('microsoft getLogoutUrl', () => {
    it('defaults to login.microsoftonline.com with common tenant', () => {
      const url = providers.AUTH_PROVIDERS.microsoft.getLogoutUrl!({
        clientId: 'ignored',
        logoutRedirectUri: 'https://app.example.com/bye',
      });
      expect(url).toBe(
        'https://login.microsoftonline.com/common/oauth2/v2.0/logout' +
          '?post_logout_redirect_uri=' +
          encodeURIComponent('https://app.example.com/bye'),
      );
    });

    it('honors MICROSOFT_AUTHORITY and MICROSOFT_TENANT_ID env vars', () => {
      setEnv('MICROSOFT_AUTHORITY', 'https://login.example.us');
      setEnv('MICROSOFT_TENANT_ID', 'tenant-guid');
      const url = providers.AUTH_PROVIDERS.microsoft.getLogoutUrl!({
        clientId: 'ignored',
        logoutRedirectUri: 'https://app.example.com/',
      });
      expect(
        url.startsWith(
          'https://login.example.us/tenant-guid/oauth2/v2.0/logout?',
        ),
      ).toBe(true);
    });
  });

  describe('getAvailableProviders (development client context)', () => {
    it('defaults to keycloak when nothing is configured', () => {
      expect(providers.getAvailableProviders()).toEqual(['keycloak']);
    });

    it('does not default to keycloak when another provider is configured', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.getAvailableProviders()).toEqual(['cognito']);
    });

    it('includes microsoft when its client id is configured', () => {
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      expect(providers.getAvailableProviders()).toEqual(['microsoft']);
    });

    it('keeps explicitly configured keycloak alongside another provider', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.getAvailableProviders()).toEqual([
        'keycloak',
        'cognito',
      ]);
    });
  });

  describe('getProviderConfig', () => {
    it('returns the registry entry for known providers', () => {
      expect(providers.getProviderConfig('cognito')).toBe(
        providers.AUTH_PROVIDERS.cognito,
      );
    });

    it('returns null for unknown providers', () => {
      expect(providers.getProviderConfig('okta')).toBeNull();
    });
  });

  describe('isProviderAvailable', () => {
    it('returns false for unknown providers', () => {
      expect(providers.isProviderAvailable('okta')).toBe(false);
    });

    it('mirrors getAvailableProviders membership', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      expect(providers.isProviderAvailable('cognito')).toBe(true);
      expect(providers.isProviderAvailable('microsoft')).toBe(false);
      expect(providers.isProviderAvailable('keycloak')).toBe(false);
    });
  });

  describe('getNativeProvidersConfig', () => {
    it('returns empty object when no native provider is available', () => {
      // Only the keycloak dev default is active — an oidc provider.
      expect(providers.getNativeProvidersConfig()).toEqual({});
    });

    it('builds cognito config with defaults, extra env vars, and no secret key when unset', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      setEnv('NEXT_PUBLIC_COGNITO_DOMAIN', 'auth.example.com');
      setEnv('COGNITO_REGION', 'us-west-2');
      const config = providers.getNativeProvidersConfig();
      expect(Object.keys(config)).toEqual(['cognito']);
      expect(config.cognito).toEqual({
        clientId: 'cog-client',
        scope: ['openid', 'profile', 'email'],
        domain: 'auth.example.com',
        region: 'us-west-2',
      });
      expect(config.cognito).not.toHaveProperty('clientSecret');
    });

    it('includes clientSecret when the secret env var is set', () => {
      setEnv('NEXT_PUBLIC_COGNITO_CLIENT_ID', 'cog-client');
      setEnv('COGNITO_CLIENT_SECRET', 'shh');
      const config = providers.getNativeProvidersConfig();
      expect(config.cognito.clientSecret).toBe('shh');
    });

    it('includes microsoft with its default tenant and authority', () => {
      setEnv('NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client');
      setEnv('MICROSOFT_CLIENT_SECRET', 'ms-secret');
      const config = providers.getNativeProvidersConfig();
      expect(config.microsoft).toMatchObject({
        clientId: 'ms-client',
        clientSecret: 'ms-secret',
        tenantId: 'common',
        authority: 'https://login.microsoftonline.com',
        prompt: 'select_account',
      });
    });

    it('never includes oidc providers even when keycloak is configured', () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      expect(providers.getNativeProvidersConfig()).toEqual({});
    });
  });

  describe('getOidcProvidersConfig', () => {
    const configureKeycloak = () => {
      setEnv('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'kc-client');
      setEnv('KEYCLOAK_CLIENT_SECRET', 'kc-secret');
      setEnv('NEXT_PUBLIC_KEYCLOAK_URL', 'https://kc.example.com');
      setEnv('NEXT_PUBLIC_KEYCLOAK_REALM', 'my-realm');
    };

    it('yields nothing when keycloak is only partially configured outside development', () => {
      // keycloak is "available" via the dev-context default, but without
      // NODE_ENV=development there are no config fallbacks, so no entry.
      expect(providers.getOidcProvidersConfig()).toEqual([]);
    });

    it('emits a discovery-based config for a fully configured keycloak', () => {
      configureKeycloak();
      const configs = providers.getOidcProvidersConfig();
      expect(configs).toHaveLength(1);
      expect(configs[0]).toEqual({
        providerId: 'keycloak',
        clientId: 'kc-client',
        clientSecret: 'kc-secret',
        scopes: ['openid', 'profile', 'email'],
        pkce: true,
        discoveryUrl:
          'https://kc.example.com/realms/my-realm/.well-known/openid-configuration',
      });
    });

    it('omits offline_access unless OIDC_REQUEST_OFFLINE_ACCESS=true', () => {
      configureKeycloak();
      expect(providers.getOidcProvidersConfig()[0].scopes).not.toContain(
        'offline_access',
      );
      setEnv('OIDC_REQUEST_OFFLINE_ACCESS', 'true');
      expect(providers.getOidcProvidersConfig()[0].scopes).toContain(
        'offline_access',
      );
    });

    it('does not mutate the shared default scopes when adding offline_access', () => {
      configureKeycloak();
      setEnv('OIDC_REQUEST_OFFLINE_ACCESS', 'true');
      providers.getOidcProvidersConfig();
      expect(providers.AUTH_PROVIDERS.keycloak.defaultConfig.scopes).toEqual([
        'openid',
        'profile',
        'email',
      ]);
    });

    it('uses split-horizon manual endpoints when internal URL differs', () => {
      configureKeycloak();
      setEnv('KEYCLOAK_INTERNAL_URL', 'http://keycloak.auth.svc:8080');
      const [config] = providers.getOidcProvidersConfig();
      expect(config.discoveryUrl).toBeUndefined();
      expect(config.authorizationUrl).toBe(
        'https://kc.example.com/realms/my-realm/protocol/openid-connect/auth',
      );
      expect(config.tokenUrl).toBe(
        'http://keycloak.auth.svc:8080/realms/my-realm/protocol/openid-connect/token',
      );
      expect(config.userInfoUrl).toBe(
        'http://keycloak.auth.svc:8080/realms/my-realm/protocol/openid-connect/userinfo',
      );
      expect(config.jwksUrl).toBe(
        'http://keycloak.auth.svc:8080/realms/my-realm/protocol/openid-connect/certs',
      );
      expect(config.issuer).toBe('https://kc.example.com/realms/my-realm');
    });

    it('uses discovery on the internal URL when it matches the public URL', () => {
      configureKeycloak();
      setEnv('KEYCLOAK_INTERNAL_URL', 'https://kc.example.com');
      const [config] = providers.getOidcProvidersConfig();
      expect(config.authorizationUrl).toBeUndefined();
      expect(config.discoveryUrl).toBe(
        'https://kc.example.com/realms/my-realm/.well-known/openid-configuration',
      );
    });

    it('applies development defaults for keycloak when env vars are absent', () => {
      setEnv('NODE_ENV', 'development');
      const configs = providers.getOidcProvidersConfig();
      expect(configs).toHaveLength(1);
      expect(configs[0]).toMatchObject({
        providerId: 'keycloak',
        clientId: 'fangorn-ui',
        clientSecret: 'fangorn-ui-secret',
        discoveryUrl:
          'http://localhost:8080/realms/fangorn/.well-known/openid-configuration',
      });
    });
  });

  describe('type guards', () => {
    it('isOidcProvider matches only oidc configs', () => {
      expect(providers.isOidcProvider(providers.AUTH_PROVIDERS.keycloak)).toBe(
        true,
      );
      expect(providers.isOidcProvider(providers.AUTH_PROVIDERS.cognito)).toBe(
        false,
      );
    });
  });
});
