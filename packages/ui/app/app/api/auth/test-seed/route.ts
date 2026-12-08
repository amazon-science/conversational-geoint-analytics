import { NextResponse } from 'next/server';
import { createHmac, timingSafeEqual } from 'crypto';
import { nanoid } from 'nanoid';
import { getServiceToken } from '@/lib/auth/service-token';
import {
  SESSION_COOKIE_NAME,
  SESSION_DATA_COOKIE_NAME,
  SECURE_SESSION_COOKIE_NAME,
  SECURE_SESSION_DATA_COOKIE_NAME,
  sessionCookieAttributes,
} from '@/lib/auth/cookie-constants';
import { env } from '@/lib/env';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

/**
 * POST /api/auth/test-seed
 *
 * Creates a properly signed Better-Auth session for E2E testing.
 * All auth data is created via Warden's CRUD APIs (no direct DB access).
 * Gated behind ENABLE_TEST_SEED=true (only set in CI/test environments) AND
 * a shared secret: callers must send TEST_SEED_SECRET in the
 * x-test-seed-secret header. The endpoint mints real ADMIN sessions, so the
 * enable flag alone is not an auth boundary — missing/mismatched secret
 * returns 401, and an enabled deployment without the secret configured fails
 * closed with 500 (misconfiguration).
 *
 * Body: { role?: 'admin' | 'analyst', accessToken?: string, providerId?: string }
 * Returns: { sessionToken, cookieName, expiresAt, userId, role }
 *          + Set-Cookie header with the signed session cookie
 */
