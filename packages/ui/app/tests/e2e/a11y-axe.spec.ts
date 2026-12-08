import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import {
  openWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Rendered accessibility audit (WCAG 2.2 A/AA; Section 508) with axe-core.
 *
 * The jest harness cannot check colour contrast (no layout engine) and never
 * sees real Radix overlays, so this runs axe against the live app in a real
 * browser: every page and overlay state a user can reach without data, in both
 * themes, plus the opt-in accessibility mode. Zero violations is the bar.
 *
 * axe "incomplete" results (checks it could not decide, e.g. text over the map
 * canvas) are not failures; they need a human look.
 */

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

interface Summary {
  state: string;
  rule: string;
  impact: string | null | undefined;
  nodes: string[];
}

async function audit(
  page: Page,
  state: string,
  opts: { overlay?: boolean } = {},
): Promise<Summary[]> {
  let builder = new AxeBuilder({ page }).withTags(TAGS);
  // A modal Radix menu/dialog marks everything behind it aria-hidden while
  // trapping focus inside, so the page behind is unreachable by keyboard. axe
  // still reports those hidden-but-tabbable nodes (aria-hidden-focus); that is
  // a known false positive for focus-trapped overlays, so skip it only there.
  if (opts.overlay) builder = builder.disableRules(['aria-hidden-focus']);
  const { violations } = await builder.analyze();
  return violations.map((v) => ({
    state,
    rule: v.id,
    impact: v.impact,
    nodes: v.nodes.slice(0, 3).map((n) => {
      const detail = (n.any[0]?.message ?? '').replace(/^Element has /, '');
      return `${n.target.join(' ')} ${detail}`.slice(0, 220);
    }),
  }));
}

async function setTheme(page: Page, theme: 'light' | 'dark') {
  await page.evaluate((t) => localStorage.setItem('theme', t), theme);
  await page.reload();
  await page.waitForSelector('[data-viewport-id]', { timeout: 30000 });
  // Let the basemap and viewport headers settle before measuring.
  await page.waitForTimeout(2000);
}

async function closeOverlay(page: Page) {
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
}

for (const theme of ['light', 'dark'] as const) {
  test.describe(`axe — ${theme} theme`, () => {
    test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

    let createdWorkspaceId: string | null = null;

    test.afterEach(async ({ page }) => {
      await cleanupWorkspace(page, createdWorkspaceId);
      createdWorkspaceId = null;
    });

    test('workspace, menus, home and dialogs have no violations', async ({ page }) => {
      try {
        createdWorkspaceId = await openWorkspace(page);
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
      await setTheme(page, theme);

      const found: Summary[] = [];
      found.push(...(await audit(page, 'workspace')));

      const overlays: Array<[string, () => Promise<unknown>]> = [
        ['user menu', () => page.locator('header button:has-text("EA")').first().click()],
        ['layout menu', () => page.locator('header button:has-text("Layout")').first().click()],
        ['notifications', () => page.locator('button[title="Notifications"]').first().click()],
        ['workspace picker', () => page.locator('header button:has(svg)').nth(1).click()],
      ];
      for (const [name, open] of overlays) {
        await open();
        await page.waitForTimeout(500);
        found.push(...(await audit(page, name, { overlay: true })));
        await closeOverlay(page);
      }

      // The one-click accessibility mode must itself meet the bar.
      await page.getByRole('button', { name: 'Enable accessibility' }).click();
      found.push(...(await audit(page, 'workspace, accessibility mode on')));
      await page.getByRole('button', { name: 'Disable accessibility' }).click();

      await page.goto('/home');
      await page.waitForSelector('h1', { timeout: 30000 });
      found.push(...(await audit(page, 'home')));

      await page.locator('button:has-text("Create workspace")').first().click();
      await page.waitForTimeout(600);
      found.push(...(await audit(page, 'create-workspace dialog', { overlay: true })));

      expect(found, `axe violations (${theme})`).toEqual([]);
    });
  });
}
