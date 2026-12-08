/**
 * Contract of app/api/auth/oauth-start/route.ts (GET):
 *
 * proxy.ts redirects unauthenticated `/` here so the root returns a 302 to the
 * IdP instead of a public 200 (DAST unauthenticated-endpoint remediation).
 *
 * - Resolves the first available provider (getAvailableProviders) and initiates
 *   the OAuth flow server-side via Better-Auth's `signInSocial` — for BOTH
 *   native providers (Cognito) and generic OIDC ones (Keycloak) — then 302s to
 *   the returned authorize URL, forwarding the Set-Cookie (PKCE/state) headers
 *   Better-Auth issued so the callback can validate them.
 * - Returns 503 (never a redirect to `/`) when no provider is configured, so a
 *   misconfigured stack cannot loop proxy → here → proxy.
 *
 * One method covers both kinds because Better-Auth 1.7 removed the genericOAuth
 * plugin's own `/sign-in/oauth2` endpoint; the plugin now concatenates its
 * providers into the core `socialProviders` list instead.
 *
 * This file previously mocked a `signInWithOAuth2` method and asserted the route
 * called it. That kept passing after the library removed the method — the mock
 * supplied what the real package no longer had — and the UI 500d on every login
 * with `api.signInWithOAuth2 is not a function`. A hand-rolled double of a
 * third-party API cannot tell you the API still exists, so the guard that
 * actually catches this class of break is the integration test in
 * `components/security/test_auth_perimeter.py`, which drives the real route.
 */

jest.mock('@/lib/auth/providers', () => ({
  ...jest.requireActual('@/lib/auth/providers'),
  getAvailableProviders: jest.fn(),
}));

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { signInSocial: jest.fn() } },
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
const primitives = require('next/dist/compiled/@edge-runtime/primitives');
(global as any).Request = (global as any).Request ?? primitives.Request;
(global as any).Response = (global as any).Response ?? primitives.Response;
(global as any).Headers = (global as any).Headers ?? primitives.Headers;

const { GET } = require('@/app/api/auth/oauth-start/route');
const { getAvailableProviders } = require('@/lib/auth/providers');
const { auth } = require('@/lib/auth/better-auth-server');

const mockGetAvailableProviders = getAvailableProviders as jest.Mock;

describe('GET /api/auth/oauth-start', () => {
  afterEach(() => {
    jest.clearAllMocks();
  });

  it('302s to the IdP for a native provider, forwarding PKCE/state cookies', async () => {
    mockGetAvailableProviders.mockReturnValue(['cognito']);
    const idpUrl =
      'https://fangorn-integ-auth.auth.us-east-1.amazoncognito.com/oauth2/authorize?client_id=x&state=y';
    const beResponse = new Response(
      JSON.stringify({ url: idpUrl, redirect: true }),
      { headers: { 'content-type': 'application/json' } },
    );
    beResponse.headers.append(
      'set-cookie',
      'better-auth.state=abc; Path=/; HttpOnly',
    );
    (auth.api.signInSocial as jest.Mock).mockResolvedValue(beResponse);

    const res = await GET(
      new Request('https://app.example.com/api/auth/oauth-start'),
    );

    expect(auth.api.signInSocial).toHaveBeenCalledWith(
      expect.objectContaining({
        body: { provider: 'cognito' },
        asResponse: true,
      }),
    );
    expect(res.status).toBe(302);
    expect(res.headers.get('location')).toBe(idpUrl);
    expect(res.headers.getSetCookie()).toContain(
      'better-auth.state=abc; Path=/; HttpOnly',
    );
  });

  it('503s (no redirect to /) when no provider is configured', async () => {
    mockGetAvailableProviders.mockReturnValue([]);

    const res = await GET(
      new Request('https://app.example.com/api/auth/oauth-start'),
    );

    expect(res.status).toBe(503);
    expect(res.headers.get('location')).toBeNull();
  });

  it('302s to the IdP for a generic-OIDC provider via signInSocial too', async () => {
    mockGetAvailableProviders.mockReturnValue(['keycloak']);
    const idpUrl =
      'http://localhost:8080/realms/fangorn/protocol/openid-connect/auth?client_id=fangorn-ui&state=xyz';
    const beResponse = new Response(
      JSON.stringify({ url: idpUrl, redirect: true }),
      { headers: { 'content-type': 'application/json' } },
    );
    beResponse.headers.append(
      'set-cookie',
      'better-auth.pkce_code_verifier=def; Path=/; HttpOnly',
    );
    (auth.api.signInSocial as jest.Mock).mockResolvedValue(beResponse);

    const res = await GET(
      new Request('https://app.example.com/api/auth/oauth-start'),
    );

    expect(auth.api.signInSocial).toHaveBeenCalledWith(
      expect.objectContaining({
        body: { provider: 'keycloak' },
        asResponse: true,
      }),
    );
    expect(res.status).toBe(302);
    expect(res.headers.get('location')).toBe(idpUrl);
    expect(res.headers.getSetCookie()).toContain(
      'better-auth.pkce_code_verifier=def; Path=/; HttpOnly',
    );
  });

  it('503s when Better-Auth returns a non-redirect response', async () => {
    mockGetAvailableProviders.mockReturnValue(['cognito']);
    // Better-Auth returns without redirect=true or url — e.g. an error response
    const beResponse = new Response(
      JSON.stringify({ redirect: false }),
      { headers: { 'content-type': 'application/json' } },
    );
    (auth.api.signInSocial as jest.Mock).mockResolvedValue(beResponse);

    const res = await GET(
      new Request('https://app.example.com/api/auth/oauth-start'),
    );

    expect(res.status).toBe(503);
    expect(res.headers.get('location')).toBeNull();
    const body = await res.json();
    expect(body.error).toBe('Failed to initiate authentication');
  });
});
