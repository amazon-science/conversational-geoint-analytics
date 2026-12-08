import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import {
  openWorkspace,
  cleanupWorkspace,
  openChatInput,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * Rendered accessibility audit of populated states (WCAG 2.2 A/AA).
 *
 * a11y-axe.spec.ts audits the empty app; this adds the content a user actually
 * reads: a chat answer with rich markdown (headings, lists, a table, code, a
 * link, a quote), and every viewport type the type switcher offers. Zero axe
 * violations in light and dark.
 */

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const EXECUTION_ID = 'e2e-a11y-populated';
const PROMPT = 'Summarise the port anomalies e2e-a11y';
const ANSWER = [
  '## Findings',
  '',
  'The port logged **3 anomalies** between 02:10 and 08:25 UTC:',
  '',
  '1. A *transponder gap* near the breakwater',
  '2. A speed drop close to [Rotterdam](https://example.com/port)',
  '3. A `loitering` flag on two vessels',
  '',
  '| Vessel | Gap (h) | Status |',
  '| --- | --- | --- |',
  '| MV Alder | 6.2 | open |',
  '| MV Birch | 1.1 | closed |',
  '',
  '> Treat these as unverified until confirmed.',
  '',
  '```python',
  'anomalies = [a for a in tracks if a.gap_hours > 1]',
  '```',
].join('\n');

interface Summary {
  state: string;
  rule: string;
  impact: string | null | undefined;
  nodes: string[];
}

async function audit(page: Page, state: string): Promise<Summary[]> {
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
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

/** Script one chat turn: the stream is fake, the chat and rendering are real. */
async function scriptChat(page: Page) {
  let chatId: string | null = null;
  await page.route('**/entmoot/api/v1/chat', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const resp = await route.fetch();
    const body = await resp.json().catch(() => null);
    if (body?.chat_id) chatId = body.chat_id;
    await route.fulfill({ response: resp, body: JSON.stringify(body) });
  });
  await page.route('**/entmoot/api/v1/chat/*', (route) => {
    const req = route.request();
    if (
      req.method() !== 'GET' ||
      !chatId ||
      !new URL(req.url()).pathname.endsWith(`/chat/${encodeURIComponent(chatId)}`)
    ) {
      return route.continue();
    }
    const now = new Date().toISOString();
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        chat_id: chatId,
        title: 'e2e-a11y',
        messages: [
          {
            message_id: `req-${EXECUTION_ID}`,
            chat_id: chatId,
            parent_id: null,
            kind: 'request',
            parts: [{ part_kind: 'text', content: PROMPT, timestamp: now }],
            timestamp: now,
            status: 'complete',
          },
          {
            message_id: `resp-${EXECUTION_ID}`,
            chat_id: chatId,
            parent_id: `req-${EXECUTION_ID}`,
            kind: 'response',
            parts: [{ part_kind: 'text', content: ANSWER, timestamp: now }],
            timestamp: now,
            status: 'complete',
          },
        ],
      }),
    });
  });
  await mockExecution(page, {
    executionId: EXECUTION_ID,
    buildEvents: (ctx) => bracketEvents(ctx, [{ type: 'content', content: ANSWER }]),
  });
}

for (const theme of ['light', 'dark'] as const) {
  test.describe(`axe, populated — ${theme} theme`, () => {
    test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS + 120_000 });

    let createdWorkspaceId: string | null = null;

    test.afterEach(async ({ page }) => {
      await cleanupWorkspace(page, createdWorkspaceId);
      createdWorkspaceId = null;
    });

    test('a rich chat answer and every viewport type have no violations', async ({ page }) => {
      await page.context().clearCookies({ name: 'fangorn_session_data' });
      await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
      await scriptChat(page);

      try {
        createdWorkspaceId = await openWorkspace(page);
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
      await page.evaluate((t) => localStorage.setItem('theme', t), theme);
      await page.reload();
      await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 30000 });

      const input = await openChatInput(page, 'chat');
      await input.fill(PROMPT);
      await input.press('Enter');
      const answer = page.locator('[data-viewport-id="chat"] [data-message-content]').last();
      await expect(answer).toContainText('3 anomalies', { timeout: 30_000 });
      await expect(answer.locator('table')).toBeVisible();
      await page.waitForTimeout(1000);

      const found: Summary[] = [];
      found.push(...(await audit(page, 'chat with a rich answer')));

      // Walk the map pane through every viewport type in the switcher.
      const header = () =>
        page.locator('[data-viewport-id="map"] [class*="group/header"] button').first();
      await header().click();
      const items = () => page.locator('[role^="menuitem"]');
      const labels = (await items().allInnerTexts()).map((t) => t.trim());
      await page.keyboard.press('Escape');
      await expect(page.locator('[role="menu"]')).toHaveCount(0);
      expect(labels.length, 'type switcher lists the viewport types').toBeGreaterThan(8);

      for (const label of labels.filter((l) => l !== 'Map' && l !== 'Chat')) {
        await header().click();
        await expect(page.locator('[role="menu"]')).toBeVisible();
        await items().filter({ hasText: new RegExp(`^\\s*${label}\\s*$`) }).first().click();
        await page.waitForTimeout(1200);
        found.push(...(await audit(page, `viewport: ${label}`)));
      }

      expect(found, `axe violations (${theme}, populated)`).toEqual([]);
    });
  });
}
