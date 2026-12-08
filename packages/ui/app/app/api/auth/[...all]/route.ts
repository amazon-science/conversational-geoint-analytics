import { auth } from '@/lib/auth/better-auth-server';
import { toNextJsHandler } from 'better-auth/next-js';
import { getServiceToken } from '@/lib/auth/service-token';
import { escapeHtml } from '@/lib/utils/escape-html';

/**
 * Better-Auth route handler for all authentication endpoints.
 *
 * Wraps the default handlers with structured logging that surfaces
 * actionable error details — especially for OAuth token exchange failures
 * which better-auth hides behind generic error codes.
 */

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const handlers = toNextJsHandler(auth);

// Known error codes → human-readable diagnostics
const ERROR_DIAGNOSTICS: Record<string, string> = {
  oauth_code_verification_failed:
    'Token exchange failed. Common causes: (1) offline_access scope not permitted by IdP client, ' +
    '(2) PKCE verifier mismatch, (3) token endpoint unreachable from server, ' +
    '(4) client_secret mismatch, (5) redirect_uri mismatch. Check server logs for [AUTH] entries.',
  state_mismatch:
    'OAuth state cookie did not match the state parameter. The signed cookie may have been lost ' +
    '(SameSite policy, cookie domain mismatch, or secret rotation between sign-in and callback).',
  please_restart_the_process:
    'OAuth state data not found. The state cookie or verification record expired or was never created. ' +
    'This can happen if the auth instance was restarted (hot reload) between sign-in and callback.',
  invalid_request:
    'The OAuth provider rejected the request. Check client_id, redirect_uri, and scopes.',
  session_service_unavailable:
    'Your session could not be checked because the sign-in service did not respond. ' +
    'It is usually still starting up — wait a moment, then return to Fangorn to retry.',
};

// POST handler — sign-in, sign-out, etc.
export const POST = async (req: Request) => {
  const url = new URL(req.url);
  const isSignIn = url.pathname.includes('/sign-in/');

  const response = await handlers.POST(req);

  // Log sign-in initiation with the authorization URL for debugging
  if (isSignIn && response.status === 200) {
    try {
      const clone = response.clone();
      const json = await clone.json();
      if (json.url) {
        const authUrl = new URL(json.url);
        console.log('[AUTH] OAuth sign-in initiated', {
          provider: url.pathname.split('/').pop(),
          idpHost: authUrl.hostname + ':' + (authUrl.port || '443'),
          scopes: authUrl.searchParams.get('scope'),
          hasPKCE: authUrl.searchParams.has('code_challenge'),
          redirectUri: authUrl.searchParams.get('redirect_uri'),
        });
      }
    } catch {
      // Response wasn't JSON — that's fine for non-OAuth sign-in
    }
  }

  if (response.status >= 400) {
    const body = await response.clone().text();
    console.error('[AUTH] POST error', {
      path: url.pathname,
      status: response.status,
      body: body.substring(0, 300),
    });
  }

  return response;
};

