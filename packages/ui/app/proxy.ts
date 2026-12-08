/**
 * Next.js 16 Proxy for authentication and security headers
 * (Replaces middleware.ts - Next.js 16 breaking change)
 *
 * - Sets Content Security Policy headers with nonces
 * - Validates the session on `/`; optimistic cookie checks for protected routes
 * - Runs on Node.js runtime (Edge runtime no longer supported for proxy)
 */

import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';
import { env } from '@/lib/env';
import { auth } from '@/lib/auth/better-auth-server';

import {
  SESSION_COOKIE_NAME,
  SESSION_DATA_COOKIE_NAME,
  SECURE_SESSION_COOKIE_NAME,
  SECURE_SESSION_DATA_COOKIE_NAME,
  isPublicRoute,
  sessionCookieAttributes,
} from '@/lib/auth/cookie-constants';

// Session cookie names (must match better-auth-server.ts advanced.cookies config)
const SESSION_COOKIE = SESSION_COOKIE_NAME;
const SECURE_SESSION_COOKIE = SECURE_SESSION_COOKIE_NAME;

// Every cookie Better-Auth issues for a session. The data cookie (cookie
// cache) may be chunked as `<name>.0`, `<name>.1`, …, so match by prefix.
const SESSION_COOKIE_FAMILY = [
  SESSION_COOKIE_NAME,
  SESSION_DATA_COOKIE_NAME,
  SECURE_SESSION_COOKIE_NAME,
  SECURE_SESSION_DATA_COOKIE_NAME,
];

const LOGIN_PATH = '/api/auth/oauth-start';
const SESSION_UNAVAILABLE_PATH =
  '/api/auth/error?error=session_service_unavailable';

// Basemap tile server origin for CSP allowlisting.
// Defaults to CARTO public tiles. Set BASEMAP_TILE_ORIGIN to an internal tile
// server for airgapped environments (e.g., "https://tiles.internal.example.com").
// Wildcard covers CDN shards: tiles-a, tiles-b, tiles-c, tiles-d
const basemapTileOrigin =
  process.env.BASEMAP_TILE_ORIGIN || 'https://*.basemaps.cartocdn.com https://basemaps.cartocdn.com';

// Iframe viewport frame-src origins. Space-separated list of origins that may
// be loaded in iframe viewports (e.g., MLFlow, Grafana). Defaults to 'self'
// only — iframes to external origins are blocked unless explicitly configured.
const iframeSrcOrigins = process.env.IFRAME_ALLOWED_ORIGINS || '';

/**
 * Generate CSP header with nonce for script security
 *
 * Commercial (CloudFront): Uses nonce-based CSP for strong XSS protection.
 * CloudFront preserves nonce consistency between header and script tags.
 *
 * Non-CloudFront (GovCloud ALB, review env NLB/Envoy): Uses 'unsafe-inline'
 * because intermediate proxies can desynchronize nonces. WAF provides
 * compensating XSS protection where available.
 *
 * Development: Permissive for hot reload and dev tools.
 */
function generateCSPHeader(nonce: string, hasCloudFront: boolean): string {
  const frameSrc = iframeSrcOrigins
    ? `frame-src 'self' blob: ${iframeSrcOrigins}`
    : "frame-src 'self' blob:";

  if (!env.isProductionBuild) {
    return [
      "default-src 'self'",
      `script-src 'self' 'unsafe-inline' 'unsafe-eval' https://unpkg.com https://cdn.plot.ly https://cdn.jsdelivr.net https://cdnjs.cloudflare.com`,
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' blob: data: https:",
      "font-src 'self'",
      "object-src 'self' blob:",
      frameSrc,
      "worker-src 'self' blob:",
      "child-src 'self' blob:",
      "connect-src 'self' http: https: ws: wss:",
    ].join('; ');
  }

  if (!hasCloudFront) {
    // Permissive CSP for non-CloudFront deployments (GovCloud ALB, review NLB/Envoy)
    // Without CloudFront, intermediate proxies can desynchronize nonces
    return [
      "default-src 'self'",
      `script-src 'self' 'unsafe-inline'`,
      "style-src 'self' 'unsafe-inline'",
      // https://*.amazonaws.com: the artifacts viewport loads PNG/JPEG documents
      // straight from a presigned S3 URL. Scoped to the same host pattern as
      // connect-src (which PDFs already use), not a blanket https:.
      `img-src 'self' blob: data: https://*.amazonaws.com ${basemapTileOrigin}`,
      `font-src 'self' ${basemapTileOrigin}`,
      "object-src 'self' blob:",
      frameSrc,
      "worker-src 'self' blob:",
      `connect-src 'self' https://*.amazonaws.com wss://*.amazonaws.com ${basemapTileOrigin}`,
      "frame-ancestors 'self'",
    ].join('; ');
  }

  // Strict nonce-based CSP — only used when CloudFront is in the request path
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'`,
    "style-src 'self' 'unsafe-inline'",
    // See the non-CloudFront branch: presigned S3 images in the document viewer.
    `img-src 'self' blob: data: https://*.amazonaws.com ${basemapTileOrigin}`,
    `font-src 'self' ${basemapTileOrigin}`,
    "object-src 'self' blob:",
    frameSrc,
    "worker-src 'self' blob:",
    `connect-src 'self' https://*.amazonaws.com wss://*.amazonaws.com ${basemapTileOrigin}`,
    "frame-ancestors 'self'",
    'upgrade-insecure-requests',
  ].join('; ');
}

