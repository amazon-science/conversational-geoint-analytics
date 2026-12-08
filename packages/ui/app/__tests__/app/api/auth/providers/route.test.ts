/**
 * Contract of app/api/auth/providers/route.ts (GET):
 *
 * - Calls getAvailableProviders() (server-side env detection) and maps each
 *   returned provider id through the AUTH_PROVIDERS registry to a ProviderInfo:
 *   { id, name, displayName, type, available: true }.
 * - Response body: { providers, hasProviders, defaultProvider, debug }
 *   - hasProviders is true iff at least one provider is available.
 *   - defaultProvider is the FIRST available provider id, or null when none.
 * - debug info is included ONLY when NODE_ENV === 'development':
 *   - allProviders: every registry key
 *   - availableProviders: the available ids
 *   - environmentVariables: NODE_ENV plus provider env vars, where secret /
 *     client-id vars are reported as booleans (existence only, never values)
 *     and non-sensitive vars (e.g. NEXT_PUBLIC_KEYCLOAK_URL) as raw values.
 *   In any other NODE_ENV, debug is an empty object.
 * - On any thrown error, responds 500 with
 *   { error, providers: [], hasProviders: false, defaultProvider: null }.
 * - Exports dynamic = 'force-dynamic' so the route is never statically cached.
 *
 * Only getAvailableProviders is mocked (it is environment-detection at the
 * lib boundary); AUTH_PROVIDERS is the real registry so mapping is tested
 * against real provider metadata.
 */

jest.mock('@/lib/auth/providers', () => ({
  ...jest.requireActual('@/lib/auth/providers'),
  getAvailableProviders: jest.fn(),
}));

// jsdom lacks the WHATWG fetch primitives NextResponse relies on; polyfill
// them from Next's bundled edge-runtime BEFORE loading the route module.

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
if (typeof (global as any).structuredClone !== 'function') {
  const v8 = require('node:v8');
  (global as any).structuredClone = (value: unknown) =>
    v8.deserialize(v8.serialize(value));
}
const primitives = require('next/dist/compiled/@edge-runtime/primitives');
(global as any).Request = (global as any).Request ?? primitives.Request;
(global as any).Response = (global as any).Response ?? primitives.Response;
(global as any).Headers = (global as any).Headers ?? primitives.Headers;

const { GET, dynamic } = require('@/app/api/auth/providers/route');
const { getAvailableProviders, AUTH_PROVIDERS } = require('@/lib/auth/providers');


const mockGetAvailableProviders = getAvailableProviders as jest.Mock;

describe('GET /api/auth/providers', () => {
  const originalNodeEnv = process.env.NODE_ENV;

  const setNodeEnv = (value: string) => {
    Object.defineProperty(process.env, 'NODE_ENV', {
      value,
      configurable: true,
      writable: true,
    });
  };

  afterEach(() => {
    setNodeEnv(originalNodeEnv as string);
    jest.restoreAllMocks();
    mockGetAvailableProviders.mockReset();
  });

  it('exports force-dynamic so the route is never statically cached', () => {
    expect(dynamic).toBe('force-dynamic');
  });

  it('maps available provider ids to ProviderInfo using the real registry', async () => {
    mockGetAvailableProviders.mockReturnValue(['keycloak', 'cognito']);

    const response = await GET();
    const body = await response.json();

    expect(response.status).toBe(200);
    expect(body.providers).toEqual([
      {
        id: 'keycloak',
        name: 'keycloak',
        displayName: 'Keycloak',
        type: 'oidc',
        available: true,
      },
      {
        id: 'cognito',
        name: 'cognito',
        displayName: 'Amazon Cognito',
        type: 'native',
        available: true,
      },
    ]);
    expect(body.hasProviders).toBe(true);
    expect(body.defaultProvider).toBe('keycloak');
  });

  it('uses the first available provider as defaultProvider', async () => {
    mockGetAvailableProviders.mockReturnValue(['microsoft', 'keycloak']);

    const body = await (await GET()).json();

    expect(body.defaultProvider).toBe('microsoft');
    expect(body.providers.map((p: { id: string }) => p.id)).toEqual([
      'microsoft',
      'keycloak',
    ]);
    expect(body.providers[0]).toMatchObject({
      displayName: 'Microsoft',
      type: 'native',
      available: true,
    });
  });

  it('returns empty providers, hasProviders=false and null default when none are available', async () => {
    mockGetAvailableProviders.mockReturnValue([]);

    const response = await GET();
    const body = await response.json();

    expect(response.status).toBe(200);
    expect(body.providers).toEqual([]);
    expect(body.hasProviders).toBe(false);
    expect(body.defaultProvider).toBeNull();
  });

  it('omits debug info outside development', async () => {
    setNodeEnv('production');
    mockGetAvailableProviders.mockReturnValue(['cognito']);

    const body = await (await GET()).json();

    expect(body.debug).toEqual({});
  });

  it('includes debug info in development with secret existence only, never values', async () => {
    setNodeEnv('development');
    process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID = 'fangorn-ui';
    process.env.KEYCLOAK_CLIENT_SECRET = 'super-secret-value';
    process.env.NEXT_PUBLIC_KEYCLOAK_URL = 'http://localhost:8080';
    delete process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID;
    delete process.env.COGNITO_CLIENT_SECRET;
    mockGetAvailableProviders.mockReturnValue(['keycloak']);

    try {
      const body = await (await GET()).json();

      expect(body.debug.allProviders).toEqual(Object.keys(AUTH_PROVIDERS));
      expect(body.debug.allProviders).toEqual(
        expect.arrayContaining(['keycloak', 'cognito', 'microsoft']),
      );
      expect(body.debug.availableProviders).toEqual(['keycloak']);

      const envInfo = body.debug.environmentVariables;
      expect(envInfo.NODE_ENV).toBe('development');
      // Sensitive vars reported as existence booleans only
      expect(envInfo.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID).toBe(true);
      expect(envInfo.KEYCLOAK_CLIENT_SECRET).toBe(true);
      expect(envInfo.NEXT_PUBLIC_COGNITO_CLIENT_ID).toBe(false);
      expect(envInfo.COGNITO_CLIENT_SECRET).toBe(false);
      // The secret's actual value must never appear anywhere in the payload
      expect(JSON.stringify(body)).not.toContain('super-secret-value');
      // Non-sensitive vars are passed through as raw values
      expect(envInfo.NEXT_PUBLIC_KEYCLOAK_URL).toBe('http://localhost:8080');
    } finally {
      delete process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID;
      delete process.env.KEYCLOAK_CLIENT_SECRET;
      delete process.env.NEXT_PUBLIC_KEYCLOAK_URL;
    }
  });

  it('responds 500 with an empty provider payload when provider detection throws', async () => {
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mockGetAvailableProviders.mockImplementation(() => {
      throw new Error('env exploded');
    });

    const response = await GET();
    const body = await response.json();

    expect(response.status).toBe(500);
    expect(body).toEqual({
      error: 'Failed to get authentication providers',
      providers: [],
      hasProviders: false,
      defaultProvider: null,
    });
    expect(consoleError).toHaveBeenCalled();
  });
});
