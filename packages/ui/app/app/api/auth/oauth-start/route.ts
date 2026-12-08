import { NextRequest, NextResponse } from 'next/server';
import { auth } from '@/lib/auth/better-auth-server';
import {
  getAvailableProviders,
  getProviderConfig,
} from '@/lib/auth/providers';

// Provider/env is resolved per request from the pod's env — never cache.
export const dynamic = 'force-dynamic';

// The lazy `auth` proxy is typed to the base Better-Auth instance, so declare
// the initiation method we call rather than reaching for `any`.
//
// One method covers both provider kinds. Better-Auth 1.7 removed the
// genericOAuth plugin's own `/sign-in/oauth2` endpoint — the plugin registers
// no endpoints at all now. Its `init` instead concatenates its providers into
// the core `socialProviders` list, so an OIDC provider like Keycloak *is* a
// social provider and goes through the same core path as Cognito.
type OAuthInitApi = {
  signInSocial: (opts: {
    body: { provider: string };
    headers: Headers;
    asResponse: true;
  }) => Promise<Response>;
};

/**
 * Server-side OAuth initiation.
 *
 * `proxy.ts` redirects unauthenticated requests for `/` here so the root
 * returns a 302 to the identity provider — a scanner-visible auth challenge —
 * instead of a public 200 whose redirect only happens in client JS (the shape
 * DAST flags as an unauthenticated endpoint). The hand-off still runs through
 * Better-Auth, so the PKCE/state cookies are set before we redirect and the
 * callback validates them exactly as the client-initiated flow did.
 */
export async function GET(request: NextRequest): Promise<Response> {
  const provider = getAvailableProviders()[0];
  const config = provider ? getProviderConfig(provider) : null;

  // Misconfigured environment with no provider wired. Fail loud rather than
  // bounce back to `/`, which proxy would send straight back here — a loop.
  if (!provider || !config) {
    console.error(
      '[AUTH] oauth-start: no authentication provider configured — returning 503',
    );
    return NextResponse.json(
      { error: 'No authentication provider configured' },
      { status: 503 },
    );
  }

  const api = auth.api as unknown as OAuthInitApi;
  const initiation = await api.signInSocial({
    body: { provider },
    headers: request.headers,
    asResponse: true,
  });

  const { url, redirect } = (await initiation.json()) as {
    url?: string;
    redirect?: boolean;
  };

  // Better-Auth returns the authorize URL only on the redirect branch. Anything
  // else means we cannot hand off — surface it instead of serving a dead 200.
  if (!redirect || !url) {
    console.error(
      '[AUTH] oauth-start: provider=%s returned non-redirect response (redirect=%s, url=%s) — returning 503',
      provider,
      redirect,
      url ? '[redacted]' : 'undefined',
    );
    return NextResponse.json(
      { error: 'Failed to initiate authentication' },
      { status: 503 },
    );
  }

  console.log('[AUTH] oauth-start: redirecting to IdP for provider=%s', provider);

  // 302 to the IdP, carrying the PKCE/state cookies Better-Auth just issued —
  // without them the callback would reject the code exchange.
  const response = NextResponse.redirect(url, 302);
  for (const cookie of initiation.headers.getSetCookie()) {
    response.headers.append('set-cookie', cookie);
  }
  return response;
}
