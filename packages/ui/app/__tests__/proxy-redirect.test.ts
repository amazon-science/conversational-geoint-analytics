/**
 * Proxy redirect tests for `/` and the protected-route guard.
 *
 * `/` decides on the session's validity, not the cookie's presence: a valid
 * session goes to /home; a missing or rejected one goes to OAuth initiation
 * (a 302 to the IdP — without it `/` falls through to the public 200 DAST
 * flags), and a rejected one also has its HttpOnly cookies expired, since
 * nothing client-side can remove them. When the session store cannot answer,
 * the user is shown the sign-in-unavailable page instead of an OAuth attempt
 * that would fail the same way. With the landing page enabled, only a `/`
 * without a session cookie renders it.
 */

// Polyfill WHATWG primitives jsdom lacks — must run BEFORE require('next/server')
const webStreams = require('node:stream/web');
for (const name of [
  'ReadableStream',
  'WritableStream',
  'TransformStream',
  'TextEncoderStream',
  'TextDecoderStream',
]) {
  (global as any)[name] = (global as any)[name] ?? (webStreams as any)[name];
}
const primitives = require('next/dist/compiled/@edge-runtime/primitives');
(global as any).Request = (global as any).Request ?? primitives.Request;
(global as any).Response = (global as any).Response ?? primitives.Response;
(global as any).Headers = (global as any).Headers ?? primitives.Headers;

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));

// Now safe to import next/server modules
const { NextRequest } = require('next/server');
const { proxy } = require('@/proxy');
const { auth } = require('@/lib/auth/better-auth-server');
const {
  SESSION_COOKIE_NAME,
  SESSION_DATA_COOKIE_NAME,
  SECURE_SESSION_COOKIE_NAME,
} = require('@/lib/auth/cookie-constants');

const getSession = auth.api.getSession as jest.Mock;

function rootRequest(cookie?: string) {
  return new NextRequest(
    new URL('http://localhost:3000/'),
    cookie ? { headers: { cookie } } : undefined,
  );
}

function locationPath(res: Response): string {
  return new URL(res.headers.get('location')!).pathname;
}

function setCookies(res: Response): string[] {
  return res.headers.getSetCookie();
}

function expiredCookieNames(res: Response): string[] {
  return setCookies(res)
    .filter((c) => /max-age=0/i.test(c))
    .map((c) => c.split('=')[0]);
}

function validSession(setCookie: string[] = []) {
  const headers = new Headers();
  for (const c of setCookie) headers.append('set-cookie', c);
  return { headers, response: { session: { id: 's1' }, user: { id: 'u1' } } };
}

function apiError(statusCode: number) {
  return Object.assign(new Error('api error'), {
    name: 'APIError',
    statusCode,
  });
}

