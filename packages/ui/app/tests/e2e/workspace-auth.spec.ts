import { test, expect, type Page } from '@playwright/test';
import { resolveIdp, idpProfile, emptyStorageState } from './_env';
import {
  cleanupWorkspace,
  enterWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Workspace auth guard E2E tests.
 *
 * Verifies the AuthGuard on /workspace/{id} routes:
 * 1. Unauthenticated users get redirected to login (no API calls leak)
 * 2. Authenticated users can navigate into a workspace successfully
 *
 * Regression target: workspace layout firing API calls (token exchange,
 * workspace fetch) before authentication resolves, causing 401 cascades.
 */

test.describe('Workspace auth guard — unauthenticated', () => {
  test.use({ storageState: emptyStorageState });

  test('redirects to login when accessing workspace without session', async ({
    browser,
    request,
  }) => {
    const profile = idpProfile(await resolveIdp(request));
    const context = await browser.newContext();
    const page = await context.newPage();

    await page.goto('/workspace/nonexistent-id');

    // AuthGuard should redirect to '/' which then redirects to the IdP
    await page.waitForURL(
      (url) =>
        url.pathname === '/' ||
        profile.idpUrlRe.test(url.href) ||
        url.href.includes('/sign-in'),
      { timeout: 15000 },
    );

    const url = page.url();
    const redirectedAway = !url.includes('/workspace/');
    expect(redirectedAway).toBe(true);
    await context.close();
  });

  test('no token exchange requests fire for unauthenticated workspace visit', async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const page = await context.newPage();

    const tokenExchangeCalls: string[] = [];
    page.on('request', (req) => {
      if (req.url().includes('/api/auth/exchange-token')) {
        tokenExchangeCalls.push(req.url());
      }
    });

    await page.goto('/workspace/test-workspace-id');
    // Give time for any errant API calls to fire
    await page.waitForTimeout(3000);

    expect(tokenExchangeCalls).toHaveLength(0);
    await context.close();
  });
});

test.describe('Workspace auth guard — authenticated', () => {
  // Uses stored auth state from auth.setup.ts (depends on 'setup' project)
  test.use({ storageState: 'playwright/.auth/user.json' });
  // Each test mints the workspace it navigates into (enterWorkspace).
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS + 30000 });

  let mintedId: string | null = null;

  /**
   * Mint a workspace and return the /home card that opens it.
   *
   * Never "the first card": /home lists workspaces most recently accessed
   * first, so on a 4-worker run the first card is usually the one another
   * worker just used and is archiving in its afterEach. Opening an archived
   * workspace gets a 403 token exchange, the next request goes out with no
   * token and 401s, and the app's session-expired flow signs out. That
   * deletes the seeded session every worker shares, so every later test
   * lands on the IdP.
   */
  async function ownWorkspaceCard(page: Page) {
    try {
      mintedId = await enterWorkspace(page, 'E2E Auth Guard');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) mintedId = e.workspaceId;
      throw e;
    }
    expect(mintedId, 'minted workspace id parsed from the URL').toBeTruthy();
    await page.goto('/home');
    await page.waitForLoadState('networkidle', { timeout: 15000 });
    const card = page.locator(`a[href*="/workspace/${mintedId}"]`).first();
    await expect(
      card,
      'the workspace this test just created must be listed on /home',
    ).toBeVisible({ timeout: 10000 });
    return card;
  }

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, mintedId);
    mintedId = null;
  });

  test('workspace page loads after authentication', async ({ page }) => {
    const workspaceLink = await ownWorkspaceCard(page);

    await workspaceLink.click();
    await page.waitForURL(new RegExp(`/workspace/${mintedId}`), { timeout: 15000 });

    // Workspace shell should render (AppHeader + workspace content)
    await expect(
      page.locator('[data-testid="app-header"], header').first(),
    ).toBeVisible({ timeout: 10000 });

    // Should NOT show the "Verifying authentication..." loading state
    const authLoading = page.locator('text=Verifying authentication');
    await expect(authLoading).not.toBeVisible({ timeout: 3000 });
  });

  test('workspace renders content without auth error redirects', async ({
    page,
  }) => {
    const workspaceLink = await ownWorkspaceCard(page);

    // Track if we get bounced back to auth error or root
    let redirectedToError = false;
    page.on('framenavigated', (frame) => {
      if (frame === page.mainFrame()) {
        const url = frame.url();
        if (
          url.includes('/api/auth/error') ||
          url.includes('?reauth=')
        ) {
          redirectedToError = true;
        }
      }
    });

    await workspaceLink.click();
    await page.waitForURL(new RegExp(`/workspace/${mintedId}`), { timeout: 15000 });
    // Wait to confirm we stay in workspace (no redirect loop)
    await page.waitForTimeout(3000);

    expect(redirectedToError).toBe(false);
    expect(page.url()).toContain(`/workspace/${mintedId}`);
  });
});
