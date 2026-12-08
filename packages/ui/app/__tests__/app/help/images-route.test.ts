/**
 * Contract for app/help/images/[name]/route.ts (GET):
 *
 * proxy.ts skips `*.png` paths, so this handler is the only gate on the
 * guide's screenshots.
 *
 * - No valid session (getSession returns null or throws) → 401, no body.
 * - Valid session, name that isn't an allowed image → 404.
 * - Valid session, real screenshot → 200 image/png, private caching, nosniff.
 */

jest.mock('next/headers', () => ({
  headers: jest.fn(async () => new Headers()),
}));

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));

// jsdom lacks the WHATWG fetch primitives; polyfill them from Next's bundled
// edge-runtime BEFORE loading the module under test.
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

const { GET } = require('@/app/help/images/[name]/route');
const { auth } = require('@/lib/auth/better-auth-server');

const getSession = auth.api.getSession as unknown as jest.Mock;

function call(name: string): Promise<Response> {
  return GET(new Request(`http://localhost/help/images/${name}`), {
    params: Promise.resolve({ name }),
  });
}

describe('GET /help/images/[name]', () => {
  afterEach(() => jest.clearAllMocks());

  it('401s without a session', async () => {
    getSession.mockResolvedValue(null);
    const res = await call('01-workspaces.png');
    expect(res.status).toBe(401);
    expect(await res.text()).toBe('');
  });

  it('401s when session verification throws', async () => {
    getSession.mockRejectedValue(new Error('valkey down'));
    expect((await call('01-workspaces.png')).status).toBe(401);
  });

  it('404s a name outside the allowlist', async () => {
    getSession.mockResolvedValue({ user: { id: 'u1' } });
    expect((await call('..%2Fgetting-started.md')).status).toBe(404);
  });

  it('serves a real screenshot to a signed-in user', async () => {
    getSession.mockResolvedValue({ user: { id: 'u1' } });
    const res = await call('01-workspaces.png');
    expect(res.status).toBe(200);
    expect(res.headers.get('content-type')).toBe('image/png');
    expect(res.headers.get('cache-control')).toBe('private, max-age=3600');
    expect(res.headers.get('x-content-type-options')).toBe('nosniff');
    expect((await res.arrayBuffer()).byteLength).toBeGreaterThan(1000);
  });
});

// Module scope, so these test-local names do not collide across files.
export {};