/**
 * Get the correct session cookie name based on environment
 * In production, Better-Auth adds __Secure- prefix
 */
export function getSessionCookieName(): string {
  return env.requireSecureTransport ? SECURE_SESSION_COOKIE : SESSION_COOKIE;
}

function hasSessionCookie(request: NextRequest): boolean {
  return (
    request.cookies.has(SESSION_COOKIE) ||
    request.cookies.has(SECURE_SESSION_COOKIE)
  );
}

function isSessionCookie(name: string): boolean {
  return SESSION_COOKIE_FAMILY.some(
    (family) => name === family || name.startsWith(`${family}.`),
  );
}

/**
 * Better-Auth rejects a dead session with a 4xx; anything else (Warden or
 * Valkey down, a 5xx) means the session could not be checked at all.
 */
function isSessionRejection(error: unknown): boolean {
  const status = (error as { statusCode?: number } | null)?.statusCode;
  return typeof status === 'number' && status >= 400 && status < 500;
}

/**
 * Expire every session cookie the request carries. They are HttpOnly, so
 * only a server response can remove them. The expiry reuses the attributes
 * the cookies were issued with, so its name, domain and path match the
 * originals; a `__Secure-` name is always expired with Secure.
 */
function expireSessionCookies(
  request: NextRequest,
  response: NextResponse,
): NextResponse {
  const attributes = sessionCookieAttributes();
  for (const { name } of request.cookies.getAll()) {
    if (!isSessionCookie(name)) continue;
    response.cookies.set(name, '', {
      ...attributes,
      secure: attributes.secure || name.startsWith('__Secure-'),
      maxAge: 0,
    });
  }
  return response;
}

/**
 * Route `/` on whether the session is valid, not on whether a cookie exists.
 *
 * A session cookie outlives its session when the signing secret rotates or
 * the session row is gone. Sending such a request to /home strands the user:
 * the client sees no session, and the cookie that keeps sending them back is
 * HttpOnly. So a rejected session goes to sign-in with its cookies expired.
 * When the session store cannot answer, sign-in would fail the same way, so
 * the user gets the auth error page (whose link retries `/`) instead.
 *
 * Unauthenticated `/` hands off to server-side OAuth initiation so it returns
 * a 302 to the IdP (a scanner-visible auth challenge) rather than a public
 * 200 whose redirect only happens in client JS — the shape DAST flags as an
 * unauthenticated endpoint. See app/api/auth/oauth-start/route.ts.
 */
async function routeRoot(request: NextRequest): Promise<NextResponse> {
  const toLogin = () =>
    NextResponse.redirect(new URL(LOGIN_PATH, request.url));

  if (!hasSessionCookie(request)) {
    return toLogin();
  }

  let validated: { headers: Headers; response: unknown } | null;
  try {
    validated = await auth.api.getSession({
      headers: request.headers,
      returnHeaders: true,
    });
  } catch (error) {
    if (!isSessionRejection(error)) {
      console.error(
        '[AUTH] proxy: session validation failed — sign-in service unavailable',
        error,
      );
      return NextResponse.redirect(
        new URL(SESSION_UNAVAILABLE_PATH, request.url),
      );
    }
    validated = null;
  }

  if (!validated?.response) {
    return expireSessionCookies(request, toLogin());
  }

  const response = NextResponse.redirect(new URL('/home', request.url));
  for (const cookie of validated.headers.getSetCookie()) {
    response.headers.append('set-cookie', cookie);
  }
  return response;
}