export async function POST(req: Request) {
  if (!env.enableTestHelpers) {
    return NextResponse.json(
      { error: 'Test seed endpoint is disabled' },
      { status: 404 },
    );
  }

  // Auth gate — before any config probing or side effects.
  const seedSecret = env.testSeedSecret;
  if (!seedSecret) {
    // Enabled but ungated is exactly the vulnerability this gate closes:
    // fail closed rather than falling back to unauthenticated seeding.
    return NextResponse.json(
      { error: 'TEST_SEED_SECRET not configured' },
      { status: 500 },
    );
  }
  const providedSecret = req.headers.get('x-test-seed-secret');
  if (!providedSecret || !secretsEqual(providedSecret, seedSecret)) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  const jwtSecret = process.env.JWT_SECRET;
  if (!jwtSecret) {
    return NextResponse.json(
      { error: 'JWT_SECRET not configured' },
      { status: 500 },
    );
  }

  const wardenUrl = process.env.WARDEN_URL;
  if (!wardenUrl) {
    return NextResponse.json(
      { error: 'WARDEN_URL not configured' },
      { status: 500 },
    );
  }

  const body = await req.json().catch(() => ({}));
  const role: string = body.role || 'admin';
  const providerId: string = body.providerId || 'cognito';

  const testEmail = `e2e-${role}@fangorn.test`;
  const userId = nanoid(21);
  const sessionId = nanoid(21);
  const sessionToken = nanoid(40);
  const expiresAt = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000);

  try {
    const serviceToken = await getServiceToken();
    const headers = {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${serviceToken}`,
    };

    // Create user via Warden (upserts on email conflict). Warden never writes
    // users.role from a body, so the role is seeded separately below.
    const userResp = await fetch(`${wardenUrl}/api/v1/user`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        id: userId,
        email: testEmail,
        name: `E2E ${role} User`,
        email_verified: true,
      }),
    });
    if (!userResp.ok) {
      const text = await userResp.text().catch(() => '');
      return NextResponse.json(
        { error: `Failed to create user: ${userResp.status} ${text}` },
        { status: 500 },
      );
    }
    const userData = await userResp.json();
    const actualUserId = userData.id;

    // Seed the stored role through Warden's test-seed route (only enabled
    // where WARDEN_TEST_SEED_ENABLED is): the test clients of some providers
    // (Cognito client_credentials) carry no group claim role resolution could
    // read. Anything but admin holds no platform role.
    const roleResp = await fetch(
      `${wardenUrl}/api/v1/user/${encodeURIComponent(actualUserId)}/seeded-role`,
      {
        method: 'PUT',
        headers,
        body: JSON.stringify({ role: role === 'admin' ? 'admin' : 'user' }),
      },
    );
    if (!roleResp.ok) {
      const text = await roleResp.text().catch(() => '');
      return NextResponse.json(
        { error: `Failed to seed role: ${roleResp.status} ${text}` },
        { status: 500 },
      );
    }

    const sessionResp = await fetch(`${wardenUrl}/api/v1/sessions`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        id: sessionId,
        token: sessionToken,
        user_id: actualUserId,
        expires_at: expiresAt.toISOString(),
        ip_address: '127.0.0.1',
        user_agent: 'Playwright/E2E',
      }),
    });
    if (!sessionResp.ok) {
      const text = await sessionResp.text().catch(() => '');
      return NextResponse.json(
        { error: `Failed to create session: ${sessionResp.status} ${text}` },
        { status: 500 },
      );
    }

    // Seed account with access token for OAuth refresh flows
    let accessToken: string | null = body.accessToken || null;
    if (!accessToken) {
      accessToken = await fetchProviderToken(role);
    }

    if (accessToken) {
      // Delete old accounts
      await fetch(
        `${wardenUrl}/api/v1/account?user_id=${encodeURIComponent(actualUserId)}`,
        { method: 'DELETE', headers },
      );

      // Create account via Warden (Warden handles encryption)
      await fetch(`${wardenUrl}/api/v1/account`, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          id: nanoid(21),
          account_id: `e2e-test-${role}`,
          provider_id: providerId,
          user_id: actualUserId,
          access_token: accessToken,
          access_token_expires_at: new Date(
            Date.now() + 55 * 60 * 1000,
          ).toISOString(),
          scope: 'openid profile email',
        }),
      });
    }

    // Sign the cookie (Better-Auth format: "token.base64(hmac_sha256)")
    const signature = createHmac('sha256', jwtSecret)
      .update(sessionToken)
      .digest('base64');
    const signedToken = `${sessionToken}.${signature}`;

    const [cookieName, dataCookieName] = env.requireSecureTransport
      ? [SECURE_SESSION_COOKIE_NAME, SECURE_SESSION_DATA_COOKIE_NAME]
      : [SESSION_COOKIE_NAME, SESSION_DATA_COOKIE_NAME];

    const response = NextResponse.json({
      success: true,
      userId: actualUserId,
      role,
      sessionToken: signedToken,
      cookieName,
      expiresAt: expiresAt.toISOString(),
    });

    const attributes = sessionCookieAttributes();
    response.cookies.set(cookieName, signedToken, {
      ...attributes,
      expires: expiresAt,
    });
    // Clear stale session data JWE cache to prevent cross-test interference
    response.cookies.set(dataCookieName, '', { ...attributes, maxAge: 0 });

    return response;
  } catch (error) {
    console.error('test-seed failed:', error);
    return NextResponse.json(
      { error: error instanceof Error ? error.message : 'Unknown error' },
      { status: 500 },
    );
  }
}

/**
 * Constant-time string comparison for the seed secret.
 *
 * timingSafeEqual throws on length mismatch, so unequal lengths short-circuit
 * to false first — that leaks only the secret's length, which is the standard
 * accepted tradeoff for this pattern.
 */
function secretsEqual(a: string, b: string): boolean {
  const aBuf = Buffer.from(a);
  const bBuf = Buffer.from(b);
  return aBuf.length === bBuf.length && timingSafeEqual(aBuf, bBuf);
}

async function fetchProviderToken(role: string): Promise<string | null> {
  const keycloakUrl = process.env.KEYCLOAK_INTERNAL_URL;
  const realm = process.env.NEXT_PUBLIC_KEYCLOAK_REALM || 'fangorn';
  const clientId = process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID || 'fangorn-ui';
  const clientSecret = process.env.KEYCLOAK_CLIENT_SECRET;

  if (keycloakUrl && clientSecret) {
    const username = role === 'analyst' ? 'analyst' : 'admin';
    const password = username;
    const tokenUrl = `${keycloakUrl}/realms/${realm}/protocol/openid-connect/token`;

    const resp = await fetch(tokenUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        grant_type: 'password',
        client_id: clientId,
        client_secret: clientSecret,
        username,
        password,
        scope: 'openid',
      }),
    });

    if (resp.ok) {
      const data = await resp.json();
      return data.access_token;
    }
    console.warn(
      `test-seed: Keycloak token fetch failed (${resp.status}):`,
      await resp.text().catch(() => ''),
    );
  }

  return null;
}
