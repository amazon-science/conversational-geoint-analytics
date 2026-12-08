/**
 * Tests for app/api/auth/[...all]/route.ts — the better-auth catch-all route.
 *
 * Observable contract (derived from exports, better-auth's toNextJsHandler
 * shape, and the module docs):
 *
 * - Exports `dynamic = 'force-dynamic'` and `runtime = 'nodejs'` route config.
 *
 * - POST(req):
 *   - Delegates to the better-auth POST handler and returns its Response
 *     unchanged (same object).
 *   - For sign-in paths (`/sign-in/<provider>`) that return 200 with a JSON
 *     body containing `url`, logs '[AUTH] OAuth sign-in initiated' including
 *     provider, IdP host, scopes, PKCE presence, and redirect_uri. Non-JSON
 *     200 sign-in bodies do not throw and are returned untouched.
 *   - For any response with status >= 400, logs '[AUTH] POST error' with the
 *     path, status, and the first 300 chars of the body — without consuming
 *     the returned response's body (uses a clone).
 *
 * - GET(req):
 *   - `/api/auth/error`: returns a 200 text/html page that names the error
 *     code (default 'unknown_error'), includes the error_description when
 *     present, and includes a human-readable diagnostic block for known
 *     codes (e.g. oauth_code_verification_failed, state_mismatch); no
 *     diagnostic block for unknown codes. Logs the error server-side. The
 *     better-auth handler is NOT invoked for this path.
 *   - Callback paths (containing '/callback/'): delegates to the better-auth
 *     GET handler and returns its response unchanged; logs the callback
 *     receipt; when the redirect Location contains `error=<code>` logs
 *     '[AUTH] OAuth callback failed' with the decoded code and its
 *     diagnostic; when set-cookie contains session_token logs success.
 *     Exceptions from the handler propagate (better-auth throws redirects).
 *   - `/api/auth/get-id-token`: resolves the session via
 *     auth.api.getSession(headers):
 *       - no session / no user id -> 401 { error: 'No session found' }
 *       - fetches `${WARDEN_URL}/api/v1/user/<encoded id>/logout` with a
 *         Bearer service token; non-ok -> 404 { error: 'No ID token found' }
 *       - ok with { id_token } -> 200 { idToken }
 *       - ok without id_token -> 404 { error: 'No ID token found' }
 *       - any thrown error -> 500 { error: 'Failed to get ID token' }
 *   - All other paths: passes straight through to the better-auth GET
 *     handler and returns its response.
 */

// ---------------------------------------------------------------------------
// Boundary mocks
// ---------------------------------------------------------------------------

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));

jest.mock('@/lib/auth/service-token', () => ({
  getServiceToken: jest.fn(),
}));

jest.mock('better-auth/next-js', () => {
  const GET = jest.fn();
  const POST = jest.fn();
  return {
    toNextJsHandler: jest.fn(() => ({ GET, POST })),
    __handlers: { GET, POST },
  };
});

// ---------------------------------------------------------------------------
// Minimal fetch-API polyfills for jsdom (Response/Request are undefined)
// ---------------------------------------------------------------------------

class FakeResponse {
  private _body: string;
  bodyUsed = false;
  status: number;
  headers: Headers;

  constructor(
    body: string,
    init?: { status?: number; headers?: Record<string, string> | Headers },
  ) {
    this._body = body;
    this.status = init?.status ?? 200;
    this.headers = new Headers(init?.headers);
  }

  static json(body: unknown, init?: { status?: number }) {
    return new FakeResponse(JSON.stringify(body), {
      status: init?.status ?? 200,
      headers: { 'content-type': 'application/json' },
    });
  }

  clone() {
    // Mirror the real fetch spec: cloning a consumed response throws.
    if (this.bodyUsed) {
      throw new TypeError('Failed to execute clone: Response body is already used');
    }
    return new FakeResponse(this._body, {
      status: this.status,
      headers: this.headers,
    });
  }

  private consume(): string {
    // Mirror the real fetch spec: a body may only be read once.
    if (this.bodyUsed) {
      throw new TypeError('Body has already been consumed');
    }
    this.bodyUsed = true;
    return this._body;
  }

  async json() {
    return JSON.parse(this.consume());
  }

