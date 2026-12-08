/**
 * Tests for app/api/auth/test-seed/route.ts — POST /api/auth/test-seed.
 *
 * Observable contract (derived from exports, docs, and call sites):
 *
 * - Exports `dynamic = 'force-dynamic'` and `runtime = 'nodejs'` route config.
 *
 * - POST(req):
 *   - Gated by env.enableTestHelpers (ENABLE_TEST_SEED=true or
 *     FANGORN_LOCAL_DEV=true): when disabled -> 404
 *     { error: 'Test seed endpoint is disabled' } and NO side effects.
 *   - When enabled, additionally gated by a shared secret: the
 *     x-test-seed-secret request header must equal TEST_SEED_SECRET
 *     (constant-time compare). Missing/mismatched header -> 401
 *     { error: 'Unauthorized' } with NO side effects. Enabled but
 *     TEST_SEED_SECRET unset -> fail closed 500
 *     { error: 'TEST_SEED_SECRET not configured' }, also before any side
 *     effects. The secret gate runs BEFORE the config checks below.
 *   - Requires JWT_SECRET -> otherwise 500 { error: 'JWT_SECRET not configured' }.
 *   - Requires WARDEN_URL -> otherwise 500 { error: 'WARDEN_URL not configured' }.
 *   - Body { role?, accessToken?, providerId? }; a malformed/absent JSON body
 *     falls back to defaults role='admin', providerId='cognito'.
 *   - Creates a user via POST ${WARDEN_URL}/api/v1/user with a Bearer service
 *     token, email `e2e-<role>@fangorn.test`, name `E2E <role> User` and
 *     email_verified=true — never a role, which Warden does not write from a
 *     body. Non-ok -> 500 with 'Failed to create user: <status> <text>' (text
 *     read failure tolerated).
 *   - Seeds the stored role via PUT ${WARDEN_URL}/api/v1/user/<id>/seeded-role
 *     ({ role: 'admin' } for admin, else { role: 'user' }). Non-ok -> 500 with
 *     'Failed to seed role: <status> <text>'.
 *   - Creates a session via POST ${WARDEN_URL}/api/v1/sessions using the id
 *     RETURNED by the user create (not the locally generated one), an expiry
 *     7 days out (ISO), ip 127.0.0.1 and a Playwright user agent. Non-ok ->
 *     500 with 'Failed to create session: <status> <text>'.
 *   - Access token: uses body.accessToken if given; otherwise attempts a
 *     Keycloak password grant when KEYCLOAK_INTERNAL_URL and
 *     KEYCLOAK_CLIENT_SECRET are set (realm/client default to
 *     'fangorn'/'fangorn-ui', overridable via NEXT_PUBLIC_* vars; username &
 *     password are 'analyst' for role analyst, else 'admin'). A failed token
 *     fetch logs a warning and yields null.
 *   - Only when an access token exists: DELETEs old accounts for the user
 *     then POSTs a new account (provider_id from body, account_id
 *     `e2e-test-<role>`, ~55min expiry, openid scope). No token -> no account
 *     calls at all.
 *   - Success response: 200 JSON { success, userId (warden id), role,
 *     sessionToken: `<token>.<base64 HMAC-SHA256(token, JWT_SECRET)>`,
 *     cookieName, expiresAt ISO } plus two cookies carrying the shared
 *     session cookie attributes (Path=/, HttpOnly, SameSite=Lax, COOKIE_DOMAIN):
 *     the signed session cookie (expires +7d) and an expired `*_session_data`
 *     clearing cookie. Cookie names/flags follow env.requireSecureTransport:
 *     secure -> `__Secure-` prefix + Secure.
 *   - Any thrown error -> 500 { error: message }, or 'Unknown error' for
 *     non-Error throws; the failure is logged via console.error.
 */

import { createHmac } from 'crypto';

// ---------------------------------------------------------------------------
// Boundary mocks: next/server (framework), service token (network), fetch.
// ---------------------------------------------------------------------------

