/**
 * Canonical cookie and route configuration — single source of truth for
 * cookie names and the public-route allowlist across proxy.ts, better-auth,
 * and tests. This file must NOT import Next.js server types (it's imported
 * by unit tests that don't have the Node.js server runtime).
 */

import { env } from '@/lib/env';

export const COOKIE_PREFIX = 'fangorn';
export const SESSION_COOKIE_NAME = 'fangorn_session_token';
export const SESSION_DATA_COOKIE_NAME = 'fangorn_session_data';
export const SECURE_SESSION_COOKIE_NAME = `__Secure-${SESSION_COOKIE_NAME}`;
export const SECURE_SESSION_DATA_COOKIE_NAME = `__Secure-${SESSION_DATA_COOKIE_NAME}`;

/**
 * Attributes of every session cookie, shared by whatever issues, seeds or
 * expires one. A browser overwrites an existing cookie only when the name,
 * domain and path match (and a `__Secure-` name also needs Secure), so a
 * second copy of these values that drifts leaves stale cookies in place.
 */
export function sessionCookieAttributes() {
  return {
    path: '/',
    domain: process.env.COOKIE_DOMAIN || undefined,
    secure: env.requireSecureTransport,
    httpOnly: true,
    sameSite: 'lax',
  } as const;
}

/**
 * Routes that do NOT require authentication. All other routes redirect to /
 * when no session cookie is present. This is the security perimeter for
 * publicly-reachable endpoints (DyePack CWE-287 remediation).
 */
export const PUBLIC_PATHS: readonly string[] = [
  '/',
  '/api/auth',
  '/auth',
  '/vendor',
];

export function isPublicRoute(pathname: string): boolean {
  return PUBLIC_PATHS.some(
    (p) => pathname === p || pathname.startsWith(p + '/'),
  );
}
