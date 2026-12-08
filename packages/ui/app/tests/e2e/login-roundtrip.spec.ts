import { test, expect } from '@playwright/test';
import { resolveIdp, idpProfile, emptyStorageState } from './_env';
import { loginViaKeycloakForm, startOauth } from './_login';

/**
 * Browser login round-trip — the auth-mechanism coverage that used to live
 * (broken) in auth.setup.ts. Setup now always seeds; this spec is what
 * actually exercises the interactive OAuth flow, in every environment:
 *
 * - Keycloak (local): full round-trip — sign-in initiation, login form,
 *   callback, authenticated session.
 * - Cognito (review/integ): redirect-boundary assertion — the sign-in
 *   endpoint hands off to the hosted UI on amazoncognito.com. No native
 *   Cognito users exist (test clients are client_credentials-only), so the
 *   form cannot be driven; the depth is parameterized, never skipped.
 */

test.describe('Auth flow — IdP round-trip', () => {
  test.use({ storageState: emptyStorageState });

  test('OAuth flow reaches the IdP and completes login where automatable', async ({
    page,
    request,
  }) => {
    const idp = await resolveIdp(request);

    if (idp === 'keycloak') {
      await loginViaKeycloakForm(page);
    } else {
      const profile = idpProfile(idp);
      const authUrl = await startOauth(page, idp);
      expect(
        authUrl,
        'Cognito sign-in must hand off to the hosted UI',
      ).toMatch(profile.idpUrlRe);
      // Follow the handoff: the browser must land on the IdP, not bounce
      // back into the app or error out.
      await page.goto(authUrl);
      await page.waitForURL((url) => profile.idpUrlRe.test(url.href), {
        timeout: 30000,
      });
    }
  });
});
