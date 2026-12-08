import { test, expect } from '@playwright/test';
import { emptyStorageState } from './_env';

/**
 * The in-app getting-started guide at /help.
 *
 * - Signed in: the guide renders, every screenshot loads, and the user menu
 *   links to it.
 * - Signed out: /help sends you to sign in, and the screenshots 401. The
 *   images route is the only gate on them (proxy.ts skips *.png paths).
 */

test.describe('Help page', () => {
  test('renders the guide with its screenshots', async ({ page }) => {
    await page.goto('/help');
    const guide = page.getByTestId('help-guide');
    await expect(
      guide.getByRole('heading', { name: 'Getting started with Fangorn' }),
    ).toBeVisible();

    const images = guide.locator('img');
    expect(await images.count()).toBeGreaterThan(0);
    for (const img of await images.all()) {
      await img.scrollIntoViewIfNeeded();
      await expect
        .poll(() => img.evaluate((el) => (el as HTMLImageElement).naturalWidth))
        .toBeGreaterThan(0);
    }
  });

  test('is linked from the user menu', async ({ page }) => {
    await page.goto('/home');
    await page.getByRole('heading', { name: 'Workspaces' }).waitFor();
    await page.locator('header').getByRole('button').last().click();
    await page.getByRole('menuitem', { name: 'Getting started' }).click();
    await expect(page).toHaveURL(/\/help$/);
  });
});

test.describe('Help page, signed out', () => {
  test.use({ storageState: emptyStorageState });

  test('screenshots are not served without a session', async ({ request }) => {
    const res = await request.get('/help/images/01-workspaces.png');
    expect(res.status()).toBe(401);
  });

  test('/help does not render the guide without a session', async ({ page }) => {
    await page.goto('/help');
    await expect(page).not.toHaveURL(/\/help$/);
    await expect(page.getByTestId('help-guide')).toHaveCount(0);
  });
});
