/**
 * Tests for app/api/workspace-state/[workspaceId]/route.ts (BFF route).
 *
 * CONTRACT (derived from exports, types, and call sites — written before
 * reading implementation internals):
 *
 * GET /api/workspace-state/{workspaceId}
 *   - Requires an authenticated Better Auth session; without one → 401.
 *   - Reads the saved layout for the (workspaceId, userId) pair from Valkey
 *     under a key namespaced by both ids, and returns it as JSON.
 *   - If nothing is stored, or storage fails, returns JSON `null` with 200
 *     (layout state is ephemeral — missing state is not an error).
 *
 * PUT /api/workspace-state/{workspaceId}
 *   - Requires an authenticated session → otherwise 401.
 *   - Verifies workspace membership against Warden (POST
 *     {WARDEN_URL}/api/v1/token/sessions forwarding the caller's cookie);
 *     non-members → 403 with an error body. If WARDEN_URL is unset the
 *     check is skipped (local dev). If the Warden call itself fails,
 *     access is denied (fail closed).
 *   - Persists { layout_tree, annotations, preset_name } (with defaults
 *     [] / null) to Valkey with a 1-year TTL and returns 204.
 *   - Persistence errors are non-fatal: still 204.
 *
 * DELETE /api/workspace-state/{workspaceId}
 *   - Requires session → 401 otherwise; membership check as for PUT → 403.
 *   - Removes the stored layout for the pair and returns 204; deletion
 *     failure is non-fatal (still 204).
 *
 * Isolation of a user's state per (workspace, user) key is part of the
 * contract: two different users / workspaces must not share keys.
 */

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));

jest.mock('next/headers', () => ({
  headers: jest.fn(),
}));

jest.mock('@/lib/auth/valkey-storage', () => {
  const store = {
    get: jest.fn(),
    set: jest.fn(),
    delete: jest.fn(),
  };
  return {
    ValkeySecondaryStorage: jest.fn(() => store),
    __store: store,
  };
});

// jsdom lacks the WHATWG fetch primitives that Next route handlers rely on.
// Polyfill them from Next's bundled edge-runtime BEFORE loading the route.

const streamWeb = require('node:stream/web');
Object.assign(globalThis, {
  ReadableStream: streamWeb.ReadableStream,
  WritableStream: streamWeb.WritableStream,
  TransformStream: streamWeb.TransformStream,
  TextEncoderStream: streamWeb.TextEncoderStream,
  TextDecoderStream: streamWeb.TextDecoderStream,
});
if (typeof globalThis.structuredClone !== 'function') {
  globalThis.structuredClone = require('node:util').structuredClone
    ?? ((v: unknown) => JSON.parse(JSON.stringify(v)));
}
if (typeof globalThis.MessageChannel === 'undefined') {
  Object.assign(globalThis, {
    MessageChannel: require('node:worker_threads').MessageChannel,
  });
}
const primitives = require('next/dist/compiled/@edge-runtime/primitives');
Object.assign(globalThis, {
  Request: primitives.Request,
  Response: primitives.Response,
  Headers: primitives.Headers,
  fetch: primitives.fetch,
});

const {
  GET,
  PUT,
  DELETE,
} = require('@/app/api/workspace-state/[workspaceId]/route');
const { auth } = require('@/lib/auth/better-auth-server');
const { headers } = require('next/headers');


const mockStore = jest.requireMock('@/lib/auth/valkey-storage').__store as {
  get: jest.Mock;
  set: jest.Mock;
  delete: jest.Mock;
};

const getSession = auth.api.getSession as unknown as jest.Mock;
const headersMock = headers as unknown as jest.Mock;

const WORKSPACE_ID = 'ws-123';
const USER_ID = 'user-abc';

function routeParams(workspaceId = WORKSPACE_ID) {
  return { params: Promise.resolve({ workspaceId }) };
}

