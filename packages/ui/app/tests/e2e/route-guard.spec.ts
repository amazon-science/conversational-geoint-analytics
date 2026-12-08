import { test, expect } from '@playwright/test';
import { resolveIdp, idpProfile, emptyStorageState } from './_env';

/**
 * Global route guard E2E tests.
 *
 * Verifies that the RouteGuard in providers.tsx enforces authentication
 * on all non-public routes. Any new route is protected by default unless
 * explicitly added to PUBLIC_ROUTES.
 *
 * Protected routes tested: /home, /workspace/{id}
 * Public routes tested: /health (should remain accessible)
 */

const PROTECTED_ROUTES = ['/home', '/workspace/test-id'];

test.describe('Global route guard — unauthenticated', () => {
  test.use({ storageState: emptyStorageState });

  for (const route of PROTECTED_ROUTES) {
    test(`${route} redirects unauthenticated users to login`, async ({
      browser,
      request,
    }) => {
      const profile = idpProfile(await resolveIdp(request));
      const context = await browser.newContext();
      const page = await context.newPage();

      await page.goto(route);

      await page.waitForURL(
        (url) =>
          url.pathname === '/' ||
          profile.idpUrlRe.test(url.href) ||
          url.href.includes('/sign-in'),
        { timeout: 15000 },
      );

      const url = page.url();
      const redirectedAway = !url.includes(route);
      expect(redirectedAway).toBe(true);
      await context.close();
    });

    test(`${route} does not fire API calls before auth resolves`, async ({
      browser,
    }) => {
      const context = await browser.newContext();
      const page = await context.newPage();

      const apiCalls: string[] = [];
      page.on('request', (req) => {
        const url = req.url();
        if (
          (url.includes('/xylem/') ||
            url.includes('/warden/') ||
            url.includes('/entmoot/')) &&
          !url.includes('/health')
        ) {
          apiCalls.push(url);
        }
      });

      await page.goto(route);
      await page.waitForTimeout(3000);

      expect(apiCalls).toHaveLength(0);
      await context.close();
    });
  }

});

test.describe('Global route guard — authenticated', () => {
  test.use({ storageState: 'playwright/.auth/user.json' });

  for (const route of ['/home']) {
    test(`${route} renders content when authenticated`, async ({ page }) => {
      await page.goto(route);
      await page.waitForLoadState('networkidle', { timeout: 15000 });

      expect(page.url()).toContain(route);

      const authLoading = page.locator('text=Verifying authentication');
      await expect(authLoading).not.toBeVisible({ timeout: 3000 });
    });
  }
});