describe('proxy() root redirect', () => {
  const originalEnv = process.env;

  beforeEach(() => {
    process.env = {
      ...originalEnv,
      NEXT_PUBLIC_SHOW_LANDING_PAGE: 'false',
      NODE_ENV: 'test',
    };
    getSession.mockReset();
  });

  afterEach(() => {
    process.env = originalEnv;
  });

  it('no session cookie on / → oauth-start without a session lookup', async () => {
    const res = await proxy(rootRequest());

    expect(res.status).toBe(307);
    expect(locationPath(res)).toBe('/api/auth/oauth-start');
    expect(getSession).not.toHaveBeenCalled();
  });

  it('valid session on / → /home, validated against the request cookies', async () => {
    getSession.mockResolvedValue(validSession());
    const cookie = `${SESSION_COOKIE_NAME}=signed-token`;

    const res = await proxy(rootRequest(cookie));

    expect(res.status).toBe(307);
    expect(locationPath(res)).toBe('/home');
    const { headers } = getSession.mock.calls[0][0];
    expect(new Headers(headers).get('cookie')).toBe(cookie);
    expect(expiredCookieNames(res)).toEqual([]);
  });

  it('valid __Secure- session on / → /home', async () => {
    getSession.mockResolvedValue(validSession());

    const res = await proxy(
      rootRequest(`${SECURE_SESSION_COOKIE_NAME}=signed-token`),
    );

    expect(locationPath(res)).toBe('/home');
  });

  it('forwards the refreshed session cookie Better-Auth issues on /home redirect', async () => {
    const refreshed = `${SESSION_COOKIE_NAME}=refreshed; Path=/; HttpOnly; SameSite=Lax`;
    getSession.mockResolvedValue(validSession([refreshed]));

    const res = await proxy(rootRequest(`${SESSION_COOKIE_NAME}=signed-token`));

    expect(locationPath(res)).toBe('/home');
    expect(setCookies(res)).toContain(refreshed);
  });

  it('stale session on / → oauth-start with every session cookie expired', async () => {
    getSession.mockResolvedValue({ headers: new Headers(), response: null });

    const res = await proxy(
      rootRequest(
        [
          `${SESSION_COOKIE_NAME}=forged`,
          `${SESSION_DATA_COOKIE_NAME}.0=chunk0`,
          `${SESSION_DATA_COOKIE_NAME}.1=chunk1`,
          'unrelated_pref=keep',
        ].join('; '),
      ),
    );

    expect(res.status).toBe(307);
    expect(locationPath(res)).toBe('/api/auth/oauth-start');
    expect(expiredCookieNames(res).sort()).toEqual(
      [
        SESSION_COOKIE_NAME,
        `${SESSION_DATA_COOKIE_NAME}.0`,
        `${SESSION_DATA_COOKIE_NAME}.1`,
      ].sort(),
    );
    for (const c of setCookies(res)) {
      expect(c).toMatch(/Path=\//);
      expect(c).toMatch(/HttpOnly/);
    }
  });

  it('stale __Secure- session cookie is expired with the Secure attribute', async () => {
    getSession.mockResolvedValue({ headers: new Headers(), response: null });

    const res = await proxy(rootRequest(`${SECURE_SESSION_COOKIE_NAME}=forged`));

    expect(locationPath(res)).toBe('/api/auth/oauth-start');
    const [cleared] = setCookies(res);
    expect(cleared.startsWith(`${SECURE_SESSION_COOKIE_NAME}=;`)).toBe(true);
    expect(cleared).toMatch(/Secure/);
  });

  it('stale session cookies are expired on COOKIE_DOMAIN when it is set', async () => {
    process.env.COOKIE_DOMAIN = '.fangorn.example';
    getSession.mockResolvedValue({ headers: new Headers(), response: null });

    const res = await proxy(
      rootRequest(
        [
          `${SESSION_COOKIE_NAME}=forged`,
          `${SESSION_DATA_COOKIE_NAME}=cached`,
        ].join('; '),
      ),
    );

    const cleared = setCookies(res);
    expect(cleared).toHaveLength(2);
    for (const c of cleared) {
      expect(c).toMatch(/Domain=\.?fangorn\.example/i);
    }
  });

  it('session rejected with a 401 → oauth-start with cookies expired', async () => {
    getSession.mockRejectedValue(apiError(401));

    const res = await proxy(rootRequest(`${SESSION_COOKIE_NAME}=gone`));

    expect(locationPath(res)).toBe('/api/auth/oauth-start');
    expect(expiredCookieNames(res)).toEqual([SESSION_COOKIE_NAME]);
  });

  it.each([
    ['a 500 from Better-Auth', apiError(500)],
    ['an unreachable session store', new Error('connect ECONNREFUSED')],
  ])(
    'session validation failing with %s → sign-in unavailable page, no OAuth, cookies kept',
    async (_label, error) => {
      jest.spyOn(console, 'error').mockImplementation(() => {});
      getSession.mockRejectedValue(error);

      const res = await proxy(rootRequest(`${SESSION_COOKIE_NAME}=maybe-valid`));

      expect(res.status).toBe(307);
      const location = new URL(res.headers.get('location')!);
      expect(location.pathname).toBe('/api/auth/error');
      expect(location.searchParams.get('error')).toBe(
        'session_service_unavailable',
      );
      expect(setCookies(res)).toEqual([]);
    },
  );

  it('unauthenticated non-public route → redirect to /', async () => {
    const req = new NextRequest(new URL('http://localhost:3000/workspace'));

    const res = await proxy(req);

    expect(res.status).toBe(307);
    expect(locationPath(res)).toBe('/');
  });

  it('protected route with a session cookie passes through without a session lookup', async () => {
    const req = new NextRequest(new URL('http://localhost:3000/home'), {
      headers: { cookie: `${SESSION_COOKIE_NAME}=signed-token` },
    });

    const res = await proxy(req);

    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
    expect(getSession).not.toHaveBeenCalled();
  });

  it('landing page enabled + no session cookie on / → renders the landing page', async () => {
    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'true';

    const res = await proxy(rootRequest());

    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
    expect(getSession).not.toHaveBeenCalled();
  });

  it('landing page enabled + valid session on / → /home', async () => {
    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'true';
    getSession.mockResolvedValue(validSession());

    const res = await proxy(rootRequest(`${SESSION_COOKIE_NAME}=signed-token`));

    expect(locationPath(res)).toBe('/home');
  });

  it('landing page enabled + stale session on / → oauth-start with cookies expired', async () => {
    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'true';
    getSession.mockResolvedValue({ headers: new Headers(), response: null });

    const res = await proxy(rootRequest(`${SESSION_COOKIE_NAME}=forged`));

    expect(locationPath(res)).toBe('/api/auth/oauth-start');
    expect(expiredCookieNames(res)).toEqual([SESSION_COOKIE_NAME]);
  });
});
