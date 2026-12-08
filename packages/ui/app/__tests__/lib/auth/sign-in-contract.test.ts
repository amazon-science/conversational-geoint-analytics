/**
 * @jest-environment ./__tests__/test-env/node-with-dom-stubs.cjs
 */

/**
 * Sign-in contract: the real better-auth instance, the real Warden adapter,
 * and an OAuth provider whose token and userinfo endpoints are stubbed.
 *
 * The same identity signs in twice, each time from a fresh browser. The first
 * sign-in creates the user and account; the second has to resolve that
 * existing account and its owner. That second path is the one a better-auth
 * upgrade has broken before while the first login, and every session-seeded
 * E2E test, kept passing.
 *
 * A stale session cookie must resolve to no session rather than an error:
 * the proxy expires the cookie and starts sign-in only on that answer.
 */

import { SESSION_COOKIE_NAME } from '@/lib/auth/cookie-constants';
import { createFakeWarden } from '../../helpers/fake-warden';

jest.mock('@/lib/auth/service-token', () => ({
  getServiceToken: jest.fn().mockResolvedValue('service-token'),
}));

const mockValkey = new Map<string, string>();

jest.mock('@/lib/auth/valkey-storage', () => ({
  ValkeySecondaryStorage: class {
    private store = mockValkey;
    async get(key: string) {
      return this.store.get(key) ?? null;
    }
    async getAndDelete(key: string) {
      const value = this.store.get(key) ?? null;
      this.store.delete(key);
      return value;
    }
    async set(key: string, value: string) {
      this.store.set(key, value);
    }
    async delete(key: string) {
      this.store.delete(key);
    }
    async increment(key: string) {
      const next = Number(this.store.get(key) ?? 0) + 1;
      this.store.set(key, String(next));
      return next;
    }
  },
}));

const APP_URL = 'http://localhost:3000';
const WARDEN_URL = 'http://warden.test';
const IDP_URL = 'http://idp.test';
const IDP_INTERNAL_URL = 'http://idp-internal.test';
const REALM_PATH = '/realms/fangorn/protocol/openid-connect';

const IDENTITY = {
  sub: 'idp-subject-1',
  email: 'returning@fangorn.test',
  email_verified: true,
  name: 'Returning User',
};

function base64url(value: object): string {
  return Buffer.from(JSON.stringify(value)).toString('base64url');
}

const ID_TOKEN = [
  base64url({ alg: 'none', typ: 'JWT' }),
  base64url({ ...IDENTITY, iss: `${IDP_URL}/realms/fangorn`, aud: 'fangorn-ui' }),
  '',
].join('.');

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    headers: { 'content-type': 'application/json' },
  });
}

class CookieJar {
  private cookies = new Map<string, string>();

  store(response: Response) {
    for (const cookie of response.headers.getSetCookie()) {
      const [pair, ...attributes] = cookie.split(';');
      const separator = pair.indexOf('=');
      const name = pair.slice(0, separator).trim();
      const value = pair.slice(separator + 1);
      const expired = attributes.some((a) => /^\s*max-age=0\s*$/i.test(a));
      if (expired || value === '') this.cookies.delete(name);
      else this.cookies.set(name, value);
    }
  }

  get(name: string): string | undefined {
    return this.cookies.get(name);
  }

  header(): string {
    return [...this.cookies].map(([name, value]) => `${name}=${value}`).join('; ');
  }
}

const savedEnv = process.env;
const warden = createFakeWarden(WARDEN_URL);
let auth: typeof import('@/lib/auth/better-auth-server').auth;

