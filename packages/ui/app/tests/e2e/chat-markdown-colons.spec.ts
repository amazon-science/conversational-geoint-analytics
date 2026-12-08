import { test, expect } from '@playwright/test';
import {
  cleanupWorkspace,
  openChatInput,
  openWorkspace,
  EnterWorkspaceError,
} from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * An answer's colons survive rendering.
 *
 * Times, ratios and "label:value" pairs are everywhere in analyst answers, so
 * no markdown plugin that parses `:name` in text (remark-directive, for one)
 * may sit in components/ui/markdown.tsx.
 *
 * The stream is scripted (mockExecution); the chat, store and markdown
 * rendering are real. GET /chat/{id} serves the same answer so the app's
 * post-stream fetch keeps it on screen.
 */

const EXECUTION_ID = 'e2e-colons-execution';
const PROMPT = 'When did the gap run? e2e-colons';
const ANSWER =
  'The gap ran from **02:10 UTC** to 08:25 UTC, a 3:1 ratio of dark to lit time (status:open).';

test.describe('Chat markdown keeps colons', () => {
  let workspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('times, ratios and label:value pairs render verbatim', async ({ page }) => {
    test.setTimeout(180_000);
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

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
          title: 'e2e-colons',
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

    try {
      workspaceId = await openWorkspace(page);
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill(PROMPT);
    await input.press('Enter');

    const answer = page.locator('[data-viewport-id="chat"] [data-message-content]').last();
    await expect(answer).toContainText('02:10 UTC', { timeout: 30_000 });
    await expect(answer).toContainText('08:25 UTC');
    await expect(answer).toContainText('3:1 ratio');
    await expect(answer).toContainText('(status:open)');
  });
});
