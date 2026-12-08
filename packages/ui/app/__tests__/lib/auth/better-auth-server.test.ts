/**
 * CONTRACT under test: lib/auth/better-auth-server.ts
 *
 * Exports `auth`, a Proxy over a lazily-created better-auth instance.
 *
 * 1. Lazy creation: importing the module must NOT construct the better-auth
 *    instance (no env validation at build time). The first property access
 *    on `auth` constructs it; subsequent accesses reuse the same instance.
 * 2. Proxy semantics: get/has/ownKeys/getOwnPropertyDescriptor all forward
 *    to the underlying instance.
 * 3. Secret handling: JWT_SECRET is required (throws when missing). In real
 *    production (NODE_ENV=production, no FANGORN_LOCAL_DEV) known dev
 *    secrets ("dev-secret", "do-not-use-in-production") and secrets shorter
 *    than 32 chars are rejected; a strong secret is accepted. In dev, weak
 *    secrets are accepted.
 * 4. baseURL resolution: NEXT_PUBLIC_APP_URL > BETTER_AUTH_URL >
 *    http://localhost:3000 (dev only). In real production with neither env
 *    var, no baseURL key is passed (auto-detect).
 * 5. trustedOrigins: union of BETTER_AUTH_TRUSTED_ORIGINS entries (plus
 *    lowercase variants), NEXT_PUBLIC_APP_URL variants (original, lowercase,
 *    trailing slash), ELB-hostname http/https variants when the app URL host
 *    is an *.elb.amazonaws.com hostname, and localhost:3000 in non-secure
 *    (dev) environments. Empty list => trustedOrigins is undefined. An
 *    unparsable app URL must not crash instance creation.
 * 6. CSRF: disableCSRFCheck is set only when insecure transport is allowed
 *    (dev/local); absent in real production.
 * 7. Cookies: prefix "fangorn", session cookies named fangorn_session_token /
 *    fangorn_session_data, sameSite lax, httpOnly, secure + useSecureCookies
 *    tied to production, domain only when COOKIE_DOMAIN is set.
 * 8. Plugins: nextCookies + admin always; genericOAuth only when at least one
 *    OIDC provider is configured (e.g. Keycloak dev defaults in development;
 *    none in production without provider env vars).
 * 9. secondaryStorage: get/set/delete delegate to Valkey with the "auth:" key
 *    prefix — a value set via the config's set() is readable via get() and
 *    gone after delete() (verified through a fake glide client boundary).
 * 10. database: the warden adapter is wired in (adapter id "warden-auth");
 *     advanced.database.generateId returns a non-empty string id.
 * 11. Rate limiting: enabled, using secondary storage, with the security-
 *     mandated stricter rule of max 5 sign-in attempts per 60s window.
 */

// ---- Boundary mocks (third-party framework + network client only) ----

const mockBetterAuth = jest.fn((config: any) => ({
  __isMockAuthInstance: true,
  handler: () => 'mock-handler-result',
  api: { getSession: () => 'mock-session' },
  options: config,
}));

jest.mock('better-auth', () => ({
  betterAuth: (config: any) => mockBetterAuth(config),
}));

jest.mock('better-auth/next-js', () => ({
  nextCookies: () => ({ id: 'next-cookies' }),
}));

jest.mock('better-auth/plugins', () => ({
  admin: (opts: any) => ({ id: 'admin', opts }),
  genericOAuth: (opts: any) => ({ id: 'generic-oauth', opts }),
}));

// Next.js server-only marker (throws outside RSC context)
jest.mock('server-only', () => ({}));

// The repo-wide __mocks__/nanoid.js (ESM workaround) ignores the size
// argument, which would let a `nanoid(21)` -> `nanoid(8)` mutation survive.
// Override with a faithful fake that honors the requested size.
const NANOID_ALPHABET =
  'useandom-26T198340PX75pxJACKVERYMINDBUSHWOLF_GQZbfghjklqvwyzrict';
const mockNanoid = jest.fn((size = 21) => {
  let id = '';
  for (let i = 0; i < size; i++) {
    id += NANOID_ALPHABET[Math.floor(Math.random() * NANOID_ALPHABET.length)];
  }
  return id;
});
jest.mock('nanoid', () => ({
  nanoid: (size?: number) => mockNanoid(size),
}));