// GET handler — callbacks, session, error page, id-token
export const GET = async (req: Request) => {
  const url = new URL(req.url);

  // Error page: render with diagnostics
  if (url.pathname === '/api/auth/error') {
    const errorCode = url.searchParams.get('error') || 'unknown_error';
    const errorDescription = url.searchParams.get('error_description') || '';
    // Own keys only: 'constructor' or '__proto__' must not resolve to Object internals.
    const diagnostic = Object.hasOwn(ERROR_DIAGNOSTICS, errorCode)
      ? ERROR_DIAGNOSTICS[errorCode]
      : '';

    // Always log auth errors server-side with full context
    console.error('[AUTH] OAuth error redirected to error page', {
      errorCode,
      errorDescription,
      diagnostic,
      referer: req.headers.get('referer'),
    });

    const html = `<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Authentication Error</title>
    <style>
        body { font-family: 'IBM Plex Sans', system-ui, sans-serif; background: #F8F7F6; color: #2A2927; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
        .card { background: #fff; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.08); padding: 2rem; max-width: 500px; width: 90%; }
        h1 { font-size: 1.5rem; margin: 0 0 0.75rem; }
        p { color: #6B6966; margin: 0 0 1.25rem; font-size: 0.9rem; line-height: 1.5; }
        .btn { background: #5F8A6F; color: #fff; text-decoration: none; padding: 0.6rem 1.25rem; border-radius: 4px; font-size: 0.875rem; font-weight: 500; display: inline-block; }
        .btn:hover { background: #4D7A5D; }
        .meta { font-size: 0.75rem; color: #9A9794; margin-top: 1.25rem; padding-top: 1rem; border-top: 1px solid #E5E4E2; font-family: 'IBM Plex Mono', monospace; }
        .diagnostic { background: #F3E2CB; border-left: 3px solid #D4954A; padding: 0.75rem 1rem; border-radius: 0 4px 4px 0; font-size: 0.8rem; color: #A87438; margin-bottom: 1.25rem; line-height: 1.4; }
    </style>
</head>
<body>
    <div class="card">
        <h1>Authentication Error</h1>
        <p>Something went wrong during sign-in. This is usually a configuration issue — try again or check the server logs.</p>
        ${diagnostic ? `<div class="diagnostic">${diagnostic}</div>` : ''}
        <a href="/" class="btn">Return to Fangorn</a>
        <div class="meta">
            <div>error: ${escapeHtml(errorCode)}</div>
            ${errorDescription ? `<div>description: ${escapeHtml(errorDescription)}</div>` : ''}
        </div>
    </div>
</body>
</html>`;

    return new Response(html, {
      status: 200,
      headers: { 'Content-Type': 'text/html' },
    });
  }

  // OAuth callback: log the exchange attempt and result
  if (url.pathname.includes('/oauth2/callback/') || url.pathname.includes('/callback/')) {
    const provider = url.pathname.split('/').pop();
    const state = url.searchParams.get('state');
    const code = url.searchParams.get('code');
    const iss = url.searchParams.get('iss');

    console.log('[AUTH] OAuth callback received', {
      provider,
      hasCode: !!code,
      hasState: !!state,
      issuer: iss,
    });

    let response: Response;
    try {
      response = await handlers.GET(req);
    } catch (err) {
      // better-auth throws redirect responses as exceptions
      throw err;
    }

    const location = response.headers.get('location');
    const hasSession = response.headers.get('set-cookie')?.includes('session_token');

    if (location?.includes('error=')) {
      const errorMatch = location.match(/error=([^&]+)/);
      const errorCode = errorMatch ? decodeURIComponent(errorMatch[1]) : 'unknown';
      console.error('[AUTH] OAuth callback failed', {
        provider,
        errorCode,
        diagnostic: ERROR_DIAGNOSTICS[errorCode] || 'No diagnostic available',
        issuer: iss,
        redirectLocation: location.substring(0, 200),
      });
    } else if (hasSession) {
      console.log('[AUTH] OAuth callback succeeded', {
        provider,
        sessionCreated: true,
      });
    }

    return response;
  }

  // ID token endpoint (for logout)
  if (url.pathname === '/api/auth/get-id-token') {
    return handleGetIdToken(req);
  }

  // All other routes: pass through
  return handlers.GET(req);
};

// ID token helper — used for provider logout
async function handleGetIdToken(req: Request): Promise<Response> {
  try {
    const session = await auth.api.getSession({
      headers: req.headers,
    });

    if (!session?.user?.id) {
      return Response.json({ error: 'No session found' }, { status: 401 });
    }

    const wardenUrl = process.env.WARDEN_URL!;
    const serviceToken = await getServiceToken();
    const tokenResp = await fetch(
      `${wardenUrl}/api/v1/user/${encodeURIComponent(session.user.id)}/logout`,
      {
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${serviceToken}`,
        },
      },
    );
    if (!tokenResp.ok) {
      return Response.json({ error: 'No ID token found' }, { status: 404 });
    }
    const { id_token } = await tokenResp.json();
    if (id_token) {
      return Response.json({ idToken: id_token });
    }
    return Response.json({ error: 'No ID token found' }, { status: 404 });
  } catch (error) {
    console.error('[AUTH] Error getting ID token:', error);
    return Response.json({ error: 'Failed to get ID token' }, { status: 500 });
  }
}
