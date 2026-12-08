import { test, expect } from '@playwright/test';
import { resolveIdp, idpProfile } from './_env';

/**
 * Smoke tests — verify UI auth infrastructure works end-to-end.
 * These catch regressions like the Better Auth DB schema issue
 * (relation "account" does not exist) before deeper tests run.
 *
 * One suite, every environment: assertions parameterize on the IdP resolved
 * from GET /api/auth/providers (local k3s → keycloak, review/integ → cognito).
 */

test.describe('Auth smoke', () => {
  test('sign-in endpoint responds and hands off to the IdP', async ({
    request,
  }) => {
    const profile = idpProfile(await resolveIdp(request));
    const response = await request.post(profile.signInPath, {
      data: profile.signInBody,
    });
    expect(response.status()).not.toBe(500);
    if (response.ok()) {
      const data = await response.json().catch(() => null);
      expect(data?.url ?? '').toMatch(profile.idpUrlRe);
    }
  });

  test('get-session returns no active session without cookie', async ({ request }) => {
    const response = await request.get('/api/auth/get-session');
    const status = response.status();
    if (status === 200) {
      const body = await response.json();
      expect(body === null || !body?.session).toBe(true);
    } else {
      expect([401, 403]).toContain(status);
    }
  });

  test('OAuth callback hits database without schema errors', async ({ request }) => {
    // Invalid callback should fail with a provider error (invalid code/state),
    // NOT a database error. "relation does not exist" = schema is broken.
    const profile = idpProfile(await resolveIdp(request));
    const response = await request.get(profile.callbackProbe, {
      maxRedirects: 0,
    });
    const status = response.status();
    const body = await response.text().catch(() => '');

    if (status === 500) {
      expect(body).not.toContain('relation');
      expect(body).not.toContain('does not exist');
    }
    expect(status).not.toBe(500);
  });

  test('unauthenticated page load redirects to auth', async ({
    browser,
    request,
  }) => {
    const profile = idpProfile(await resolveIdp(request));
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto('/');

    // Unauthenticated `/` redirects server-side (proxy → oauth-start → IdP); the
    // chain passes through /api/auth before landing on the provider.
    await page.waitForURL(
      (url) =>
        profile.idpUrlRe.test(url.href) ||
        url.href.includes('/api/auth') ||
        url.href.includes('/sign-in'),
      { timeout: 30000 },
    );

    const url = page.url();
    const redirectedToAuth =
      profile.idpUrlRe.test(url) ||
      url.includes('/api/auth') ||
      url.includes('/sign-in');
    expect(redirectedToAuth).toBe(true);
    await context.close();
  });
});
