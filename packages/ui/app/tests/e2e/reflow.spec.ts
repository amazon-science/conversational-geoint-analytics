import { test, expect, type Page } from '@playwright/test';
import {
  openWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Resize and reflow (WCAG 1.4.4 Resize Text, 1.4.10 Reflow; Section 508).
 *
 * Browser zoom to 200% / 400% at a 1280x1024 window is the same layout problem
 * as a 640x512 / 320x256 CSS-pixel viewport, so that is what is emulated. At
 * every zoom, no control a user needs may be pushed off-screen where it cannot
 * be reached: a control outside the viewport must sit inside a scrollable
 * container (and is reported), never be clipped by the app shell.
 *
 * The app shell is `overflow: hidden` on html/body, so document.scrollWidth
 * cannot reveal overflow here. We look at each visible control instead.
 */

const BASE = { width: 1280, height: 1024 };
const ZOOMS = [
  { zoom: 100, ...BASE },
  { zoom: 200, width: BASE.width / 2, height: BASE.height / 2 },
  { zoom: 400, width: BASE.width / 4, height: BASE.height / 4 },
];

interface Clipped {
  tag: string;
  label: string;
  left: number;
  right: number;
}

/** Visible interactive elements outside the viewport with no way to scroll to them. */
async function clippedControls(page: Page, scope = 'body'): Promise<Clipped[]> {
  return page.evaluate((scopeSelector) => {
    const vw = window.innerWidth;
    const SELECTOR =
      'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=menuitem], [role=tab]';

    const visible = (el: Element) => {
      const style = getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none') return false;
      const r = el.getBoundingClientRect();
      return r.width > 1 && r.height > 1;
    };

    // True when an ancestor can scroll horizontally, so the control is reachable.
    const inScroller = (el: Element) => {
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX;
        if ((ox === 'auto' || ox === 'scroll') && p.scrollWidth > p.clientWidth) return true;
      }
      return false;
    };

    // Closed drawers/menus are parked off-screen on purpose; they are inert to
    // everyone only if hidden from focus, which we do not excuse here.
    const out: Array<{ tag: string; label: string; left: number; right: number }> = [];
    for (const el of Array.from(
      (document.querySelector(scopeSelector) ?? document.body).querySelectorAll(SELECTOR),
    )) {
      if (!visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.left >= -1 && r.right <= vw + 1) continue;
      if (inScroller(el)) continue;
      out.push({
        tag: el.tagName.toLowerCase(),
        label: (
          el.getAttribute('aria-label') ||
          el.getAttribute('title') ||
          el.textContent ||
          ''
        )
          .trim()
          .slice(0, 40),
        left: Math.round(r.left),
        right: Math.round(r.right),
      });
    }
    return out;
  }, scope);
}

async function setZoom(page: Page, z: { width: number; height: number }) {
  await page.setViewportSize({ width: z.width, height: z.height });
  // Let layout / resize observers settle.
  await page.waitForTimeout(400);
}

test.describe('Reflow at 200% and 400% zoom', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  test('workspace list (/home) keeps every control reachable', async ({ page }, testInfo) => {
    await page.goto('/home');
    await page.waitForSelector('h1, [data-viewport-id]', { timeout: 30000 });
    for (const z of ZOOMS) {
      await setZoom(page, z);
      const clipped = await clippedControls(page);
      await testInfo.attach(`clipped-${z.zoom}`, {
        body: JSON.stringify(clipped, null, 2),
        contentType: 'application/json',
      });
      expect(clipped, `/home @ ${z.zoom}%`).toEqual([]);
    }
  });

  test.describe('workspace', () => {
    let createdWorkspaceId: string | null = null;

    test.afterEach(async ({ page }) => {
      await cleanupWorkspace(page, createdWorkspaceId);
      createdWorkspaceId = null;
    });

    test('keeps every control reachable at every zoom', async ({ page }, testInfo) => {
      try {
        createdWorkspaceId = await openWorkspace(page);
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
      for (const z of ZOOMS) {
        await setZoom(page, z);
        // App chrome first (workspace picker, layout, notifications, user
        // menu), then the whole page. At 400% (320px) the tiled workspace
        // collapses to a stacked, vertically scrolling column of panes.
        const header = await clippedControls(page, 'header');
        expect(header, `workspace header @ ${z.zoom}%`).toEqual([]);

        const clipped = await clippedControls(page);
        await testInfo.attach(`clipped-${z.zoom}`, {
          body: JSON.stringify(clipped, null, 2),
          contentType: 'application/json',
        });
        expect(clipped, `workspace @ ${z.zoom}%`).toEqual([]);
      }
    });
  });
});
