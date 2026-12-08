import { test, expect } from '@playwright/test';
import {
  resolveIdp,
  idpProfile,
  wrongIdpUrlRe,
  emptyStorageState,
} from './_env';

/**
 * Runtime public-config E2E tests (issue #514).
 *
 * These verify that environment-varying PUBLIC config is resolved at RUNTIME
 * (read server-side from the container's env and threaded to the browser via
 * the RuntimeConfigProvider context) rather than frozen into the client bundle
 * at build time. A single image must honor the deployment's env.
 *
 * The observable signal is the default auth provider: an unauthenticated
 * visit to `/` (landing page disabled) must initiate the OAuth flow of the
 * RUNTIME-detected provider — never the other one. The same assertion runs in
 * every environment, parameterized on the IdP resolved from
 * GET /api/auth/providers (a server-side, request-time env read). If the
 * runtime-config wiring regressed (wrong default, or context not populated),
 * login would route to the wrong IdP or fail outright.
 */

test.describe('Runtime config — default auth provider', () => {
  test.use({ storageState: emptyStorageState });

  test('unauthenticated `/` initiates the OAuth flow of the runtime-detected provider', async ({
    page,
    request,
  }) => {
    const idp = await resolveIdp(request);
    const profile = idpProfile(idp);

    // Unauthenticated `/` is redirected server-side (proxy → oauth-start), which
    // initiates the OAuth flow through Better-Auth and 302s to the IdP, so the
    // root never serves a public 200 (DAST unauthenticated-endpoint
    // remediation). We assert two things from a SINGLE visit:
    //   1. the hand-off goes through the server-side initiation route
    //      (/api/auth/oauth-start), and
    //   2. the browser lands on the RUNTIME-detected provider's IdP, never the
    //      other one — a build-time default leaking would route to the wrong
    //      IdP.
    //
    // Register the request listener BEFORE goto so a fast redirect can't race us
    // past the OAuth initiation.
    const startHandoff = page
      .waitForRequest((req) => req.url().includes('/api/auth/oauth-start'), {
        timeout: 30000,
      })
      .catch(() => null);

    await page.goto('/', { waitUntil: 'domcontentloaded' });

    expect(
      await startHandoff,
      'expected `/` to hand off to server-side OAuth initiation',
    ).toBeTruthy();

    await page.waitForURL(
      (url) => profile.idpUrlRe.test(url.href) || /\/sign-in/.test(url.href),
      { timeout: 30000 },
    );
    // Landing on the OTHER provider's IdP means the build-time default leaked
    // through instead of the runtime value.
    expect(page.url()).not.toMatch(wrongIdpUrlRe(idp));
  });
});

test.describe('Runtime config — seeded session lands authenticated', () => {
  // Unlike the permutation above, this does NOT clear storageState: it runs
  // with the seeded session the chromium project injects, so it verifies the
  // AUTHENTICATED path — `/` must render the app in-place and NOT bounce to an
  // external IdP, proving the runtime-config wiring doesn't force a redirect
  // for an authenticated visit.
  test('authenticated `/` renders the app without an IdP redirect', async ({
    page,
  }) => {
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await page.waitForLoadState('networkidle');

    const landedOn = page.url();
    // Stayed in the app rather than redirecting to Cognito or a Keycloak realm.
    expect(landedOn).not.toContain('amazoncognito.com');
    expect(landedOn).not.toMatch(/\/realms\//);
    expect(landedOn).not.toContain('/sign-in');
  });
});

test.describe('Runtime config — providers API reflects container env', () => {
  test('GET /api/auth/providers reports the runtime-detected provider', async ({
    request,
  }) => {
    // This route runs server-side and reads process.env at request time — the
    // authoritative runtime source the UI falls back to. It must report the
    // provider configured on the running pod.
    const resp = await request.get('/api/auth/providers');
    expect(resp.status()).toBe(200);

    const data = await resp.json();
    expect(data.hasProviders).toBe(true);
    expect(Array.isArray(data.providers)).toBe(true);

    const ids = data.providers.map((p: { id: string }) => p.id);
    const expectedProvider = await resolveIdp(request);
    expect(ids).toContain(expectedProvider);
  });
});