// Valkey glide is a network client — replace with an in-memory fake so the
// real ValkeySecondaryStorage code paths run against it.
const mockValkeyData = new Map<string, string>();
const mockFakeGlideClient = {
  get: async (key: string) => mockValkeyData.get(key) ?? null,
  set: async (key: string, value: string) => {
    mockValkeyData.set(key, value);
    return 'OK';
  },
  expire: async (_key: string, _ttl: number) => true,
  del: async (keys: string[]) => {
    let n = 0;
    for (const k of keys) if (mockValkeyData.delete(k)) n++;
    return n;
  },

  getdel: async (key: string) => {
    const value = mockValkeyData.get(key) ?? null;
    mockValkeyData.delete(key);
    return value;
  },
  close: () => undefined,
};

jest.mock('@valkey/valkey-glide', () => ({
  GlideClusterClient: {
    createClient: jest.fn(async () => mockFakeGlideClient),
  },
  GlideClient: {
    createClient: jest.fn(async () => mockFakeGlideClient),
  },
  Logger: { init: jest.fn() },
}));

// ---- Helpers ----

const ENV_KEYS = [
  'NODE_ENV',
  'FANGORN_LOCAL_DEV',
  'JWT_SECRET',
  'NEXT_PUBLIC_APP_URL',
  'BETTER_AUTH_URL',
  'BETTER_AUTH_TRUSTED_ORIGINS',
  'COOKIE_DOMAIN',
  'TOKEN_ENCRYPTION_KEY_ARN',
  'WARDEN_URL',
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
  'OIDC_REQUEST_OFFLINE_ACCESS',
  'ENABLE_TEST_SEED',
  'AWS_REGION',
  'ECS_CONTAINER_METADATA_URI',
];

const STRONG_SECRET = 'a-very-strong-production-secret-with-plenty-of-entropy';

/** Freshly require the module so lazy state and lib/env re-evaluate. */
function loadAuthModule(): { auth: any } {
  let mod: any;
  jest.isolateModules(() => {
    mod = require('@/lib/auth/better-auth-server');
  });
  return mod;
}

/** Load module, trigger lazy init via a property access, return the config
 * object that was handed to betterAuth. */
function createInstanceAndGetConfig(): any {
  const { auth } = loadAuthModule();
  // property access triggers instance creation
  void auth.handler;
  const calls = mockBetterAuth.mock.calls;
  expect(calls.length).toBeGreaterThan(0);
  return calls[calls.length - 1][0];
}

function setEnv(overrides: Record<string, string | undefined>) {
  for (const key of ENV_KEYS) {
    delete process.env[key];
  }
  for (const [k, v] of Object.entries(overrides)) {
    if (v === undefined) {
      delete process.env[k];
    } else {
      (process.env as Record<string, string>)[k] = v;
    }
  }
}

const devEnv = (extra: Record<string, string | undefined> = {}) => ({
  NODE_ENV: 'development',
  JWT_SECRET: 'dev-secret-do-not-use-in-production',
  ...extra,
});

const prodEnv = (extra: Record<string, string | undefined> = {}) => ({
  NODE_ENV: 'production',
  JWT_SECRET: STRONG_SECRET,
  ...extra,
});

