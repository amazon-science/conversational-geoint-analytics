import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, type Locator, type Page } from '@playwright/test';
import {
  cleanupWorkspace,
  latestAssistantMessageId,
  openChatInput,
  waitForAssistantAnswer,
} from '../e2e/flows/_invariants';

/**
 * Walks the getting-started guide against a live deployment and saves the
 * screenshots embedded in content/help/getting-started.md. Run with
 * playwright.docs.config.ts. The assistant's answers vary run to run, so this
 * waits for each to finish rather than asserting on its content.
 */

const OUT_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../content/help/images',
);

/** Neutral marking for published screenshots, whatever this deployment sets. */
const BANNER_TEXT = process.env.DOCS_BANNER_TEXT || 'UNCLASSIFIED';

const WORKSPACE_NAME = 'Earthquake watch';

const ANSWER_TIMEOUT_MS = 5 * 60_000;

const PROMPTS = {
  sources: 'What data sources do I have access to, and what do they provide?',
  quakes:
    'Find earthquakes of magnitude 4.5 or greater in the last 7 days and ' +
    'show them on the map.',
  watch:
    'Check every hour for new earthquakes of magnitude 6 or greater and ' +
    'alert me when one appears.',
};

/**
 * Hides chrome that only exists on a dev deployment (the Next.js dev
 * indicator) and transient toasts, so they don't land in a screenshot.
 */
const HIDE_CSS = `
  nextjs-portal { display: none !important; }
  [role="region"][aria-label^="Notifications"] { display: none !important; }
`;

async function prepare(page: Page): Promise<void> {
  await page.addStyleTag({ content: HIDE_CSS });
  const hideA11y = page.getByRole('button', { name: 'Hide accessibility button' });
  if (await hideA11y.isVisible().catch(() => false)) await hideA11y.click();
  await page.evaluate((text) => {
    for (const el of document.querySelectorAll<HTMLElement>(
      '[role="note"][aria-label^="Classification"]',
    )) {
      el.textContent = text;
      el.setAttribute('aria-label', `Classification: ${text}`);
    }
  }, BANNER_TEXT);
  await page.waitForTimeout(500); // let transitions settle
}

async function shot(page: Page, name: string, target?: Locator): Promise<void> {
  await prepare(page);
  const file = path.join(OUT_DIR, `${name}.png`);
  if (target) await target.screenshot({ path: file });
  else await page.screenshot({ path: file });
}

function pane(page: Page, id: string): Locator {
  return page.locator(`[data-viewport-id="${id}"]`);
}

/** Switch a pane to another type through its title dropdown, as a user would. */
async function setPane(page: Page, id: string, label: string): Promise<Locator> {
  const p = pane(page, id);
  await p.locator('button').first().click();
  await page.getByRole('menuitem', { name: label, exact: true }).click();
  await page.waitForTimeout(1000);
  return p;
}

async function ask(page: Page, prompt: string): Promise<void> {
  const before = await latestAssistantMessageId(page);
  const input = await openChatInput(page);
  await input.fill(prompt);
  await input.press('Enter');
  await waitForAssistantAnswer(page, {
    timeoutMs: ANSWER_TIMEOUT_MS,
    afterAssistantMessageId: before,
  });
}

test('getting-started screenshots', async ({ page }) => {
  let workspaceId: string | null = null;
  try {
    // Section 2: Workspaces page and the create dialog.
    await page.goto('/home');
    await page.getByRole('heading', { name: 'Workspaces' }).waitFor();
    await shot(page, '01-workspaces');

    await page.getByRole('button', { name: 'Create workspace' }).first().click();
    await page.locator('#ws-name').fill(WORKSPACE_NAME);
    await shot(page, '02-create-workspace', page.getByRole('dialog'));
    await page.locator('button[type="submit"]:has-text("Create")').click();
    await page.waitForURL(/\/workspace\/ws-/);
    workspaceId = page.url().match(/\/workspace\/(ws-[^/?#]+)/)?.[1] ?? null;
    await page.locator('[data-viewport-id]').first().waitFor();

    // Section 3: the Layout menu, then the Analysis layout.
    await page.getByRole('button', { name: 'Layout' }).click();
    await page.getByRole('menuitem', { name: 'Analysis' }).waitFor();
    await shot(page, '03-layout-menu');
    await page.getByRole('menuitem', { name: 'Analysis' }).click();
    await pane(page, 'map').waitFor();

    // Section 4: first analysis, in the guide's order.
    await ask(page, PROMPTS.sources);
    await ask(page, PROMPTS.quakes);
    const explorer = pane(page, 'explorer');
    const hasObjects = async () =>
      !(await explorer.getByText('No objects in this workspace').isVisible());
    if (!(await hasObjects())) {
      // Known issue: a brand-new workspace's Explorer and map can miss the first
      // datasets until a reload. Surface it rather than hide it.
      console.warn('[docs-capture] Explorer empty after answer; reloading');
      await page.reload();
      await pane(page, 'map').waitFor();
    }
    await page.waitForTimeout(3000); // map tiles and layers
    await shot(page, '04-first-analysis');

    // Section 5: the step card with its code, and the dataset's lineage.
    const chat = pane(page, 'chat');
    await chat.getByRole('button', { name: /What ran/ }).last().click();
    const showCode = chat.getByRole('button', { name: 'Show code' }).first();
    if (await showCode.isVisible().catch(() => false)) await showCode.click();
    await shot(page, '05-step-details', chat);

    await explorer.getByText('usgs_seismic_data').first().click().catch(() => {});
    await explorer.getByRole('tab', { name: 'Lineage' }).click().catch(async () => {
      await explorer.getByText('Lineage', { exact: true }).first().click();
    });
    await page.waitForTimeout(1500);
    // Maximize so the graph's labels are legible, then fit it to the pane.
    await explorer.hover();
    await explorer.locator('[title="Maximize"]').first().click();
    await page.locator('.react-flow__controls-fitview').first().click().catch(() => {});
    await page.waitForTimeout(1000);
    await shot(page, '06-lineage', explorer);
    await explorer.hover();
    await explorer.locator('[title="Restore"]').first().click();

    // Section 4: document upload.
    await shot(page, '07-document-upload', await setPane(page, 'explorer', 'Document Upload'));

    // Section 6: save a watch, then Plans and Alerts.
    await ask(page, PROMPTS.watch);
    const plans = await setPane(page, 'table', 'Plans');
    await shot(page, '08-plans', plans);
    await plans.getByText(/earthquake/i).first().click();
    await page.waitForTimeout(1500);
    await shot(page, '09-script-detail', plans);

    await shot(page, '10-alerts', await setPane(page, 'explorer', 'Alerts'));
  } finally {
    if (process.env.DOCS_KEEP_WORKSPACE !== '1') {
      await cleanupWorkspace(page, workspaceId);
    }
  }
});
