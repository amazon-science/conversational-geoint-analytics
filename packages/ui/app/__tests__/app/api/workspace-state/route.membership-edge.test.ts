/**
 * Complementary tests for app/api/workspace-state/[workspaceId]/route.ts.
 *
 * The primary suite (route.test.ts) covers auth, persistence, key isolation,
 * and the main Warden membership paths. This file covers the remaining
 * contract edges NOT exercised there:
 *
 * CONTRACT (derived from exports/types/call sites before reading internals):
 *
 * - Warden membership check forwards the caller's cookie header verbatim;
 *   when the incoming request has NO cookie header, an empty cookie string
 *   is sent (the check still runs — absence of cookies is not an error).
 * - DELETE, like PUT, fails closed: if the Warden call itself throws, the
 *   route returns 403 and does not touch storage.
 * - DELETE skips the membership check entirely when WARDEN_URL is unset
 *   (local dev) and proceeds to delete.
 * - GET is a read of the caller's OWN per-user state: it never consults
 *   Warden, even when WARDEN_URL is configured.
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

const WORKSPACE_ID = 'ws-edge';
const USER_ID = 'user-edge';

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
  headersMock.mockResolvedValue(new Headers({ cookie: 'session=tok-edge' }));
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

describe('Warden membership check with no cookie header', () => {
  it('PUT still checks membership, sending an empty cookie string', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    headersMock.mockResolvedValue(new Headers()); // no cookie header at all

    const res = await PUT(
      makeRequest('PUT', { layout_tree: { type: 'single' } }),
      routeParams(),
    );

    expect(res.status).toBe(204);
    expect(mockStore.set).toHaveBeenCalledTimes(1);
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toBe('http://warden:8000/api/v1/token/sessions');
    expect(init.headers.cookie).toBe('');
  });
});

describe('DELETE membership edge cases', () => {
  it('fails closed (403) and does not delete when the Warden call throws', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    (global.fetch as jest.Mock).mockRejectedValue(new Error('conn refused'));

    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(403);
    await expect(res.json()).resolves.toEqual({
      error: 'Not a member of this workspace',
    });
    expect(mockStore.delete).not.toHaveBeenCalled();
  });

  it('skips the Warden check and deletes when WARDEN_URL is unset', async () => {
    const res = await DELETE(makeRequest('DELETE'), routeParams());

    expect(res.status).toBe(204);
    expect(global.fetch).not.toHaveBeenCalled();
    expect(mockStore.delete).toHaveBeenCalledWith(
      `layout:${WORKSPACE_ID}:${USER_ID}`,
    );
  });
});

describe('GET never consults Warden', () => {
  it('reads state without a membership check even when WARDEN_URL is set', async () => {
    process.env.WARDEN_URL = 'http://warden:8000';
    // ValkeySecondaryStorage.get() returns the parsed object, not a string.
    const layout = { layout_tree: { type: 'single' }, annotations: [], preset_name: null };
    mockStore.get.mockResolvedValue(layout);

    const res = await GET(makeRequest('GET'), routeParams());

    expect(res.status).toBe(200);
    await expect(res.json()).resolves.toEqual(layout);
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