/**
 * Next.js 16 proxy function for security and auth
 *
 * Responsibilities:
 * 1. Set CSP headers with nonces for XSS protection (all routes)
 * 2. Set additional security headers (all routes)
 * 3. Session validation on `/`; optimistic cookie checks for protected routes
 */
export async function proxy(request: NextRequest) {
  if (process.env.NEXT_PHASE === 'phase-production-build') {
    return NextResponse.next();
  }

  // `/` renders only for a visitor with no session cookie while the landing
  // page is enabled; everything else is routed by session validity. Read at
  // request time (not module load) so the same image honors the container's
  // env per deployment — proxy runs on the Node.js runtime. See
  // lib/runtime-config.ts.
  const showLandingPage = process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE === 'true';
  if (
    request.nextUrl.pathname === '/' &&
    (!showLandingPage || hasSessionCookie(request))
  ) {
    return routeRoot(request);
  }

  // Generate cryptographically secure nonce for CSP (128 bits / 16 bytes)
  // Uses Web Crypto API (Edge Runtime compatible)
  // See: https://cheatsheetseries.owasp.org/cheatsheets/Content_Security_Policy_Cheat_Sheet.html
  const nonceBytes = new Uint8Array(16);
  crypto.getRandomValues(nonceBytes);
  const nonce = btoa(String.fromCharCode.apply(null, Array.from(nonceBytes)));
  // CloudFront adds x-amz-cf-id to every origin request — the only reliable
  // signal that the CDN is in the path and nonce-based CSP will work.
  // Envoy/NLB/ALB do NOT inject this header.
  // CSP_NONCE_ENABLED=true allows non-CloudFront CDNs that preserve nonces
  // (Cloudflare, Akamai, etc.) to opt into strict nonce-based CSP.
  const hasCloudFront = !!request.headers.get('x-amz-cf-id') || process.env.CSP_NONCE_ENABLED === 'true';
  const forwardedProto = request.headers.get('x-forwarded-proto');
  const cspHeader = generateCSPHeader(nonce, hasCloudFront);

  // Set up request headers with nonce for server components
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set('x-nonce', nonce);

  // Handle ALB SSL termination - ensure Better-Auth sees HTTPS protocol
  // ALB terminates SSL and forwards HTTP, but sets X-Forwarded-Proto: https
  // Better-Auth needs this header to generate correct callback URLs
  if (forwardedProto === 'https' || env.isProductionBuild) {
    // In production, always trust the ALB and set HTTPS
    requestHeaders.set('x-forwarded-proto', 'https');
    // Also set x-forwarded-host to ensure correct URL construction
    const host = request.headers.get('host');
    if (host) {
      requestHeaders.set('x-forwarded-host', host);
      // Set origin header for CSRF validation if not already set
      const origin = request.headers.get('origin');
      if (!origin && host) {
        requestHeaders.set('origin', `https://${host}`);
      }
    }
  }

  // Deny-by-default: all routes require auth unless explicitly public
  if (!isPublicRoute(request.nextUrl.pathname) && !hasSessionCookie(request)) {
    return NextResponse.redirect(new URL('/', request.url));
  }

  const response = NextResponse.next({
    request: {
      headers: requestHeaders,
    },
  });

  response.headers.set('Content-Security-Policy', cspHeader);
  response.headers.set('X-Content-Type-Options', 'nosniff');
  response.headers.set('X-Frame-Options', 'SAMEORIGIN');
  response.headers.set('X-XSS-Protection', '1; mode=block');
  response.headers.set('Referrer-Policy', 'strict-origin-when-cross-origin');

  if (env.isProductionBuild) {
    response.headers.set(
      'Strict-Transport-Security',
      'max-age=31536000; includeSubDomains',
    );
  }

  return response;
}

// Run proxy on all routes for CSP, but exclude static files and prefetch requests
// See: https://nextjs.org/docs/app/guides/content-security-policy
export const config = {
  matcher: [
    {
      /*
       * Match all request paths except:
       * - _next/static (static files)
       * - _next/image (image optimization files)
       * - favicon.ico (favicon file)
       * - maplibre/ (staged worker + its ES-module import; must not get the app CSP)
       * - public folder files (images, fonts, etc.)
       */
      source:
        '/((?!_next/static|_next/image|favicon.ico|maplibre/|.*\\.(?:svg|png|jpg|jpeg|gif|webp|woff|woff2)$).*)',
      /*
       * Exclude prefetch requests - they don't need CSP headers
       * and would cause issues with nonce caching
       */
      missing: [
        { type: 'header', key: 'next-router-prefetch' },
        { type: 'header', key: 'purpose', value: 'prefetch' },
      ],
    },
  ],
};