beforeAll(() => {
  process.env = {
    ...savedEnv,
    NODE_ENV: 'test',
    NEXT_PUBLIC_APP_URL: APP_URL,
    WARDEN_URL,
    JWT_SECRET: 'sign-in-contract-test-secret-0123456789abcdef',
    NEXT_PUBLIC_KEYCLOAK_URL: IDP_URL,
    KEYCLOAK_INTERNAL_URL: IDP_INTERNAL_URL,
    NEXT_PUBLIC_KEYCLOAK_REALM: 'fangorn',
    NEXT_PUBLIC_KEYCLOAK_CLIENT_ID: 'fangorn-ui',
    KEYCLOAK_CLIENT_SECRET: 'fangorn-ui-secret',
  };

  global.fetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    if (warden.owns(url)) return warden.handle(url, init);
    if (url.href === `${IDP_INTERNAL_URL}${REALM_PATH}/token`) {
      return json({
        access_token: 'idp-access-token',
        token_type: 'Bearer',
        expires_in: 300,
        id_token: ID_TOKEN,
      });
    }
    if (url.href === `${IDP_INTERNAL_URL}${REALM_PATH}/userinfo`) {
      return json(IDENTITY);
    }
    throw new Error(`unexpected fetch: ${url.href}`);
  }) as typeof fetch;

  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'warn').mockImplementation(() => {});
  ({ auth } = require('@/lib/auth/better-auth-server'));
});

afterAll(() => {
  process.env = savedEnv;
  jest.restoreAllMocks();
});

/** Run the full browser sign-in: initiate, then return from the IdP. */
async function signIn(jar: CookieJar): Promise<Response> {
  const start = await auth.handler(
    new Request(`${APP_URL}/api/auth/sign-in/social`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', cookie: jar.header() },
      body: JSON.stringify({ provider: 'keycloak', callbackURL: '/home' }),
    }),
  );
  expect(start.status).toBe(200);
  jar.store(start);

  const authorize = new URL((await start.json()).url);
  const callback = new URL(authorize.searchParams.get('redirect_uri')!);
  callback.searchParams.set('code', 'idp-authorization-code');
  callback.searchParams.set('state', authorize.searchParams.get('state')!);

  const done = await auth.handler(
    new Request(callback, { headers: { cookie: jar.header() } }),
  );
  jar.store(done);
  return done;
}

async function sessionUserId(jar: CookieJar): Promise<string | undefined> {
  const session = await auth.api.getSession({
    headers: new Headers({ cookie: jar.header() }),
  });
  return session?.user.id;
}

function landing(response: Response): URL {
  return new URL(response.headers.get('location')!, APP_URL);
}

describe('returning OAuth login', () => {
  it('signs the same user in again from a fresh browser', async () => {
    const first = new CookieJar();
    const firstLogin = await signIn(first);

    expect(landing(firstLogin).pathname).toBe('/home');
    const userId = await sessionUserId(first);
    expect(userId).toBeDefined();

    const second = new CookieJar();
    const secondLogin = await signIn(second);

    expect(landing(secondLogin).searchParams.get('error')).toBeNull();
    expect(landing(secondLogin).pathname).toBe('/home');
    expect(await sessionUserId(second)).toBe(userId);
    expect(warden.tables.user).toHaveLength(1);
    expect(warden.tables.account).toHaveLength(1);
  });
});

describe('stale session cookie', () => {
  async function sessionFor(token: string) {
    return auth.api.getSession({
      headers: new Headers({ cookie: `${SESSION_COOKIE_NAME}=${token}` }),
      returnHeaders: true,
    });
  }

  async function signedToken(): Promise<string> {
    const jar = new CookieJar();
    await signIn(jar);
    return jar.get(SESSION_COOKIE_NAME)!;
  }

  it('with a signature that does not verify resolves to no session', async () => {
    const [token] = decodeURIComponent(await signedToken()).split('.');

    const { response } = await sessionFor(`${token}.forged-signature`);

    expect(response).toBeNull();
  });

  it('whose session no longer exists resolves to no session', async () => {
    const token = await signedToken();
    warden.tables.sessions.length = 0;
    mockValkey.clear();

    const { response } = await sessionFor(token);

    expect(response).toBeNull();
  });
});

describe('login hint', () => {
  it('reaches the IdP authorize URL from the social sign-in route', async () => {
    const start = await auth.handler(
      new Request(`${APP_URL}/api/auth/sign-in/social`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          provider: 'keycloak',
          callbackURL: '/home',
          loginHint: 'ana@fangorn.test',
        }),
      }),
    );
    expect(start.status).toBe(200);

    const authorize = new URL((await start.json()).url);

    expect(authorize.searchParams.get('login_hint')).toBe('ana@fangorn.test');
  });
});
