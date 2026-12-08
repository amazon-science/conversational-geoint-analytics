import { expect, type Page } from '@playwright/test';
import { idpProfile, type Idp } from './_env';

/**
 * Browser login drivers for the auth-flow round-trip test (and the
 * E2E_SESSION_STRATEGY=browser-login setup escape hatch).
 *
 * OAuth initiation is done deterministically via page.request against the
 * Better-Auth sign-in endpoint — not by waiting for the client-side
 * useAuthRedirect effect — so the flow is immune to hydration timing and
 * landing-page configuration, and can back off when rate-limited.
 */

/**
 * Initiate the OAuth flow and return the IdP authorization URL.
 * Retries on 429: Better-Auth rate-limits /sign-in/* per IP with the counter
 * persisted in Valkey, so back-to-back runs can arrive pre-throttled.
 */
export async function startOauth(page: Page, idp: Idp): Promise<string> {
  const profile = idpProfile(idp);
  for (let attempt = 0; ; attempt++) {
    const resp = await page.request.post(profile.signInPath, {
      data: profile.signInBody,
    });
    if (resp.status() === 429 && attempt < 3) {
      const retryAfter = Number(
        resp.headers()['x-retry-after'] ?? resp.headers()['retry-after'] ?? 15,
      );
      await new Promise((r) => setTimeout(r, (retryAfter + 1) * 1000));
      continue;
    }
    expect(
      resp.ok(),
      `sign-in initiation failed: POST ${profile.signInPath} → ${resp.status()}`,
    ).toBe(true);
    const data = await resp.json();
    expect(data.url, 'sign-in response missing the IdP URL').toBeTruthy();
    return data.url;
  }
}

/**
 * Complete a full Keycloak form login: initiate OAuth, drive the login form,
 * follow the callback, and verify an authenticated session exists.
 */
export async function loginViaKeycloakForm(
  page: Page,
  user = process.env.E2E_TEST_USER || 'admin',
  password = process.env.E2E_TEST_PASSWORD || 'admin',
) {
  const authUrl = await startOauth(page, 'keycloak');
  const idpOrigin = new URL(authUrl).origin;
  await page.goto(authUrl);

  await page.locator('#username, input[name="username"]').fill(user);
  await page.locator('#password, input[name="password"]').fill(password);
  await page
    .locator('#kc-login, input[type="submit"], button[type="submit"]')
    .click();

  // Exit condition: the browser leaves the IdP ORIGIN. Matching on path
  // fragments like '/auth/' is wrong — the app's own callback
  // (/api/auth/callback/keycloak) and error page (/auth/error)
  // contain it and would read as "still on the IdP".
  await page.waitForURL((url) => url.origin !== idpOrigin, { timeout: 30000 });
  expect(page.url()).not.toContain('/auth/error');

  const sessionResp = await page.request.get('/api/auth/get-session');
  const session = await sessionResp.json().catch(() => null);
  expect(
    session?.user,
    `expected an authenticated session after Keycloak login, got: ${JSON.stringify(session)}`,
  ).toBeTruthy();
}