jest.mock('next/server', () => ({
  NextResponse: {
    json: (body: unknown, init?: { status?: number }) => {
      const cookies: Array<Record<string, unknown>> = [];
      return {
        status: init?.status ?? 200,
        json: async () => body,
        cookies: {
          set: (name: string, value: string, options: object) =>
            cookies.push({ name, value, ...options }),
          getAll: () => cookies,
        },
      };
    },
  },
}));

jest.mock('@/lib/auth/service-token', () => ({
  getServiceToken: jest.fn(),
}));

interface FakeResponse {
  status: number;
  json: () => Promise<Record<string, unknown>>;
  cookies: { getAll: () => Array<Record<string, unknown>> };
}

type PostFn = (req: Request) => Promise<FakeResponse>;

const ENV_KEYS = [
  'JWT_SECRET',
  'WARDEN_URL',
  'ENABLE_TEST_SEED',
  'TEST_SEED_SECRET',
  'FANGORN_LOCAL_DEV',
  'KEYCLOAK_INTERNAL_URL',
  'KEYCLOAK_CLIENT_SECRET',
  'NEXT_PUBLIC_KEYCLOAK_REALM',
  'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
  'NODE_ENV',
  'COOKIE_DOMAIN',
] as const;
const savedEnv: Record<string, string | undefined> = {};

const JWT_SECRET = 'unit-test-secret';
const SEED_SECRET = 'unit-test-seed-secret';
const WARDEN = 'http://warden.internal';
const NOW = new Date('2026-07-07T12:00:00.000Z');

/**
 * Load a fresh copy of the route AFTER process.env is arranged, so the real
 * lib/env module derives its flags from the test's environment.
 */
function loadRoute() {
  jest.resetModules();

  const route = require('@/app/api/auth/test-seed/route');

  const { getServiceToken } = require('@/lib/auth/service-token') as {
    getServiceToken: jest.Mock;
  };
  getServiceToken.mockResolvedValue('svc-token');
  return { POST: route.POST as PostFn, route, getServiceToken };
}

/**
 * Build a request with a JSON body and headers. Headers default to the
 * correct seed secret so pre-existing tests exercise the paths behind the
 * auth gate; pass an explicit (possibly empty) map to test the gate itself.
 */
function makeRequest(
  body?: unknown,
  headers: Record<string, string> = { 'x-test-seed-secret': SEED_SECRET },
): Request {
  const lowered = new Map(
    Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
  );
  return {
    headers: { get: (k: string) => lowered.get(k.toLowerCase()) ?? null },
    json: async () => {
      if (body === undefined) throw new SyntaxError('Unexpected end of JSON input');
      return body;
    },
  } as unknown as Request;
}

function okJson(body: Record<string, unknown>) {
  return {
    ok: true,
    status: 200,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

/** Default warden-happy fetch mock; returns 'warden-user-1' as the user id. */
function installFetch() {
  const fetchMock = jest.fn(async (url: string) => {
    if (url.startsWith(`${WARDEN}/api/v1/user`)) {
      return okJson({ id: 'warden-user-1' });
    }
    return okJson({});
  });
  (globalThis as Record<string, unknown>).fetch = fetchMock;
  return fetchMock;
}

function callsTo(fetchMock: jest.Mock, urlPart: string) {
  return fetchMock.mock.calls.filter(([url]) => String(url).includes(urlPart));
}

let warnSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ['queueMicrotask'] }).setSystemTime(NOW);
  for (const k of ENV_KEYS) {
    savedEnv[k] = process.env[k];
    delete process.env[k];
  }
  (process.env as Record<string, string>).NODE_ENV = 'test';
  process.env.ENABLE_TEST_SEED = 'true';
  process.env.TEST_SEED_SECRET = SEED_SECRET;
  process.env.JWT_SECRET = JWT_SECRET;
  process.env.WARDEN_URL = WARDEN;
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  for (const k of ENV_KEYS) {
    if (savedEnv[k] === undefined) delete process.env[k];
    else (process.env as Record<string, string>)[k] = savedEnv[k]!;
  }
  warnSpy.mockRestore();
  errorSpy.mockRestore();
  delete (globalThis as Record<string, unknown>).fetch;
});

