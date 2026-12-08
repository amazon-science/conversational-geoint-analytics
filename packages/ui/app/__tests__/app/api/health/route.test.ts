/**
 * Contract for app/api/health/route.ts (derived from exports and usage as a
 * container health-check endpoint):
 *
 * GET():
 *  - Returns HTTP 200 with JSON body:
 *      { status: 'healthy', timestamp: <ISO string>, environment, version,
 *        checks: { server: true, ...conditional } }
 *  - `environment` mirrors NODE_ENV, defaulting to 'development' when unset.
 *  - `version` mirrors APP_VERSION, defaulting to 'unknown' when unset.
 *  - In a production build (NODE_ENV === 'production') the checks object
 *    additionally reports:
 *      - auth_configured: true iff JWT_SECRET is set
 *      - auth_provider: true iff at least one of
 *        NEXT_PUBLIC_COGNITO_CLIENT_ID / NEXT_PUBLIC_KEYCLOAK_CLIENT_ID /
 *        NEXT_PUBLIC_MICROSOFT_CLIENT_ID is set
 *  - In non-production builds these keys are absent.
 *  - Response carries 'Cache-Control: no-cache, no-store, must-revalidate'.
 *  - If anything throws while building the response, returns HTTP 503 with
 *    { status: 'unhealthy', error: <message or 'Unknown error'>, timestamp }
 *    and the same Cache-Control header.
 *
 * HEAD():
 *  - Returns an empty (null-body) HTTP 200 response.
 *
 * Exports runtime='nodejs' and dynamic='force-dynamic' route config.
 */

// Boundary mock: next/server's NextResponse is framework plumbing that is not
// available in the jsdom test environment. The mock faithfully records the
// body/init so tests assert on the real handler output.
jest.mock('next/server', () => ({
  NextResponse: {
    json: (body: unknown, init?: { status?: number; headers?: Record<string, string> }) => ({
      __kind: 'json',
      status: init?.status ?? 200,
      headers: init?.headers ?? {},
      json: async () => body,
    }),
  },
}));

// jsdom does not ship a fetch Response; provide a minimal stand-in for HEAD().
if (typeof (globalThis as Record<string, unknown>).Response === 'undefined') {
  class MinimalResponse {
    body: unknown;
    status: number;
    constructor(body: unknown, init?: { status?: number }) {
      this.body = body;
      this.status = init?.status ?? 200;
    }
  }
  (globalThis as Record<string, unknown>).Response = MinimalResponse;
}

type RouteModule = typeof import('@/app/api/health/route');

const ORIGINAL_ENV = process.env;

/**
 * Load a fresh copy of the route module (and its lib/env dependency, whose
 * flags are computed at import time) under the given environment variables.
 */
