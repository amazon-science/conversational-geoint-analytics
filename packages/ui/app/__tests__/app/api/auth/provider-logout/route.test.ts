/**
 * Contract for GET /api/auth/provider-logout (app/api/auth/provider-logout/route.ts)
 *
 * The endpoint returns a JSON body describing the identity provider's logout
 * URL for the currently authenticated user, so the client can terminate the
 * provider session (Cognito/Keycloak/etc.) in addition to the local session.
 *
 * Observable behavior:
 * - No active Better Auth session, or a session without a user id
 *     -> 200 { logoutUrl: null } and Warden is never queried.
 * - With a session, it queries Warden (`${WARDEN_URL}/api/v1/account?user_id=<id>`,
 *   authenticated with a Bearer service token) to discover the user's provider:
 *     - non-OK response, missing/empty `accounts` array, or a provider id that
 *       is not in the provider registry (or has no getLogoutUrl)
 *         -> 200 { logoutUrl: null }
 * - For a known provider it also fetches an id_token hint from
 *   `${WARDEN_URL}/api/v1/user/<id>/logout`; failures there are non-fatal.
 * - It builds the post-logout redirect URI from NEXT_PUBLIC_APP_URL, falling
 *   back to the origin (protocol//host) of the incoming request URL.
 * - It returns 200 { logoutUrl, providerId } where logoutUrl is produced by
 *   the provider registry's getLogoutUrl with clientId (from the provider's
 *   configured env var), the redirect URI, the id token hint, and any
 *   provider-specific params (domain for Cognito, realm for Keycloak):
 *     - cognito  -> https://<domain>/logout?client_id=<id>&logout_uri=<encoded redirect>
 *     - keycloak -> <kc url>/realms/<realm>/protocol/openid-connect/logout
 *                   ?post_logout_redirect_uri=<redirect>&id_token_hint=<hint>
 *                   (falls back to client_id=<id> when no hint is available)
 * - Any unexpected error -> 200 { logoutUrl: null } (fallback to local logout).
 */

// Boundary mocks: the Better Auth server instance and the OAuth
// client-credentials token fetch are network/infrastructure boundaries.
jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));
jest.mock('@/lib/auth/service-token', () => ({
  getServiceToken: jest.fn(),
}));
jest.mock('next/headers', () => ({
  headers: jest.fn(async () => ({ get: () => 'session=abc' })),
}));

// jsdom does not provide the fetch/Request/Response web APIs that Next.js
// route handlers rely on. Polyfill them from Next's bundled edge-runtime
// primitives BEFORE requiring next/server (via the route module).

const streamWeb = require('node:stream/web');
for (const k of [
  'ReadableStream',
  'WritableStream',
  'TransformStream',
  'TextEncoderStream',
  'TextDecoderStream',
]) {
  if (!(global as any)[k]) (global as any)[k] = streamWeb[k];
}
if (!(global as any).structuredClone) {
  const v8 = require('node:v8');
  (global as any).structuredClone = (v: unknown) =>
    v8.deserialize(v8.serialize(v));
}
const edgePrimitives = require('next/dist/compiled/@edge-runtime/primitives');
(global as any).Response = edgePrimitives.Response;
(global as any).Request = edgePrimitives.Request;
(global as any).Headers = edgePrimitives.Headers;
(global as any).fetch = edgePrimitives.fetch;

const { GET } = require('@/app/api/auth/provider-logout/route');
const { auth } = require('@/lib/auth/better-auth-server');
const { getServiceToken } = require('@/lib/auth/service-token');


const mockGetSession = auth.api.getSession as jest.Mock;
const mockGetServiceToken = getServiceToken as jest.Mock;

const WARDEN_URL = 'http://warden.test:8000';
const REQ_URL = 'https://app.example.com/api/auth/provider-logout';

/** Build a fetch mock that answers the Warden accounts + logout-token calls. */
function mockWardenFetch({
  accountsStatus = 200,
  accountsBody = {} as unknown,
  tokenStatus = 200,
  tokenBody = {} as unknown,
  tokenReject = false,
} = {}) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchMock = jest.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (url.includes('/api/v1/account')) {
      return {
        ok: accountsStatus >= 200 && accountsStatus < 300,
        status: accountsStatus,
        json: async () => accountsBody,
      };
    }
    if (url.includes('/logout')) {
      if (tokenReject) throw new Error('warden token endpoint down');
      return {
        ok: tokenStatus >= 200 && tokenStatus < 300,
        status: tokenStatus,
        json: async () => tokenBody,
      };
    }
    throw new Error(`unexpected fetch: ${url}`);
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  return { fetchMock, calls };
}