describe('better-auth-server', () => {
  const originalEnv = { ...process.env };
  let consoleLogSpy: jest.SpyInstance;
  let consoleWarnSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.clearAllMocks();
    mockValkeyData.clear();
    consoleLogSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    consoleWarnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  });

  afterEach(() => {
    consoleLogSpy.mockRestore();
    consoleWarnSpy.mockRestore();
    process.env = { ...originalEnv };
  });

  describe('lazy instantiation via proxy', () => {
    it('does not create the better-auth instance on import', () => {
      setEnv({ NODE_ENV: 'production' }); // no JWT_SECRET: would throw if eager
      const { auth } = loadAuthModule();
      expect(auth).toBeDefined();
      expect(mockBetterAuth).not.toHaveBeenCalled();
    });

    it('creates the instance on first property access and reuses it after', () => {
      setEnv(devEnv());
      const { auth } = loadAuthModule();

      expect(auth.handler()).toBe('mock-handler-result');
      expect(auth.api.getSession()).toBe('mock-session');
      expect(auth.__isMockAuthInstance).toBe(true);
      expect(mockBetterAuth).toHaveBeenCalledTimes(1);
    });

    it('forwards has / ownKeys / getOwnPropertyDescriptor to the instance', () => {
      setEnv(devEnv());
      const { auth } = loadAuthModule();

      expect('handler' in auth).toBe(true);
      expect('nonexistent_prop' in auth).toBe(false);
      expect(Object.keys(auth)).toEqual(
        expect.arrayContaining(['handler', 'api', 'options']),
      );
      const desc = Object.getOwnPropertyDescriptor(auth, 'handler');
      expect(desc).toBeDefined();
      expect(typeof desc!.value).toBe('function');
      // All of that still uses one shared instance
      expect(mockBetterAuth).toHaveBeenCalledTimes(1);
    });
  });

  describe('JWT secret validation', () => {
    it('throws when JWT_SECRET is missing', () => {
      setEnv({ NODE_ENV: 'development' });
      const { auth } = loadAuthModule();
      expect(() => auth.handler).toThrow('JWT_SECRET must be configured');
    });

    it.each([
      ['dev-secret marker', 'my-dev-secret-that-is-long-enough-here-x'],
      ['do-not-use marker', 'aaaa-do-not-use-in-production-bbbbbbbbbb'],
      ['too short', 'short-but-otherwise-fine'],
    ])(
      'rejects insecure secret in real production (%s)',
      (_label, secret) => {
        setEnv({ NODE_ENV: 'production', JWT_SECRET: secret });
        const { auth } = loadAuthModule();
        expect(() => auth.handler).toThrow(
          'Production requires a secure JWT_SECRET from AWS Secrets Manager',
        );
      },
    );

    it('accepts a strong secret in production and passes it through', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect(config.secret).toBe(STRONG_SECRET);
    });

    it('accepts a weak dev secret when FANGORN_LOCAL_DEV disables secure transport', () => {
      setEnv({
        NODE_ENV: 'production',
        FANGORN_LOCAL_DEV: 'true',
        JWT_SECRET: 'dev-secret',
      });
      const config = createInstanceAndGetConfig();
      expect(config.secret).toBe('dev-secret');
    });

    it('accepts a weak secret in development', () => {
      setEnv(devEnv({ JWT_SECRET: 'dev-secret' }));
      const config = createInstanceAndGetConfig();
      expect(config.secret).toBe('dev-secret');
    });
  });

  describe('baseURL resolution', () => {
    it('prefers NEXT_PUBLIC_APP_URL over BETTER_AUTH_URL', () => {
      setEnv(
        prodEnv({
          NEXT_PUBLIC_APP_URL: 'https://app.example.com',
          BETTER_AUTH_URL: 'https://other.example.com',
        }),
      );
      const config = createInstanceAndGetConfig();
      expect(config.baseURL).toBe('https://app.example.com');
    });

    it('falls back to BETTER_AUTH_URL when app URL is unset', () => {
      setEnv(prodEnv({ BETTER_AUTH_URL: 'https://other.example.com' }));
      const config = createInstanceAndGetConfig();
      expect(config.baseURL).toBe('https://other.example.com');
    });

    it('defaults to http://localhost:3000 in development', () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      expect(config.baseURL).toBe('http://localhost:3000');
    });

    it('omits baseURL entirely in real production with no URL configured', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect('baseURL' in config).toBe(false);
    });
  });

  describe('trusted origins', () => {
    it('is undefined when no origins can be derived (real production, no env)', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect(config.trustedOrigins).toBeUndefined();
    });

    it('includes localhost:3000 variants in development only', () => {
      setEnv(devEnv());
      const devConfig = createInstanceAndGetConfig();
      expect(devConfig.trustedOrigins).toEqual(
        expect.arrayContaining([
          'http://localhost:3000',
          'http://localhost:3000/',
        ]),
      );

      setEnv(prodEnv({ NEXT_PUBLIC_APP_URL: 'https://app.example.com' }));
      const prodConfig = createInstanceAndGetConfig();
      expect(prodConfig.trustedOrigins).not.toContain('http://localhost:3000');
    });

    it('splits BETTER_AUTH_TRUSTED_ORIGINS and adds lowercase variants', () => {
      setEnv(
        prodEnv({
          BETTER_AUTH_TRUSTED_ORIGINS: 'https://A.Example.com,https://b.example.com',
        }),
      );
      const config = createInstanceAndGetConfig();
      expect(config.trustedOrigins).toEqual(
        expect.arrayContaining([
          'https://A.Example.com',
          'https://a.example.com',
          'https://b.example.com',
        ]),
      );
    });

    it('adds app URL in original, lowercase, and trailing-slash forms', () => {
      setEnv(prodEnv({ NEXT_PUBLIC_APP_URL: 'https://My-App.Example.com' }));
      const config = createInstanceAndGetConfig();
      expect(config.trustedOrigins).toEqual(
        expect.arrayContaining([
          'https://My-App.Example.com',
          'https://my-app.example.com',
          'https://My-App.Example.com/',
          'https://my-app.example.com/',
        ]),
      );
    });

    it('adds http and https variants for ELB hostnames', () => {
      setEnv(
        prodEnv({
          NEXT_PUBLIC_APP_URL:
            'https://My-LB-123.us-east-1.elb.amazonaws.com',
        }),
      );
      const config = createInstanceAndGetConfig();
      // Raw app-URL variants preserve case; URL parsing lowercases the
      // hostname, so the http/https hostname variants are lowercase.
      expect(config.trustedOrigins).toEqual(
        expect.arrayContaining([
          'https://My-LB-123.us-east-1.elb.amazonaws.com',
          'https://My-LB-123.us-east-1.elb.amazonaws.com/',
          'https://my-lb-123.us-east-1.elb.amazonaws.com',
          'https://my-lb-123.us-east-1.elb.amazonaws.com/',
          'http://my-lb-123.us-east-1.elb.amazonaws.com',
          'http://my-lb-123.us-east-1.elb.amazonaws.com/',
        ]),
      );
    });

    it('does not add ELB variants for non-ELB hostnames', () => {
      setEnv(prodEnv({ NEXT_PUBLIC_APP_URL: 'https://app.example.com' }));
      const config = createInstanceAndGetConfig();
      expect(config.trustedOrigins).not.toContain('http://app.example.com');
    });

    it('survives an unparsable app URL without crashing', () => {
      setEnv(prodEnv({ NEXT_PUBLIC_APP_URL: 'not a valid url at all' }));
      const config = createInstanceAndGetConfig();
      // Raw string variants still added; URL-derived variants skipped
      expect(config.trustedOrigins).toEqual(
        expect.arrayContaining(['not a valid url at all']),
      );
    });
  });

  describe('CSRF and cookie hardening', () => {
    it('disables CSRF check in development / local dev', () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      expect(config.advanced.disableCSRFCheck).toBe(true);
    });

    it('keeps CSRF check enabled in real production', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect(config.advanced.disableCSRFCheck).toBeUndefined();
    });

    it('uses secure cookies in production', () => {
      setEnv(prodEnv());
      const { advanced } = createInstanceAndGetConfig();
      expect(advanced.useSecureCookies).toBe(true);
      expect(advanced.cookiePrefix).toBe('fangorn');
      expect(advanced.cookies.session_token.name).toBe(
        'fangorn_session_token',
      );
      expect(advanced.cookies.session_token.attributes).toMatchObject({
        sameSite: 'lax',
        httpOnly: true,
        secure: true,
        path: '/',
      });
      expect(advanced.cookies.session_data.name).toBe('fangorn_session_data');
      expect(advanced.cookies.session_data.attributes.secure).toBe(true);
    });

    it('uses non-secure cookies in development with no domain by default', () => {
      setEnv(devEnv());
      const { advanced } = createInstanceAndGetConfig();
      expect(advanced.useSecureCookies).toBe(false);
      expect(advanced.cookies.session_token.attributes.secure).toBe(false);
      expect(advanced.cookies.session_token.attributes.domain).toBeUndefined();
    });

    it('passes COOKIE_DOMAIN through to both cookies when set', () => {
      setEnv(prodEnv({ COOKIE_DOMAIN: '.example.com' }));
      const { advanced } = createInstanceAndGetConfig();
      expect(advanced.cookies.session_token.attributes.domain).toBe(
        '.example.com',
      );
      expect(advanced.cookies.session_data.attributes.domain).toBe(
        '.example.com',
      );
    });

    it('reads client IPs from forwarding headers (CloudFront/ALB)', () => {
      setEnv(prodEnv());
      const { advanced } = createInstanceAndGetConfig();
      expect(advanced.ipAddress.ipAddressHeaders).toEqual([
        'x-forwarded-for',
        'cf-connecting-ip',
      ]);
      expect(advanced.crossSubDomainCookies.enabled).toBe(false);
    });
  });

  describe('plugins', () => {
    it('always includes nextCookies and admin (role config)', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      const ids = config.plugins.map((p: any) => p.id);
      expect(ids).toContain('next-cookies');
      expect(ids).toContain('admin');
      const adminPlugin = config.plugins.find((p: any) => p.id === 'admin');
      expect(adminPlugin.opts).toMatchObject({
        defaultRole: 'user',
        adminRoles: ['admin'],
      });
    });

    it('omits genericOAuth when no OIDC provider is configured (production, no env)', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      const ids = config.plugins.map((p: any) => p.id);
      expect(ids).not.toContain('generic-oauth');
      expect(config.plugins).toHaveLength(2);
    });

    it('includes genericOAuth with Keycloak defaults in development', () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const oauth = config.plugins.find((p: any) => p.id === 'generic-oauth');
      expect(oauth).toBeDefined();
      expect(oauth.opts.config).toHaveLength(1);
      expect(oauth.opts.config[0]).toMatchObject({
        providerId: 'keycloak',
        clientId: 'fangorn-ui',
        pkce: true,
      });
      expect(oauth.opts.config[0].scopes).toEqual(
        expect.arrayContaining(['openid', 'profile', 'email']),
      );
    });
  });

  describe('secondary storage (Valkey)', () => {
    it('round-trips values through set/get/delete with the auth: prefix', async () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const storage = config.secondaryStorage;

      expect(await storage.get('rate:key1')).toBeNull();

      await storage.set('rate:key1', '42', 30);
      expect(await storage.get('rate:key1')).toBe(42); // JSON-parsed
      // Prefixed key actually stored at the boundary
      expect(mockValkeyData.has('auth:rate:key1')).toBe(true);

      await storage.delete('rate:key1');
      expect(await storage.get('rate:key1')).toBeNull();
      expect(mockValkeyData.has('auth:rate:key1')).toBe(false);
    });

    it('returns non-JSON values as plain strings', async () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      await config.secondaryStorage.set('token', 'opaque-token-value');
      expect(await config.secondaryStorage.get('token')).toBe(
        'opaque-token-value',
      );
    });

    it('getAndDelete returns the current value then removes the key', async () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const storage = config.secondaryStorage;

      await storage.set('one-time-token', 'single-use-value');
      expect(mockValkeyData.has('auth:one-time-token')).toBe(true);

      // Returns the value that was stored...
      expect(await storage.getAndDelete('one-time-token')).toBe(
        'single-use-value',
      );
      // ...and the key is gone at the boundary afterwards
      expect(mockValkeyData.has('auth:one-time-token')).toBe(false);
      // A second read (via getAndDelete or get) sees nothing
      expect(await storage.getAndDelete('one-time-token')).toBeNull();
      expect(await storage.get('one-time-token')).toBeNull();
    });

    it('getAndDelete returns null for a missing key without side effects', async () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const storage = config.secondaryStorage;

      expect(await storage.getAndDelete('never-set')).toBeNull();
      expect(mockValkeyData.has('auth:never-set')).toBe(false);
    });

    it('getAndDelete is atomic: concurrent calls yield exactly one non-null result', async () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const storage = config.secondaryStorage;

      await storage.set('single-use', 'consume-once');
      expect(mockValkeyData.has('auth:single-use')).toBe(true);

      const results = await Promise.all([
        storage.getAndDelete('single-use'),
        storage.getAndDelete('single-use'),
      ]);

      const nonNull = results.filter((r) => r !== null);
      expect(nonNull).toHaveLength(1);
      expect(nonNull[0]).toBe('consume-once');
      expect(mockValkeyData.has('auth:single-use')).toBe(false);
    });
  });

  describe('database adapter and sessions', () => {
    it('wires the warden adapter as the database', () => {
      setEnv(devEnv({ WARDEN_URL: 'http://warden:8000' }));
      const config = createInstanceAndGetConfig();
      expect(typeof config.database).toBe('function');
      const adapter = config.database({});
      expect(adapter.id).toBe('warden-auth');
      expect(typeof adapter.create).toBe('function');
    });

    it('generates 21-char nanoid ids via advanced.database.generateId', () => {
      setEnv(devEnv());
      const config = createInstanceAndGetConfig();
      const generateId = config.advanced.database.generateId;
      const id = generateId();
      expect(typeof id).toBe('string');
      // Backend consistency requirement: 21-character nanoid ids using the
      // default nanoid alphabet (A-Za-z0-9_-).
      expect(id).toHaveLength(21);
      expect(id).toMatch(/^[A-Za-z0-9_-]{21}$/);
      // Ids must be unique across calls (not a constant)
      const ids = new Set(Array.from({ length: 20 }, () => generateId()));
      expect(ids.size).toBe(20);
    });

    it('configures 7-day sessions with hidden token fields', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect(config.session.expiresIn).toBe(60 * 60 * 24 * 7);
      expect(config.session.storeSessionInDatabase).toBe(true);
      expect(config.session.additionalFields.accessToken.returned).toBe(false);
      expect(config.session.additionalFields.idToken.returned).toBe(false);
      expect(config.emailAndPassword.enabled).toBe(false);
      expect(config.account.accountLinking).toMatchObject({
        enabled: true,
        trustedProviders: expect.arrayContaining(['cognito', 'keycloak']),
      });
    });
  });

  describe('rate limiting', () => {
    it('enables rate limiting via secondary storage with strict sign-in rule', () => {
      setEnv(prodEnv());
      const config = createInstanceAndGetConfig();
      expect(config.rateLimit.enabled).toBe(true);
      expect(config.rateLimit.storage).toBe('secondary-storage');
      // Security requirement: max 5 sign-in attempts per minute per IP
      expect(config.rateLimit.customRules['/sign-in/*']).toEqual({
        window: 60,
        max: 5,
      });
      expect(config.rateLimit.customRules['/callback/*']).toEqual({
        window: 60,
        max: 20,
      });
      expect(config.rateLimit.customRules['/get-session']).toEqual({
        window: 60,
        max: 200,
      });
      expect(config.rateLimit.window).toBe(60);
      expect(config.rateLimit.max).toBe(100);
    });

    it('relaxes only the sign-in rule when test helpers are enabled', () => {
      setEnv(devEnv({ FANGORN_LOCAL_DEV: 'true' }));
      const config = createInstanceAndGetConfig();
      // E2E parallel workers share one IP; sign-in limit is raised to 60
      expect(config.rateLimit.customRules['/sign-in/*']).toEqual({
        window: 60,
        max: 60,
      });
      // Other rules stay strict
      expect(config.rateLimit.customRules['/callback/*'].max).toBe(20);
      expect(config.rateLimit.enabled).toBe(true);
    });
  });

  describe('logging is server-only (gated on typeof window)', () => {
    // Under jsdom `window` exists and is a non-configurable global, so the
    // server-only branches cannot be positively exercised here. What CAN be
    // constrained is the gate direction: with a window present (browser-like
    // context), NONE of the server-side console output may fire. If the
    // `typeof window === 'undefined'` conditions were inverted, these logs
    // would appear under jsdom and these assertions would fail.
    it('does not emit server config or KMS logs when window is defined', () => {
      setEnv(
        prodEnv({
          TOKEN_ENCRYPTION_KEY_ARN: 'arn:aws:kms:us-east-1:123:key/abc',
        }),
      );
      createInstanceAndGetConfig();
      expect(
        consoleLogSpy.mock.calls.some(
          (call) =>
            String(call[0]).includes('Token encryption enabled') ||
            String(call[0]).includes('[AUTH CONFIG]'),
        ),
      ).toBe(false);
    });

    it('does not emit plaintext-token warnings when window is defined', () => {
      setEnv(devEnv());
      createInstanceAndGetConfig();
      expect(
        consoleWarnSpy.mock.calls.some((call) =>
          String(call[0]).includes('TOKEN_ENCRYPTION_KEY_ARN not configured'),
        ),
      ).toBe(false);
    });
  });
});