describe('route config', () => {
  it('opts out of static optimization and forces the node runtime', () => {
    const { route } = loadRoute();
    expect(route.dynamic).toBe('force-dynamic');
    expect(route.runtime).toBe('nodejs');
  });
});

describe('gating and configuration errors', () => {
  it('returns 404 with no side effects when test helpers are disabled', async () => {
    delete process.env.ENABLE_TEST_SEED;
    const fetchMock = installFetch();
    const { POST, getServiceToken } = loadRoute();

    const res = await POST(makeRequest({ role: 'admin' }));

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual({ error: 'Test seed endpoint is disabled' });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(getServiceToken).not.toHaveBeenCalled();
  });

  it('is enabled via FANGORN_LOCAL_DEV=true as well', async () => {
    delete process.env.ENABLE_TEST_SEED;
    process.env.FANGORN_LOCAL_DEV = 'true';
    installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(200);
  });

  it('returns 401 with no side effects when the secret header is missing', async () => {
    const fetchMock = installFetch();
    const { POST, getServiceToken } = loadRoute();

    const res = await POST(makeRequest({ role: 'admin' }, {}));

    expect(res.status).toBe(401);
    expect(await res.json()).toEqual({ error: 'Unauthorized' });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(getServiceToken).not.toHaveBeenCalled();
  });

  it('returns 401 with no side effects when the secret header is wrong', async () => {
    const fetchMock = installFetch();
    const { POST, getServiceToken } = loadRoute();

    const res = await POST(
      makeRequest({ role: 'admin' }, { 'x-test-seed-secret': 'nope' }),
    );

    expect(res.status).toBe(401);
    expect(await res.json()).toEqual({ error: 'Unauthorized' });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(getServiceToken).not.toHaveBeenCalled();
  });

  it('rejects a wrong secret of the SAME length as the real one', async () => {
    // Exercises the timingSafeEqual branch (equal lengths, unequal bytes) —
    // the length short-circuit alone must not grant access.
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(
      makeRequest({}, { 'x-test-seed-secret': 'X'.repeat(SEED_SECRET.length) }),
    );

    expect(res.status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('fails closed with 500 when enabled but TEST_SEED_SECRET is unset', async () => {
    delete process.env.TEST_SEED_SECRET;
    const fetchMock = installFetch();
    const { POST, getServiceToken } = loadRoute();

    // Even a caller presenting SOME header value must not get through — an
    // unset secret is a misconfiguration, never an open door.
    const res = await POST(
      makeRequest({}, { 'x-test-seed-secret': SEED_SECRET }),
    );

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({
      error: 'TEST_SEED_SECRET not configured',
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(getServiceToken).not.toHaveBeenCalled();
  });

  it('accepts the correct secret and proceeds to seed (200)', async () => {
    installFetch();
    const { POST } = loadRoute();

    const res = await POST(
      makeRequest({}, { 'x-test-seed-secret': SEED_SECRET }),
    );

    expect(res.status).toBe(200);
    expect((await res.json()).success).toBe(true);
  });

  it('runs the secret gate before config checks (401 even without JWT_SECRET)', async () => {
    delete process.env.JWT_SECRET;
    installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}, {}));

    expect(res.status).toBe(401);
  });

  it('returns 500 when JWT_SECRET is missing', async () => {
    delete process.env.JWT_SECRET;
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'JWT_SECRET not configured' });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('returns 500 when WARDEN_URL is missing', async () => {
    delete process.env.WARDEN_URL;
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'WARDEN_URL not configured' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('happy path (defaults, no access token available)', () => {
  it('creates user and session via warden and returns a signed session cookie', async () => {
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body).toMatchObject({
      success: true,
      userId: 'warden-user-1',
      role: 'admin',
      cookieName: 'fangorn_session_token',
    });

    // Expiry is exactly 7 days out.
    const expected = new Date(NOW.getTime() + 7 * 24 * 60 * 60 * 1000);
    expect(body.expiresAt).toBe(expected.toISOString());

    // sessionToken is `<token>.<base64 HMAC-SHA256(token, JWT_SECRET)>`.
    const signed = body.sessionToken as string;
    const dot = signed.indexOf('.');
    expect(dot).toBeGreaterThan(0);
    const token = signed.slice(0, dot);
    const sig = signed.slice(dot + 1);
    expect(sig).toBe(
      createHmac('sha256', JWT_SECRET).update(token).digest('base64'),
    );

    // User creation call.
    const [userUrl, userInit] = fetchMock.mock.calls[0];
    expect(userUrl).toBe(`${WARDEN}/api/v1/user`);
    expect(userInit.method).toBe('POST');
    expect(userInit.headers).toEqual({
      'Content-Type': 'application/json',
      Authorization: 'Bearer svc-token',
    });
    const userBody = JSON.parse(userInit.body);
    expect(userBody).toMatchObject({
      email: 'e2e-admin@fangorn.test',
      name: 'E2E admin User',
      email_verified: true,
    });
    expect(userBody).not.toHaveProperty('role');
    expect(typeof userBody.id).toBe('string');

    // The role is seeded through Warden's test-seed route, for the returned id.
    const [roleUrl, roleInit] = fetchMock.mock.calls[1];
    expect(roleUrl).toBe(`${WARDEN}/api/v1/user/warden-user-1/seeded-role`);
    expect(roleInit.method).toBe('PUT');
    expect(roleInit.headers.Authorization).toBe('Bearer svc-token');
    expect(JSON.parse(roleInit.body)).toEqual({ role: 'admin' });

    // Session creation uses the id RETURNED by warden, not the local one.
    const [sessionUrl, sessionInit] = fetchMock.mock.calls[2];
    expect(sessionUrl).toBe(`${WARDEN}/api/v1/sessions`);
    const sessionBody = JSON.parse(sessionInit.body);
    expect(sessionBody).toMatchObject({
      user_id: 'warden-user-1',
      token,
      expires_at: expected.toISOString(),
      ip_address: '127.0.0.1',
      user_agent: 'Playwright/E2E',
    });

    // No keycloak env and no accessToken in body -> no account calls at all.
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(callsTo(fetchMock, '/api/v1/account')).toHaveLength(0);

    const sessionAttributes = {
      path: '/',
      domain: undefined,
      secure: false,
      httpOnly: true,
      sameSite: 'lax',
    };
    expect(res.cookies.getAll()).toEqual([
      {
        name: 'fangorn_session_token',
        value: signed,
        ...sessionAttributes,
        expires: expected,
      },
      {
        name: 'fangorn_session_data',
        value: '',
        ...sessionAttributes,
        maxAge: 0,
      },
    ]);
  });

  it('falls back to role=admin when the body is not valid JSON', async () => {
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest(undefined));

    expect(res.status).toBe(200);
    expect((await res.json()).role).toBe('admin');
    const userBody = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(userBody.email).toBe('e2e-admin@fangorn.test');
  });
});

describe('account seeding with a provided access token', () => {
  it('deletes old accounts then creates one with the given token and provider', async () => {
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(
      makeRequest({
        role: 'analyst',
        accessToken: 'provided-token',
        providerId: 'keycloak',
      }),
    );

    expect(res.status).toBe(200);
    expect((await res.json()).role).toBe('analyst');

    const userBody = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(userBody.email).toBe('e2e-analyst@fangorn.test');

    // Anything but admin is seeded as a plain user.
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ role: 'user' });

    // DELETE old accounts for the warden-returned user id.
    const [delUrl, delInit] = fetchMock.mock.calls[3];
    expect(delUrl).toBe(`${WARDEN}/api/v1/account?user_id=warden-user-1`);
    expect(delInit.method).toBe('DELETE');
    expect(delInit.headers.Authorization).toBe('Bearer svc-token');

    // POST new account.
    const [acctUrl, acctInit] = fetchMock.mock.calls[4];
    expect(acctUrl).toBe(`${WARDEN}/api/v1/account`);
    expect(acctInit.method).toBe('POST');
    const acctBody = JSON.parse(acctInit.body);
    expect(acctBody).toMatchObject({
      account_id: 'e2e-test-analyst',
      provider_id: 'keycloak',
      user_id: 'warden-user-1',
      access_token: 'provided-token',
      scope: 'openid profile email',
    });
    expect(acctBody.access_token_expires_at).toBe(
      new Date(NOW.getTime() + 55 * 60 * 1000).toISOString(),
    );

    // No keycloak token fetch happened (token was provided).
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });
});

describe('keycloak password-grant fallback', () => {
  beforeEach(() => {
    process.env.KEYCLOAK_INTERNAL_URL = 'http://keycloak.internal';
    process.env.KEYCLOAK_CLIENT_SECRET = 'kc-secret';
  });

  it('fetches a token with default realm/client and seeds the account with it', async () => {
    const fetchMock = jest.fn(async (url: string) => {
      if (url.startsWith(`${WARDEN}/api/v1/user`)) {
        return okJson({ id: 'warden-user-1' });
      }
      if (url.includes('openid-connect/token')) {
        return okJson({ access_token: 'kc-access-token' });
      }
      return okJson({});
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({ role: 'analyst' }));

    expect(res.status).toBe(200);
    const [kcUrl, kcInit] = callsTo(fetchMock, 'openid-connect/token')[0];
    expect(kcUrl).toBe(
      'http://keycloak.internal/realms/fangorn/protocol/openid-connect/token',
    );
    expect(kcInit.method).toBe('POST');
    expect(kcInit.headers).toEqual({
      'Content-Type': 'application/x-www-form-urlencoded',
    });
    const params = kcInit.body as URLSearchParams;
    expect(params.get('grant_type')).toBe('password');
    expect(params.get('client_id')).toBe('fangorn-ui');
    expect(params.get('client_secret')).toBe('kc-secret');
    expect(params.get('username')).toBe('analyst');
    expect(params.get('password')).toBe('analyst');
    expect(params.get('scope')).toBe('openid');

    // The fetched token is written to the account.
    const acctBody = JSON.parse(callsTo(fetchMock, '/api/v1/account')[1][1].body);
    expect(acctBody.access_token).toBe('kc-access-token');
    expect(acctBody.provider_id).toBe('cognito'); // default providerId
  });

  it('uses admin credentials for non-analyst roles and honors realm/client overrides', async () => {
    process.env.NEXT_PUBLIC_KEYCLOAK_REALM = 'custom-realm';
    process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID = 'custom-client';
    const fetchMock = jest.fn(async (url: string) => {
      if (url.startsWith(`${WARDEN}/api/v1/user`)) {
        return okJson({ id: 'warden-user-1' });
      }
      return okJson({ access_token: 'tok' });
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    await POST(makeRequest({ role: 'admin' }));

    const [kcUrl, kcInit] = callsTo(fetchMock, 'openid-connect/token')[0];
    expect(kcUrl).toBe(
      'http://keycloak.internal/realms/custom-realm/protocol/openid-connect/token',
    );
    const params = kcInit.body as URLSearchParams;
    expect(params.get('client_id')).toBe('custom-client');
    expect(params.get('username')).toBe('admin');
    expect(params.get('password')).toBe('admin');
  });

  it('warns and skips account seeding when the token fetch fails', async () => {
    const fetchMock = jest.fn(async (url: string) => {
      if (url.startsWith(`${WARDEN}/api/v1/user`)) {
        return okJson({ id: 'warden-user-1' });
      }
      if (url.includes('openid-connect/token')) {
        return {
          ok: false,
          status: 401,
          json: async () => ({}),
          text: async () => 'invalid_grant',
        };
      }
      return okJson({});
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(200); // still succeeds without an account
    expect(callsTo(fetchMock, '/api/v1/account')).toHaveLength(0);
    expect(warnSpy).toHaveBeenCalledTimes(1);
    expect(warnSpy.mock.calls[0][0]).toContain(
      'Keycloak token fetch failed (401)',
    );
    expect(warnSpy.mock.calls[0][1]).toBe('invalid_grant');
  });
});

describe('warden failure paths', () => {
  it('returns 500 with status and body when user creation fails', async () => {
    const fetchMock = jest.fn(async (url: string) => {
      if (url.startsWith(`${WARDEN}/api/v1/user`)) {
        return {
          ok: false,
          status: 403,
          json: async () => ({}),
          text: async () => 'forbidden',
        };
      }
      return okJson({});
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({
      error: 'Failed to create user: 403 forbidden',
    });
    // No further warden calls after the failure.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('tolerates an unreadable error body on user-create failure', async () => {
    const fetchMock = jest.fn(async () => ({
      ok: false,
      status: 502,
      json: async () => ({}),
      text: async () => {
        throw new Error('stream destroyed');
      },
    }));
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'Failed to create user: 502 ' });
  });

  it('returns 500 with status and body when session creation fails', async () => {
    const fetchMock = jest.fn(async (url: string) => {
      if (url.startsWith(`${WARDEN}/api/v1/user`)) {
        return okJson({ id: 'warden-user-1' });
      }
      return {
        ok: false,
        status: 409,
        json: async () => ({}),
        text: async () => 'conflict',
      };
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({
      error: 'Failed to create session: 409 conflict',
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('returns 500 with status and body when seeding the role fails', async () => {
    const fetchMock = jest.fn(async (url: string) => {
      if (url.endsWith('/seeded-role')) {
        return {
          ok: false,
          status: 404,
          json: async () => ({}),
          text: async () => 'Not Found',
        };
      }
      return okJson({ id: 'warden-user-1' });
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({
      error: 'Failed to seed role: 404 Not Found',
    });
    // No session is minted for a user whose role could not be seeded.
    expect(callsTo(fetchMock, '/api/v1/sessions')).toHaveLength(0);
  });

  it('returns 500 with the error message when the service token fetch throws', async () => {
    installFetch();
    const { POST, getServiceToken } = loadRoute();
    getServiceToken.mockRejectedValue(new Error('token endpoint down'));

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'token endpoint down' });
    expect(errorSpy).toHaveBeenCalledWith('test-seed failed:', expect.any(Error));
  });

  it('returns "Unknown error" for non-Error throws', async () => {
    installFetch();
    const { POST, getServiceToken } = loadRoute();
    getServiceToken.mockRejectedValue('boom');

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'Unknown error' });
  });
});

describe('secure transport (production without FANGORN_LOCAL_DEV)', () => {
  it('uses __Secure- cookie names and the Secure flag', async () => {
    (process.env as Record<string, string>).NODE_ENV = 'production';
    const fetchMock = installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.cookieName).toBe('__Secure-fangorn_session_token');

    const [session, data] = res.cookies.getAll();
    expect(session).toMatchObject({
      name: '__Secure-fangorn_session_token',
      value: body.sessionToken,
      secure: true,
    });
    expect(data).toMatchObject({
      name: '__Secure-fangorn_session_data',
      value: '',
      secure: true,
      maxAge: 0,
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});

describe('cookie domain', () => {
  it('scopes both cookies to COOKIE_DOMAIN when it is set', async () => {
    process.env.COOKIE_DOMAIN = '.fangorn.example';
    installFetch();
    const { POST } = loadRoute();

    const res = await POST(makeRequest({}));

    expect(res.cookies.getAll().map((c) => c.domain)).toEqual([
      '.fangorn.example',
      '.fangorn.example',
    ]);
  });
});