function makeRequest(method: string, body?: unknown): Request {
  return new Request(`http://localhost/api/workspace-state/${WORKSPACE_ID}`, {
    method,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
}

const ORIGINAL_WARDEN_URL = process.env.WARDEN_URL;

beforeEach(() => {
  jest.clearAllMocks();
  delete process.env.WARDEN_URL;
  getSession.mockResolvedValue({ user: { id: USER_ID } });
  headersMock.mockResolvedValue(new Headers({ cookie: 'session=tok-1' }));
  mockStore.get.mockResolvedValue(null);
  mockStore.set.mockResolvedValue(undefined);
  mockStore.delete.mockResolvedValue(undefined);
  global.fetch = jest.fn().mockResolvedValue({ ok: true });
});

afterAll(() => {
  if (ORIGINAL_WARDEN_URL === undefined) {
    delete process.env.WARDEN_URL;
  } else {
    process.env.WARDEN_URL = ORIGINAL_WARDEN_URL;
  }
});

describe('GET /api/workspace-state/{workspaceId}', () => {
  it('returns 401 when there is no session', async () => {
    getSession.mockResolvedValue(null);

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(401);
    expect(mockStore.get).not.toHaveBeenCalled();
  });

  it('returns 401 when the session has no user id', async () => {
    getSession.mockResolvedValue({ user: {} });

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(401);
  });

  it('returns 401 when session lookup throws', async () => {
    getSession.mockRejectedValue(new Error('auth backend down'));

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(401);
  });

  it('returns the stored layout, keyed by workspace AND user id', async () => {
    const layout = {
      layout_tree: { type: 'split', children: ['a', 'b'] },
      annotations: [{ id: 'n1' }],
      preset_name: 'quad',
    };
    // ValkeySecondaryStorage.get() JSON-parses internally and returns the
    // parsed OBJECT — not a string. The mock must match that contract or it
    // hides the double-parse bug (route re-parsing an object → null).
    mockStore.get.mockImplementation(async (key: string) =>
      key === `layout:${WORKSPACE_ID}:${USER_ID}` ? layout : null,
    );

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toEqual(layout);
  });

  it('does not return another user/workspace state (key isolation)', async () => {
    // Storage only has state for a DIFFERENT workspace (parsed-object contract)
    mockStore.get.mockImplementation(async (key: string) =>
      key === `layout:other-ws:${USER_ID}`
        ? { layout_tree: 'x' }
        : null,
    );

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toBeNull();
  });

  it('returns JSON null with 200 when nothing is stored', async () => {
    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toBeNull();
  });

  it('returns JSON null with 200 when storage read fails', async () => {
    mockStore.get.mockRejectedValue(new Error('valkey unreachable'));

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toBeNull();
  });

  it('returns JSON null with 200 when the store yields a non-object (corrupt/raw string)', async () => {
    // If the stored payload wasn't valid JSON, ValkeySecondaryStorage.get()
    // returns the raw string rather than an object. That is not a usable
    // layout, so the route must map it to null (not echo the string).
    mockStore.get.mockResolvedValue('{not-json');

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toBeNull();
  });

  it('does not double-parse the store value (regression: remote hydration)', async () => {
    // ValkeySecondaryStorage.get() already returns a parsed object. The route
    // must NOT JSON.parse it again — doing so coerced the object to
    // "[object Object]", threw, and returned null for every stored layout,
    // silently disabling cross-device restore (localStorage-only fallback).
    const layout = {
      layout_tree: { type: 'single', viewport: 'map' },
      annotations: [],
      preset_name: null,
    };
    mockStore.get.mockResolvedValue(layout);

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toEqual(layout);
  });
});

describe('PUT /api/workspace-state/{workspaceId}', () => {
  const body = {
    layout_tree: { type: 'single', viewport: 'v1' },
    annotations: [{ id: 'a1', text: 'note' }],
    preset_name: 'dual',
  };

  it('returns 401 and does not persist when there is no session', async () => {
    getSession.mockResolvedValue(null);

    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(401);
    expect(mockStore.set).not.toHaveBeenCalled();
  });

  it('persists the layout under the workspace/user key with a 1-year TTL and returns 204', async () => {
    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(204);
    expect(mockStore.set).toHaveBeenCalledTimes(1);
    const [key, value, ttl] = mockStore.set.mock.calls[0];
    expect(key).toBe(`layout:${WORKSPACE_ID}:${USER_ID}`);
    expect(JSON.parse(value)).toEqual(body);
    expect(ttl).toBe(31536000);
  });

  it('defaults annotations to [] and preset_name to null when omitted', async () => {
    const res = await PUT(
      makeRequest('PUT', { layout_tree: { type: 'single' } }),
      routeParams(),
    );

    expect(res.status).toBe(204);
    const [, value] = mockStore.set.mock.calls[0];
    expect(JSON.parse(value)).toEqual({
      layout_tree: { type: 'single' },
      annotations: [],
      preset_name: null,
    });
  });

  it('skips the Warden membership check when WARDEN_URL is unset', async () => {
    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(204);
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('checks membership with Warden, forwarding the caller cookie, and saves when member', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';

    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(204);
    expect(mockStore.set).toHaveBeenCalledTimes(1);
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toBe('http://warden:8000/api/v1/token/sessions');
    expect(init.method).toBe('POST');
    expect(init.headers.cookie).toBe('session=tok-1');
    expect(JSON.parse(init.body)).toEqual({
      workspace_id: WORKSPACE_ID,
      scope: ['read'],
    });
  });

  it('returns 403 with an error body and does not persist when Warden denies membership', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    (global.fetch as jest.Mock).mockResolvedValue({ ok: false });

    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(403);
    await expect(res.json()).resolves.toEqual({
      error: 'Not a member of this workspace',
    });
    expect(mockStore.set).not.toHaveBeenCalled();
  });

  it('fails closed (403) when the Warden call throws', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    (global.fetch as jest.Mock).mockRejectedValue(new Error('conn refused'));

    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(403);
    expect(mockStore.set).not.toHaveBeenCalled();
  });

  it('returns 204 without persisting when the request body is not valid JSON', async () => {
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    const req = new Request(
      `http://localhost/api/workspace-state/${WORKSPACE_ID}`,
      { method: 'PUT', body: 'not-json{' },
    );

    const res = await PUT(req, routeParams());

    expect(res.status).toBe(204);
    expect(mockStore.set).not.toHaveBeenCalled();
    errorSpy.mockRestore();
  });

  it('treats storage write failure as non-fatal (still 204)', async () => {
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    mockStore.set.mockRejectedValue(new Error('valkey down'));

    const res = await PUT(makeRequest('PUT', body), routeParams());

    expect(res.status).toBe(204);
    errorSpy.mockRestore();
  });
});

describe('DELETE /api/workspace-state/{workspaceId}', () => {
  it('returns 401 and does not delete when there is no session', async () => {
    getSession.mockResolvedValue(null);

    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(401);
    expect(mockStore.delete).not.toHaveBeenCalled();
  });

  it('returns 403 and does not delete when Warden denies membership', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    (global.fetch as jest.Mock).mockResolvedValue({ ok: false });

    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(403);
    await expect(res.json()).resolves.toEqual({
      error: 'Not a member of this workspace',
    });
    expect(mockStore.delete).not.toHaveBeenCalled();
  });

  it('deletes the workspace/user key and returns 204', async () => {
    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(204);
    expect(mockStore.delete).toHaveBeenCalledTimes(1);
    expect(mockStore.delete).toHaveBeenCalledWith(
      `layout:${WORKSPACE_ID}:${USER_ID}`,
    );
  });

  it('treats deletion failure as non-fatal (still 204)', async () => {
    mockStore.delete.mockRejectedValue(new Error('valkey down'));

    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(204);
  });
});