  async text() {
    return this.consume();
  }
}

(globalThis as Record<string, unknown>).Response = FakeResponse;

function makeRequest(url: string, headers: Record<string, string> = {}) {
  return { url, headers: new Headers(headers) } as unknown as Request;
}

// ---------------------------------------------------------------------------
// Module under test + mocked deps
// ---------------------------------------------------------------------------


const route = require('@/app/api/auth/[...all]/route') as {
  GET: (req: Request) => Promise<FakeResponse>;
  POST: (req: Request) => Promise<FakeResponse>;
  dynamic: string;
  runtime: string;
};


const { __handlers: handlers } = require('better-auth/next-js') as {
  __handlers: { GET: jest.Mock; POST: jest.Mock };
};


const { auth } = require('@/lib/auth/better-auth-server') as {
  auth: { api: { getSession: jest.Mock } };
};


const { getServiceToken } = require('@/lib/auth/service-token') as {
  getServiceToken: jest.Mock;
};

const BASE = 'http://localhost:3000';

let logSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;
let savedWardenUrl: string | undefined;

beforeEach(() => {
  jest.clearAllMocks();
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  savedWardenUrl = process.env.WARDEN_URL;
  process.env.WARDEN_URL = 'http://warden.internal';
  (globalThis as Record<string, unknown>).fetch = jest.fn();
});

afterEach(() => {
  logSpy.mockRestore();
  errorSpy.mockRestore();
  if (savedWardenUrl === undefined) delete process.env.WARDEN_URL;
  else process.env.WARDEN_URL = savedWardenUrl;
  delete (globalThis as Record<string, unknown>).fetch;
});

describe('route config', () => {
  it('opts out of static optimization and forces the node runtime', () => {
    expect(route.dynamic).toBe('force-dynamic');
    expect(route.runtime).toBe('nodejs');
  });
});

// ---------------------------------------------------------------------------
// POST
// ---------------------------------------------------------------------------

