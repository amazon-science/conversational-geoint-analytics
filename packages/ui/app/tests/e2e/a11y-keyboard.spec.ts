import { test, expect, type Page } from '@playwright/test';
import {
  openWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Keyboard-only operation (WCAG 2.1.1 Keyboard, 2.1.2 No Keyboard Trap,
 * 2.4.1 Bypass Blocks, 2.4.7 Focus Visible, 4.1.2 Name/Role/Value).
 *
 * Drives the workspace with Tab / Shift+Tab / Enter / Escape only. Every tab
 * stop must have an accessible name and a visible focus indicator, focus must
 * keep moving (no trap), the skip link must work, and a menu closed with
 * Escape must hand focus back to the control that opened it.
 */

interface Stop {
  tag: string;
  name: string;
  indicator: boolean;
}

/** Describe the focused element: its accessible name and whether focus is visible. */
async function describeFocus(page: Page): Promise<Stop | 'BODY'> {
  return page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body) return 'BODY' as const;

    const labelledBy = el
      .getAttribute('aria-labelledby')
      ?.split(/\s+/)
      .map((id) => document.getElementById(id)?.textContent ?? '')
      .join(' ');
    const name = (
      el.getAttribute('aria-label') ||
      labelledBy ||
      el.getAttribute('title') ||
      (el as HTMLInputElement).placeholder ||
      el.getAttribute('alt') ||
      el.textContent ||
      ''
    )
      .replace(/\s+/g, ' ')
      .trim();

    const snapshot = () => {
      const c = getComputedStyle(el);
      return [c.outlineStyle, c.outlineWidth, c.boxShadow, c.backgroundColor, c.color, c.borderColor].join('|');
    };
    const c = getComputedStyle(el);
    const ring =
      (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0) || c.boxShadow !== 'none';
    // Otherwise the focused look must at least differ from the unfocused one.
    const focused = snapshot();
    el.blur();
    const blurred = snapshot();
    el.focus();

    return { tag: el.tagName.toLowerCase(), name, indicator: ring || focused !== blurred };
  });
}

test.describe('Keyboard operation', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  let createdWorkspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    // Start from a fresh load so focus begins at the top of the document.
    await page.reload();
    await page.waitForSelector('[data-viewport-id]', { timeout: 30000 });
    await page.waitForTimeout(1500);
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('the skip link is the first stop and moves focus to the main content', async ({ page }) => {
    await page.keyboard.press('Tab');
    const first = await describeFocus(page);
    expect(first).not.toBe('BODY');
    expect((first as Stop).name).toBe('Skip to main content');

    // It must be visible when focused, not left clipped to a pixel.
    const box = await page.locator(':focus').boundingBox();
    expect(box && box.width > 40 && box.height > 12).toBe(true);

    await page.keyboard.press('Enter');
    const inMain = await page.evaluate(() => {
      const main = document.getElementById('main-content');
      return !!main && (document.activeElement === main || main.contains(document.activeElement));
    });
    expect(inMain).toBe(true);
  });

  test('every tab stop is named and shows focus, and focus never gets trapped', async ({ page }) => {
    const stops: Stop[] = [];
    let returnedToBody = false;
    for (let i = 0; i < 90; i++) {
      await page.keyboard.press('Tab');
      const stop = await describeFocus(page);
      if (stop === 'BODY') {
        returnedToBody = true;
        break;
      }
      // Next.js dev-mode overlay hosts; not part of the app.
      if (stop.tag === 'nextjs-portal') continue;
      stops.push(stop);
    }

    expect(returnedToBody, 'Tab should eventually leave the page (no keyboard trap)').toBe(true);
    expect(stops.length, 'a workspace has many keyboard stops').toBeGreaterThan(8);

    const unnamed = stops.filter((s) => !s.name).map((s) => s.tag);
    const noFocus = stops.filter((s) => !s.indicator).map((s) => `${s.tag}:${s.name}`);
    expect(unnamed, 'tab stops without an accessible name').toEqual([]);
    expect(noFocus, 'tab stops with no visible focus indicator').toEqual([]);
  });

  test('the user menu\'s Theme and Density controls are reachable and operable by keyboard', async ({ page }) => {
    const trigger = page.locator('header button:has-text("EA")').first();
    await trigger.focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('[role="menu"]')).toBeVisible();

    // Radix blocks Tab inside a menu, so Arrow keys are the only way in. Walk
    // down until the Theme item is focused (a few items at most).
    const theme = page.getByRole('menuitem', { name: /^(Light|Dark)$/ });
    for (let i = 0; i < 6 && !(await theme.evaluate((el) => el === document.activeElement)); i++) {
      await page.keyboard.press('ArrowDown');
    }
    await expect(theme).toBeFocused();

    const wasDark = await page.evaluate(() => document.documentElement.classList.contains('dark'));
    await page.keyboard.press('Enter');
    await expect
      .poll(() => page.evaluate(() => document.documentElement.classList.contains('dark')))
      .toBe(!wasDark);
    await expect(page.locator('[role="menu"]')).toBeVisible(); // stays open

    const density = page.getByRole('menuitem', { name: /Spaced|Compact/ });
    await page.keyboard.press('ArrowDown');
    await expect(density).toBeFocused();
    const before = (await density.innerText()).trim();
    await page.keyboard.press('Enter');
    await expect(density).not.toHaveText(before);
    await expect(page.locator('[role="menu"]')).toBeVisible();
  });

  for (const trigger of ['EA', 'Layout']) {
    test(`Escape closes the ${trigger} menu and returns focus to its trigger`, async ({ page }) => {
      const button = page.locator(`header button:has-text("${trigger}")`).first();
      await button.focus();
      await page.keyboard.press('Enter');
      await expect(page.locator('[role="menu"]')).toBeVisible();

      await page.keyboard.press('Escape');
      await expect(page.locator('[role="menu"]')).toHaveCount(0);
      await expect(button).toBeFocused();
    });
  }
});
