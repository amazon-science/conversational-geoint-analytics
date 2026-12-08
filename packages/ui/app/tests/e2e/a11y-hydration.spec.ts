import { test, expect } from '@playwright/test';

/**
 * Saved accessibility settings must not break hydration.
 *
 * The settings live in localStorage, which the server cannot see. Anything
 * that renders text from them on the first client render disagrees with the
 * server HTML: React then discards the server tree ("Hydration failed ...")
 * and, as a side effect, warns about the pre-paint <script> being rendered on
 * the client. This loads the app with the mode saved as on and as off and
 * requires a clean console either way.
 */

const SAVED_ON = JSON.stringify({
  textSize: 125,
  highContrast: true,
  highlightLinks: true,
  readableFont: true,
  increasedSpacing: true,
  reduceMotion: true,
});

for (const [name, saved] of [
  ['accessibility mode saved as on', SAVED_ON],
  ['no saved settings', null],
] as const) {
  test(`no hydration errors with ${name}`, async ({ page }) => {
    const problems: string[] = [];
    page.on('console', (m) => {
      if (m.type() === 'error') problems.push(m.text());
    });
    page.on('pageerror', (e) => problems.push(String(e)));

    await page.goto('/home');
    await page.evaluate((v) => {
      if (v) localStorage.setItem('fangorn:a11y:settings', v);
      else localStorage.removeItem('fangorn:a11y:settings');
    }, saved);
    await page.reload();
    await page.waitForSelector('h1', { timeout: 30000 });
    await page.waitForTimeout(1500);

    expect(problems.filter((p) => /hydrat|script tag|didn.?t match/i.test(p))).toEqual([]);

    // After mount the button reflects the saved state.
    await expect(
      page.getByRole('button', {
        name: saved ? 'Disable accessibility' : 'Enable accessibility',
      }),
    ).toBeVisible();
    await page.evaluate(() => localStorage.removeItem('fangorn:a11y:settings'));
  });
}