describe('POST', () => {
  it('returns the better-auth response unchanged for non-sign-in paths', async () => {
    const upstream = new FakeResponse('{"ok":true}', { status: 200 });
    handlers.POST.mockResolvedValue(upstream);

    const res = await route.POST(makeRequest(`${BASE}/api/auth/sign-out`));

    expect(res).toBe(upstream);
    expect(handlers.POST.mock.calls[0][0].url).toBe(`${BASE}/api/auth/sign-out`);
    // No sign-in log for a non-sign-in path
    expect(logSpy).not.toHaveBeenCalled();
    expect(errorSpy).not.toHaveBeenCalled();
  });

  it('logs OAuth sign-in initiation details from the authorization URL', async () => {
    const authUrl =
      'https://idp.example.com:8443/oauth2/authorize?scope=openid+profile' +
      '&code_challenge=abc&redirect_uri=' +
      encodeURIComponent('http://localhost:3000/api/auth/oauth2/callback/keycloak');
    handlers.POST.mockResolvedValue(
      new FakeResponse(JSON.stringify({ url: authUrl }), { status: 200 }),
    );

    const res = await route.POST(
      makeRequest(`${BASE}/api/auth/sign-in/oauth2/keycloak`),
    );

    expect(res.status).toBe(200);
    expect(logSpy).toHaveBeenCalledTimes(1);
    const [msg, details] = logSpy.mock.calls[0];
    expect(msg).toBe('[AUTH] OAuth sign-in initiated');
    expect(details).toEqual({
      provider: 'keycloak',
      idpHost: 'idp.example.com:8443',
      scopes: 'openid profile',
      hasPKCE: true,
      redirectUri: 'http://localhost:3000/api/auth/oauth2/callback/keycloak',
    });
  });

  it('defaults the IdP port to 443 and reports missing PKCE', async () => {
    handlers.POST.mockResolvedValue(
      new FakeResponse(JSON.stringify({ url: 'https://idp.example.com/auth' })),
    );

    await route.POST(makeRequest(`${BASE}/api/auth/sign-in/social`));

    const details = logSpy.mock.calls[0][1];
    expect(details.idpHost).toBe('idp.example.com:443');
    expect(details.hasPKCE).toBe(false);
  });

  it('tolerates non-JSON sign-in responses and returns them untouched', async () => {
    const upstream = new FakeResponse('not-json', { status: 200 });
    handlers.POST.mockResolvedValue(upstream);

    const res = await route.POST(
      makeRequest(`${BASE}/api/auth/sign-in/email`),
    );

    expect(res).toBe(upstream);
    expect(await res.text()).toBe('not-json');
    expect(logSpy).not.toHaveBeenCalled();
  });

  it('does not log sign-in initiation when the JSON body lacks a url', async () => {
    handlers.POST.mockResolvedValue(
      new FakeResponse(JSON.stringify({ token: 'abc' }), { status: 200 }),
    );

    await route.POST(makeRequest(`${BASE}/api/auth/sign-in/email`));

    expect(logSpy).not.toHaveBeenCalled();
  });

  it('logs errors (truncated to 300 chars) for >=400 responses without consuming the body', async () => {
    const longBody = 'x'.repeat(500);
    const upstream = new FakeResponse(longBody, { status: 401 });
    handlers.POST.mockResolvedValue(upstream);

    const res = await route.POST(makeRequest(`${BASE}/api/auth/sign-out`));

    expect(res).toBe(upstream);
    expect(await res.text()).toBe(longBody); // body still readable
    expect(errorSpy).toHaveBeenCalledTimes(1);
    const [msg, details] = errorSpy.mock.calls[0];
    expect(msg).toBe('[AUTH] POST error');
    expect(details.path).toBe('/api/auth/sign-out');
    expect(details.status).toBe(401);
    expect(details.body).toHaveLength(300);
  });

  it('does not log errors for successful responses', async () => {
    handlers.POST.mockResolvedValue(new FakeResponse('ok', { status: 302 }));

    await route.POST(makeRequest(`${BASE}/api/auth/sign-out`));

    expect(errorSpy).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// GET — error page
// ---------------------------------------------------------------------------

describe('GET /api/auth/error', () => {
  it('renders an HTML error page with a diagnostic for known error codes', async () => {
    const res = await route.GET(
      makeRequest(
        `${BASE}/api/auth/error?error=oauth_code_verification_failed&error_description=bad+exchange`,
        { referer: 'http://localhost:3000/auth/login' },
      ),
    );

    expect(res.status).toBe(200);
    expect(res.headers.get('Content-Type')).toBe('text/html');
    const html = await res.text();
    expect(html).toContain('Authentication Error');
    expect(html).toContain('error: oauth_code_verification_failed');
    expect(html).toContain('description: bad exchange');
    expect(html).toContain('Token exchange failed');
    // Handler is bypassed for the error page
    expect(handlers.GET).not.toHaveBeenCalled();

    // Server-side error log with full context
    expect(errorSpy).toHaveBeenCalledTimes(1);
    const [msg, details] = errorSpy.mock.calls[0];
    expect(msg).toBe('[AUTH] OAuth error redirected to error page');
    expect(details).toMatchObject({
      errorCode: 'oauth_code_verification_failed',
      errorDescription: 'bad exchange',
      referer: 'http://localhost:3000/auth/login',
    });
    expect(details.diagnostic).toContain('Token exchange failed');
  });

  it('omits the diagnostic block for unknown error codes', async () => {
    const res = await route.GET(
      makeRequest(`${BASE}/api/auth/error?error=something_weird`),
    );

    const html = await res.text();
    expect(html).toContain('error: something_weird');
    expect(html).not.toContain('class="diagnostic"');
    expect(html).not.toContain('description:');
  });

  it('defaults to unknown_error when no error param is given', async () => {
    const res = await route.GET(makeRequest(`${BASE}/api/auth/error`));

    const html = await res.text();
    expect(html).toContain('error: unknown_error');
  });

  it('renders markup in error and error_description as text', async () => {
    const code = '<script>alert(1)</script>';
    const desc = '"><img src=x onerror=alert(2)>';
    const res = await route.GET(
      makeRequest(
        `${BASE}/api/auth/error?error=${encodeURIComponent(code)}` +
          `&error_description=${encodeURIComponent(desc)}`,
      ),
    );

    const html = await res.text();
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<img');
    expect(html).toContain('error: &lt;script&gt;alert(1)&lt;/script&gt;');
    expect(html).toContain(
      'description: &quot;&gt;&lt;img src=x onerror=alert(2)&gt;',
    );
  });

  it('does not resolve inherited Object keys as diagnostics', async () => {
    const res = await route.GET(
      makeRequest(`${BASE}/api/auth/error?error=constructor`),
    );

    const html = await res.text();
    expect(html).not.toContain('class="diagnostic"');
    expect(html).not.toContain('[native code]');
  });

  it('includes the state_mismatch diagnostic', async () => {
    const res = await route.GET(
      makeRequest(`${BASE}/api/auth/error?error=state_mismatch`),
    );

    const html = await res.text();
    expect(html).toContain('OAuth state cookie did not match');
  });

  it('tells the user the sign-in service is unavailable and links back to retry', async () => {
    const res = await route.GET(
      makeRequest(`${BASE}/api/auth/error?error=session_service_unavailable`),
    );

    const html = await res.text();
    expect(html).toContain('sign-in service did not respond');
    expect(html).toContain('href="/"');
  });
});

// ---------------------------------------------------------------------------
// GET — OAuth callback
// ---------------------------------------------------------------------------

describe('GET oauth callback', () => {
  const callbackUrl = `${BASE}/api/auth/oauth2/callback/keycloak?code=abc&state=xyz&iss=https%3A%2F%2Fidp`;

  it('delegates to the handler, returns its response, and logs receipt', async () => {
    const upstream = new FakeResponse('', {
      status: 302,
      headers: { location: '/' },
    });
    handlers.GET.mockResolvedValue(upstream);

    const res = await route.GET(makeRequest(callbackUrl));

    expect(res).toBe(upstream);
    expect(handlers.GET.mock.calls[0][0].url).toBe(callbackUrl);
    const receipt = logSpy.mock.calls.find(
      (c) => c[0] === '[AUTH] OAuth callback received',
    );
    expect(receipt).toBeDefined();
    expect(receipt![1]).toEqual({
      provider: 'keycloak',
      hasCode: true,
      hasState: true,
      issuer: 'https://idp',
    });
  });

  it('logs success when the response sets a session cookie', async () => {
    handlers.GET.mockResolvedValue(
      new FakeResponse('', {
        status: 302,
        headers: {
          location: '/',
          'set-cookie': 'better-auth.session_token=tok; Path=/; HttpOnly',
        },
      }),
    );

    await route.GET(makeRequest(callbackUrl));

    const success = logSpy.mock.calls.find(
      (c) => c[0] === '[AUTH] OAuth callback succeeded',
    );
    expect(success).toBeDefined();
    expect(success![1]).toEqual({ provider: 'keycloak', sessionCreated: true });
    expect(errorSpy).not.toHaveBeenCalled();
  });

  it('logs a decoded error code and its diagnostic when redirected with error=', async () => {
    handlers.GET.mockResolvedValue(
      new FakeResponse('', {
        status: 302,
        headers: {
          location:
            '/api/auth/error?error=please%5Frestart%5Fthe%5Fprocess&x=1',
        },
      }),
    );

    const res = await route.GET(makeRequest(callbackUrl));

    expect(res.status).toBe(302);
    expect(errorSpy).toHaveBeenCalledTimes(1);
    const [msg, details] = errorSpy.mock.calls[0];
    expect(msg).toBe('[AUTH] OAuth callback failed');
    expect(details.errorCode).toBe('please_restart_the_process');
    expect(details.diagnostic).toContain('OAuth state data not found');
    expect(details.provider).toBe('keycloak');
  });

  it('reports "No diagnostic available" for unrecognized callback errors', async () => {
    handlers.GET.mockResolvedValue(
      new FakeResponse('', {
        status: 302,
        headers: { location: '/api/auth/error?error=mystery_code' },
      }),
    );

    await route.GET(makeRequest(callbackUrl));

    expect(errorSpy.mock.calls[0][1]).toMatchObject({
      errorCode: 'mystery_code',
      diagnostic: 'No diagnostic available',
    });
  });

  it('propagates exceptions thrown by the better-auth handler', async () => {
    const redirect = new Error('NEXT_REDIRECT');
    handlers.GET.mockRejectedValue(redirect);

    await expect(route.GET(makeRequest(callbackUrl))).rejects.toBe(redirect);
  });

  it('handles generic /callback/ paths and missing params', async () => {
    handlers.GET.mockResolvedValue(new FakeResponse('', { status: 302 }));

    await route.GET(makeRequest(`${BASE}/api/auth/callback/cognito`));

    const receipt = logSpy.mock.calls.find(
      (c) => c[0] === '[AUTH] OAuth callback received',
    );
    expect(receipt![1]).toEqual({
      provider: 'cognito',
      hasCode: false,
      hasState: false,
      issuer: null,
    });
  });
});

// ---------------------------------------------------------------------------
// GET — id-token endpoint
// ---------------------------------------------------------------------------

describe('GET /api/auth/get-id-token', () => {
  const idTokenUrl = `${BASE}/api/auth/get-id-token`;

  it('returns 401 when there is no session', async () => {
    auth.api.getSession.mockResolvedValue(null);

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(401);
    expect(await res.json()).toEqual({ error: 'No session found' });
    expect(globalThis.fetch).not.toHaveBeenCalled();
    expect(handlers.GET).not.toHaveBeenCalled();
  });

  it('returns 401 when the session user has no id', async () => {
    auth.api.getSession.mockResolvedValue({ user: {} });

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(401);
    expect(await res.json()).toEqual({ error: 'No session found' });
  });

  it('returns the id token from warden using a bearer service token', async () => {
    auth.api.getSession.mockResolvedValue({ user: { id: 'user@example.com' } });
    getServiceToken.mockResolvedValue('svc-token');
    (globalThis.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      json: async () => ({ id_token: 'the-id-token' }),
    });

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ idToken: 'the-id-token' });
    const [fetchUrl, fetchInit] = (globalThis.fetch as jest.Mock).mock.calls[0];
    expect(fetchUrl).toBe(
      'http://warden.internal/api/v1/user/user%40example.com/logout',
    );
    expect(fetchInit.headers.Authorization).toBe('Bearer svc-token');
  });

  it('returns 404 when warden responds non-ok', async () => {
    auth.api.getSession.mockResolvedValue({ user: { id: 'u1' } });
    getServiceToken.mockResolvedValue('svc-token');
    (globalThis.fetch as jest.Mock).mockResolvedValue({ ok: false, status: 404 });

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual({ error: 'No ID token found' });
  });

  it('returns 404 when warden responds ok but without an id_token', async () => {
    auth.api.getSession.mockResolvedValue({ user: { id: 'u1' } });
    getServiceToken.mockResolvedValue('svc-token');
    (globalThis.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      json: async () => ({}),
    });

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual({ error: 'No ID token found' });
  });

  it('returns 500 when the session lookup throws', async () => {
    auth.api.getSession.mockRejectedValue(new Error('db down'));

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'Failed to get ID token' });
    expect(errorSpy).toHaveBeenCalledWith(
      '[AUTH] Error getting ID token:',
      expect.any(Error),
    );
  });

  it('returns 500 when the warden fetch throws', async () => {
    auth.api.getSession.mockResolvedValue({ user: { id: 'u1' } });
    getServiceToken.mockResolvedValue('svc-token');
    (globalThis.fetch as jest.Mock).mockRejectedValue(new Error('network'));

    const res = await route.GET(makeRequest(idTokenUrl));

    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: 'Failed to get ID token' });
  });
});

// ---------------------------------------------------------------------------
// GET — pass-through
// ---------------------------------------------------------------------------

describe('GET pass-through', () => {
  it('forwards all other paths to the better-auth handler unchanged', async () => {
    const upstream = new FakeResponse('{"session":null}', { status: 200 });
    handlers.GET.mockResolvedValue(upstream);

    const res = await route.GET(makeRequest(`${BASE}/api/auth/get-session`));

    expect(res).toBe(upstream);
    expect(handlers.GET.mock.calls[0][0].url).toBe(`${BASE}/api/auth/get-session`);
    expect(logSpy).not.toHaveBeenCalled();
    expect(errorSpy).not.toHaveBeenCalled();
  });
});
