import { test as setup } from '@playwright/test';
import { baseUrl } from './_env';
import { loginViaKeycloakForm } from './_login';
import { injectSession, seedSession } from './_seed';

/**
 * Authentication setup — obtains a valid Better Auth session for downstream
 * tests and writes it to the project's `metadata.storageState`
 * (playwright/.auth/user.json for `setup`, fuzz.json for `fuzz-setup`).
 *
 * The test-seed endpoint is the ONLY session-acquisition strategy, in every
 * environment. It mints a real HMAC-signed session registered with Warden —
 * the same session/token chain a browser login produces — bypassing only the
 * OAuth redirect. The browser login round-trip is covered as a real test in
 * login-roundtrip.spec.ts, not here.
 *
 * Environment variables:
 *   PLAYWRIGHT_BASE_URL    — Base URL of the app under test
 *   E2E_TEST_ROLE          — Seeded role (default: admin)
 *   TEST_SEED_SECRET       — Shared secret the UI's test-seed endpoint
 *                            requires (x-test-seed-secret header). Must match
 *                            the target UI's value (review/integ: the
 *                            fangorn-test-seed-secret Secret); defaults to
 *                            the local cluster's committed value.
 *   COGNITO_TEST_CLIENTS   — JSON with test client credentials (from CI)
 *   COGNITO_DOMAIN         — Cognito domain for token endpoint (from CI)
 *   E2E_SESSION_STRATEGY   — "browser-login" routes setup through the
 *                            Keycloak form driver instead of seeding.
 *                            Debug-only; never set in CI.
 */

setup('authenticate', async ({ page }, testInfo) => {
  if (process.env.E2E_SESSION_STRATEGY === 'browser-login') {
    await loginViaKeycloakForm(page);
    await page.goto('/');
  } else {
    await authenticateViaTestSeed(page);
  }

  // Verify app loaded — not stuck on an error page
  const errorOnPage = await page
    .locator('text=Something went wrong')
    .isVisible({ timeout: 3000 })
    .catch(() => false);
  if (errorOnPage) {
    const body = await page.content();
    throw new Error(
      `Auth callback failed. Page contains error. Body snippet: ${body.slice(0, 500)}`,
    );
  }

  await page.context().storageState({
    path: testInfo.project.metadata.storageState,
  });
});

// ---------------------------------------------------------------------------
// Test-seed endpoint — the single session strategy
// ---------------------------------------------------------------------------

async function authenticateViaTestSeed(page: import('@playwright/test').Page) {
  const role = process.env.E2E_TEST_ROLE || 'admin';

  // Optionally fetch a Cognito access token for the exchange-token endpoint
  let accessToken: string | null = null;
  if (process.env.COGNITO_TEST_CLIENTS && process.env.COGNITO_DOMAIN) {
    accessToken = await getCognitoToken(role);
  }

  // Create a properly signed session and inject its cookie.
  const data = await seedSession(role, accessToken);
  await injectSession(page.context(), data);

  // Validate the session works (retry once on 500 — pool may need warmup)
  let sessionData = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    if (attempt > 0) await new Promise((r) => setTimeout(r, 2000));
    const sessionResp = await page.request.get(
      `${baseUrl}/api/auth/get-session`,
      { headers: { Cookie: `${data.cookieName}=${data.sessionToken}` } },
    );
    sessionData = await sessionResp.json().catch(() => null);
    if (sessionData?.user) break;
    if (attempt === 1) {
      throw new Error(
        `Session validation failed after test-seed. ` +
        `Status: ${sessionResp.status()}, Response: ${JSON.stringify(sessionData)}. ` +
        `Seed response was: userId=${data.userId}, role=${data.role}`,
      );
    }
  }

  await page.goto('/');
  await page.waitForLoadState('domcontentloaded', { timeout: 15000 });
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Get a Cognito access token via client_credentials grant.
 * Uses the test client credentials from CI environment.
 */
async function getCognitoToken(username: string): Promise<string> {
  const clients = JSON.parse(process.env.COGNITO_TEST_CLIENTS!);
  let domain = process.env.COGNITO_DOMAIN!.replace(/\/$/, '');
  if (!domain.startsWith('https://')) {
    domain = `https://${domain}`;
  }

  const clientId = clients[`${username}_client_id`];
  const clientSecret = clients[`${username}_client_secret`];

  if (!clientId || !clientSecret) {
    throw new Error(
      `No Cognito test client for '${username}'. Available: ${Object.keys(clients).filter((k) => k.endsWith('_client_id')).join(', ')}`,
    );
  }

  const credentials = Buffer.from(`${clientId}:${clientSecret}`).toString(
    'base64',
  );

  const response = await fetch(`${domain}/oauth2/token`, {
    method: 'POST',
    headers: {
      Authorization: `Basic ${credentials}`,
      'Content-Type': 'application/x-www-form-urlencoded',
    },
    body: 'grant_type=client_credentials&scope=fangorn-api/admin+fangorn-api/read+fangorn-api/write',
  });

  if (!response.ok) {
    const text = await response.text();
    throw new Error(
      `Cognito token request failed (${response.status}): ${text}`,
    );
  }

  const data = await response.json();
  return data.access_token;
}