function loadRoute(envOverrides: Record<string, string | undefined>): RouteModule {
  jest.resetModules();
  process.env = { ...ORIGINAL_ENV };
  delete process.env.APP_VERSION;
  delete process.env.JWT_SECRET;
  delete process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID;
  delete process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID;
  delete process.env.NEXT_PUBLIC_MICROSOFT_CLIENT_ID;
  for (const [key, value] of Object.entries(envOverrides)) {
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
  let mod: RouteModule;
  jest.isolateModules(() => {

    mod = require('@/app/api/health/route');
  });
  return mod!;
}

afterEach(() => {
  process.env = ORIGINAL_ENV;
  jest.restoreAllMocks();
});

describe('GET /api/health', () => {
  it('returns 200 healthy with server check and no-cache headers in non-production', async () => {
    const { GET } = loadRoute({ NODE_ENV: 'test' });
    const res = (await GET()) as unknown as {
      status: number;
      headers: Record<string, string>;
      json: () => Promise<Record<string, unknown>>;
    };

    expect(res.status).toBe(200);
    expect(res.headers['Cache-Control']).toBe(
      'no-cache, no-store, must-revalidate',
    );

    const body = await res.json();
    expect(body.status).toBe('healthy');
    expect(body.environment).toBe('test');
    expect(body.version).toBe('unknown');
    expect(typeof body.timestamp).toBe('string');
    // Round-trips as a valid ISO date
    expect(new Date(body.timestamp as string).toISOString()).toBe(body.timestamp);
    // Production-only checks must be absent outside production builds
    expect(body.checks).toEqual({ server: true });
  });

  it('defaults environment to "development" when NODE_ENV is unset', async () => {
    const { GET } = loadRoute({ NODE_ENV: undefined });
    const res = (await GET()) as unknown as {
      json: () => Promise<Record<string, unknown>>;
    };
    const body = await res.json();
    expect(body.environment).toBe('development');
  });

  it('reports APP_VERSION when set', async () => {
    const { GET } = loadRoute({ NODE_ENV: 'test', APP_VERSION: '1.2.3' });
    const res = (await GET()) as unknown as {
      json: () => Promise<Record<string, unknown>>;
    };
    const body = await res.json();
    expect(body.version).toBe('1.2.3');
  });

  it('flags missing auth configuration in production builds', async () => {
    const { GET } = loadRoute({ NODE_ENV: 'production' });
    const res = (await GET()) as unknown as {
      status: number;
      json: () => Promise<Record<string, unknown>>;
    };
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(body.checks).toEqual({
      server: true,
      auth_configured: false,
      auth_provider: false,
    });
  });

  it('passes auth checks in production when JWT secret and a provider are configured', async () => {
    const { GET } = loadRoute({
      NODE_ENV: 'production',
      JWT_SECRET: 's3cret',
      NEXT_PUBLIC_COGNITO_CLIENT_ID: 'cognito-client',
    });
    const res = (await GET()) as unknown as {
      json: () => Promise<Record<string, unknown>>;
    };
    const body = await res.json();
    expect(body.checks).toEqual({
      server: true,
      auth_configured: true,
      auth_provider: true,
    });
  });

  it.each([
    ['NEXT_PUBLIC_KEYCLOAK_CLIENT_ID', 'keycloak-client'],
    ['NEXT_PUBLIC_MICROSOFT_CLIENT_ID', 'ms-client'],
  ])('accepts %s alone as a configured auth provider', async (key, value) => {
    const { GET } = loadRoute({ NODE_ENV: 'production', [key]: value });
    const res = (await GET()) as unknown as {
      json: () => Promise<Record<string, unknown>>;
    };
    const body = await res.json();
    expect((body.checks as Record<string, boolean>).auth_provider).toBe(true);
  });

  it('returns 503 unhealthy with the error message when health assembly throws', async () => {
    const { GET } = loadRoute({ NODE_ENV: 'test' });
    jest.spyOn(console, 'error').mockImplementation(() => {});
    jest
      .spyOn(Date.prototype, 'toISOString')
      .mockImplementationOnce(() => {
        throw new Error('clock unavailable');
      });

    const res = (await GET()) as unknown as {
      status: number;
      headers: Record<string, string>;
      json: () => Promise<Record<string, unknown>>;
    };

    expect(res.status).toBe(503);
    expect(res.headers['Cache-Control']).toBe(
      'no-cache, no-store, must-revalidate',
    );
    const body = await res.json();
    expect(body.status).toBe('unhealthy');
    expect(body.error).toBe('clock unavailable');
    expect(typeof body.timestamp).toBe('string');
  });

  it('reports "Unknown error" for non-Error throwables', async () => {
    const { GET } = loadRoute({ NODE_ENV: 'test' });
    jest.spyOn(console, 'error').mockImplementation(() => {});
    jest
      .spyOn(Date.prototype, 'toISOString')
      .mockImplementationOnce(() => {

        throw 'string failure';
      });

    const res = (await GET()) as unknown as {
      status: number;
      json: () => Promise<Record<string, unknown>>;
    };
    expect(res.status).toBe(503);
    const body = await res.json();
    expect(body.error).toBe('Unknown error');
  });
});

describe('HEAD /api/health', () => {
  it('returns an empty 200 response', async () => {
    const { HEAD } = loadRoute({ NODE_ENV: 'test' });
    const res = (await HEAD()) as unknown as { status: number; body: unknown };
    expect(res.status).toBe(200);
    expect(res.body).toBeNull();
  });
});

describe('route segment config', () => {
  it('runs on the nodejs runtime and is force-dynamic', () => {
    const mod = loadRoute({ NODE_ENV: 'test' });
    expect(mod.runtime).toBe('nodejs');
    expect(mod.dynamic).toBe('force-dynamic');
  });
});