const ENV_KEYS = [
  'WARDEN_URL',
  'NEXT_PUBLIC_APP_URL',
  'NEXT_PUBLIC_COGNITO_CLIENT_ID',
  'NEXT_PUBLIC_COGNITO_DOMAIN',
  'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
  'NEXT_PUBLIC_KEYCLOAK_URL',
  'NEXT_PUBLIC_KEYCLOAK_REALM',
];
const savedEnv: Record<string, string | undefined> = {};

beforeAll(() => {
  for (const k of ENV_KEYS) savedEnv[k] = process.env[k];
});

afterAll(() => {
  for (const k of ENV_KEYS) {
    if (savedEnv[k] === undefined) delete process.env[k];
    else process.env[k] = savedEnv[k];
  }
});

beforeEach(() => {
  jest.clearAllMocks();
  for (const k of ENV_KEYS) delete process.env[k];
  process.env.WARDEN_URL = WARDEN_URL;
  mockGetServiceToken.mockResolvedValue('svc-token-123');
  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'error').mockImplementation(() => {});
  jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  jest.restoreAllMocks();
});

function makeRequest(url = REQ_URL) {
  return new Request(url);
}

describe('GET /api/auth/provider-logout', () => {
  describe('no usable session', () => {
    it('returns logoutUrl null and never calls Warden when there is no session', async () => {
      mockGetSession.mockResolvedValue(null);
      const { fetchMock } = mockWardenFetch();

      const res = await GET(makeRequest());

      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ logoutUrl: null });
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('returns logoutUrl null when session object has no inner session', async () => {
      mockGetSession.mockResolvedValue({ user: { id: 'u1' } });
      const { fetchMock } = mockWardenFetch();

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('returns logoutUrl null when the session has no user id', async () => {
      mockGetSession.mockResolvedValue({ session: {}, user: {} });
      const { fetchMock } = mockWardenFetch();

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
      expect(fetchMock).not.toHaveBeenCalled();
    });
  });

  describe('provider discovery via Warden', () => {
    beforeEach(() => {
      mockGetSession.mockResolvedValue({
        session: { id: 's1' },
        user: { id: 'user/1' },
      });
    });

    it('queries the Warden accounts endpoint with an encoded user id and bearer service token', async () => {
      const { calls } = mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'cognito' }] },
        tokenBody: { id_token: null },
      });
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN = 'auth.example.amazoncognito.com';
      process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID = 'client-abc';

      await GET(makeRequest());

      const accountsCall = calls.find((c) => c.url.includes('/api/v1/account'));
      expect(accountsCall).toBeDefined();
      expect(accountsCall!.url).toBe(
        `${WARDEN_URL}/api/v1/account?user_id=user%2F1`,
      );
      expect(
        (accountsCall!.init!.headers as Record<string, string>).Authorization,
      ).toBe('Bearer svc-token-123');
    });

    it('returns logoutUrl null when the accounts response is not ok, even if the error body contains accounts', async () => {
      // The error body deliberately contains a valid-looking account so this
      // test fails if the handler ever stops checking response.ok.
      mockWardenFetch({
        accountsStatus: 500,
        accountsBody: { accounts: [{ provider_id: 'cognito' }] },
      });
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN = 'auth.example.amazoncognito.com';
      process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID = 'client-abc';

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('returns logoutUrl null when the user has no linked accounts', async () => {
      mockWardenFetch({ accountsBody: { accounts: [] } });

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('returns logoutUrl null when the accounts payload has no accounts key', async () => {
      mockWardenFetch({ accountsBody: {} });

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('returns logoutUrl null for a provider that is not in the registry', async () => {
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'okta' }] },
      });

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('uses the first account when several are linked', async () => {
      mockWardenFetch({
        accountsBody: {
          accounts: [{ provider_id: 'cognito' }, { provider_id: 'keycloak' }],
        },
        tokenBody: {},
      });
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN = 'auth.example.amazoncognito.com';
      process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID = 'client-abc';
      process.env.NEXT_PUBLIC_APP_URL = 'https://app.example.com';

      const body = await (await GET(makeRequest())).json();

      expect(body.providerId).toBe('cognito');
    });
  });

  describe('cognito logout URL', () => {
    beforeEach(() => {
      mockGetSession.mockResolvedValue({
        session: { id: 's1' },
        user: { id: 'u-42' },
      });
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN = 'auth.example.amazoncognito.com';
      process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID = 'client-abc';
    });

    it('builds the Cognito logout URL with client_id and encoded logout_uri from NEXT_PUBLIC_APP_URL', async () => {
      process.env.NEXT_PUBLIC_APP_URL = 'https://fangorn.example.com';
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'cognito' }] },
        tokenBody: { id_token: 'idtok' },
      });

      const body = await (await GET(makeRequest())).json();

      expect(body).toEqual({
        providerId: 'cognito',
        logoutUrl:
          'https://auth.example.amazoncognito.com/logout?client_id=client-abc&logout_uri=' +
          encodeURIComponent('https://fangorn.example.com'),
      });
    });

    it('falls back to the request origin as logout_uri when NEXT_PUBLIC_APP_URL is unset', async () => {
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'cognito' }] },
        tokenBody: {},
      });

      const body = await (
        await GET(makeRequest('https://other-host.example.com:8443/api/auth/provider-logout?x=1'))
      ).json();

      expect(body.logoutUrl).toBe(
        'https://auth.example.amazoncognito.com/logout?client_id=client-abc&logout_uri=' +
          encodeURIComponent('https://other-host.example.com:8443'),
      );
    });
  });

  describe('keycloak logout URL and id_token_hint', () => {
    beforeEach(() => {
      mockGetSession.mockResolvedValue({
        session: { id: 's1' },
        user: { id: 'kc-user' },
      });
      process.env.NEXT_PUBLIC_KEYCLOAK_URL = 'https://kc.example.com';
      process.env.NEXT_PUBLIC_KEYCLOAK_REALM = 'fangorn';
      process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID = 'fangorn-ui';
      process.env.NEXT_PUBLIC_APP_URL = 'https://app.example.com';
    });

    it('includes id_token_hint when Warden returns an id_token', async () => {
      const { calls } = mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'keycloak' }] },
        tokenBody: { id_token: 'the-id-token' },
      });

      const body = await (await GET(makeRequest())).json();

      const tokenCall = calls.find((c) => c.url.endsWith('/logout'));
      expect(tokenCall!.url).toBe(`${WARDEN_URL}/api/v1/user/kc-user/logout`);
      expect(body.providerId).toBe('keycloak');
      const url = new URL(body.logoutUrl);
      expect(url.origin).toBe('https://kc.example.com');
      expect(url.pathname).toBe(
        '/realms/fangorn/protocol/openid-connect/logout',
      );
      expect(url.searchParams.get('post_logout_redirect_uri')).toBe(
        'https://app.example.com',
      );
      expect(url.searchParams.get('id_token_hint')).toBe('the-id-token');
      expect(url.searchParams.get('client_id')).toBeNull();
    });

    it('falls back to client_id when the id_token endpoint returns non-OK', async () => {
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'keycloak' }] },
        tokenStatus: 502,
      });

      const body = await (await GET(makeRequest())).json();

      const url = new URL(body.logoutUrl);
      expect(url.searchParams.get('id_token_hint')).toBeNull();
      expect(url.searchParams.get('client_id')).toBe('fangorn-ui');
    });

    it('falls back to client_id when the id_token is empty', async () => {
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'keycloak' }] },
        tokenBody: { id_token: '' },
      });

      const body = await (await GET(makeRequest())).json();

      const url = new URL(body.logoutUrl);
      expect(url.searchParams.get('id_token_hint')).toBeNull();
      expect(url.searchParams.get('client_id')).toBe('fangorn-ui');
    });

    it('still returns a logout URL when the id_token fetch throws', async () => {
      mockWardenFetch({
        accountsBody: { accounts: [{ provider_id: 'keycloak' }] },
        tokenReject: true,
      });

      const body = await (await GET(makeRequest())).json();

      expect(body.providerId).toBe('keycloak');
      const url = new URL(body.logoutUrl);
      expect(url.searchParams.get('client_id')).toBe('fangorn-ui');
    });
  });

  describe('error handling', () => {
    it('returns logoutUrl null when session lookup throws', async () => {
      mockGetSession.mockRejectedValue(new Error('better-auth exploded'));
      mockWardenFetch();

      const res = await GET(makeRequest());

      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('returns logoutUrl null when the service token cannot be obtained', async () => {
      mockGetSession.mockResolvedValue({
        session: { id: 's1' },
        user: { id: 'u1' },
      });
      mockGetServiceToken.mockRejectedValue(new Error('no creds'));
      mockWardenFetch();

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });

    it('returns logoutUrl null when the accounts fetch itself rejects', async () => {
      mockGetSession.mockResolvedValue({
        session: { id: 's1' },
        user: { id: 'u1' },
      });
      global.fetch = jest.fn(async () => {
        throw new Error('network down');
      }) as unknown as typeof fetch;

      const res = await GET(makeRequest());

      expect(await res.json()).toEqual({ logoutUrl: null });
    });
  });
});
