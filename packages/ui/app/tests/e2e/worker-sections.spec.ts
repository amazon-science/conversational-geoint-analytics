import { test, expect, type Page } from '@playwright/test';
import { openChatInput, openWorkspace } from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * E2E coverage for #609 — interleaved worker output renders as labelled
 * subagent sections, with identical grouping after a refresh.
 *
 * Spawned chat workers stream events interleaved with the lead's on one SSE
 * channel, tagged with a unique source_id ("role#ordinal"). The fix
 * partitions the timeline by source_id BEFORE content merging, so:
 *   - each worker gets its own collapsible section (data-worker-source-id),
 *     labelled with its source_id — two SAME-ROLE workers stay distinct;
 *   - worker content never merges into the lead's answer text;
 *   - a database reload (persisted parts carry source/source_id metadata)
 *     produces the SAME grouping, even though reloads carry no
 *     worker_start/worker_end brackets.
 *
 * The event stream is scripted via the mock-execution harness (chat, store
 * pipeline, and rendering are real). Because the scripted execution persists
 * nothing server-side, GET /chat/{id} is also mocked with the transcript the
 * real server would return — the request row while streaming, the full
 * persisted-parts transcript afterwards — otherwise the app's own
 * post-submit fetch would wipe the streamed messages.
 */

const EXECUTION_ID = 'e2e-609-execution';
const RESPONSE_ID = `resp-${EXECUTION_ID}`;
const REQUEST_ID = `req-${EXECUTION_ID}`;
const WORKER_A = 'researcher#1';
const WORKER_B = 'researcher#2';
const PROMPT = 'Run two research workers e2e-609';
const A_TEXT = 'WORKER-A-FINDING e2e-609: alpha.';
const B_TEXT = 'WORKER-B-FINDING e2e-609: bravo.';

/** Assert the shared grouping contract inside the chat viewport. */
async function expectGrouping(page: Page) {
  const chat = page.locator('[data-viewport-id="chat"]');

  // Two distinct, labelled worker sections — same role, distinct ordinals.
  const sectionA = chat.locator(`[data-worker-source-id="${WORKER_A}"]`);
  const sectionB = chat.locator(`[data-worker-source-id="${WORKER_B}"]`);
  await expect(sectionA, 'worker A section missing').toHaveCount(1, {
    timeout: 30_000,
  });
  await expect(sectionB, 'worker B section missing').toHaveCount(1, {
    timeout: 30_000,
  });
  await expect(sectionA.getByText(WORKER_A)).toBeVisible();
  await expect(sectionB.getByText(WORKER_B)).toBeVisible();

  // Expand and verify each worker's content landed in ITS OWN section.
  await sectionA.locator('button').first().click();
  await expect(sectionA.getByText(A_TEXT)).toBeVisible();
  await expect(sectionA.getByText(B_TEXT)).toHaveCount(0);

  await sectionB.locator('button').first().click();
  await expect(sectionB.getByText(B_TEXT)).toBeVisible();
  await expect(sectionB.getByText(A_TEXT)).toHaveCount(0);

  // The lead's answer contains its own text but NEITHER worker's output
  // merged into it (the pre-fix failure mode). The worker sections render
  // INSIDE the message body, so strip their subtrees before reading the
  // lead's text.
  const leadBody = chat.locator('[data-message-content]').last();
  await expect(leadBody).toContainText('LEAD-SUMMARY e2e-609');
  const leadText = await leadBody.evaluate((el) => {
    const clone = el.cloneNode(true) as HTMLElement;
    clone
      .querySelectorAll('[data-worker-source-id]')
      .forEach((w) => w.remove());
    return clone.textContent ?? '';
  });
  expect(leadText, 'worker A output merged into the lead').not.toContain(
    'WORKER-A-FINDING',
  );
  expect(leadText, 'worker B output merged into the lead').not.toContain(
    'WORKER-B-FINDING',
  );
}

test.describe('Worker subagent sections (#609)', () => {
  test('interleaved same-role workers render as labelled sections, identical after refresh', async ({
    page,
  }) => {
    test.setTimeout(180_000);
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    let chatId: string | null = null;

    // Capture the chat id the moment the app creates the session, so the
    // chat-transcript mock below can match its very first fetch.
    await page.route('**/entmoot/api/v1/chat', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const resp = await route.fetch();
      const body = await resp.json().catch(() => null);
      if (body?.chat_id) chatId = body.chat_id;
      await route.fulfill({ response: resp, body: JSON.stringify(body) });
    });

    const requestMessage = () => ({
      message_id: REQUEST_ID,
      chat_id: chatId,
      parent_id: null,
      kind: 'request',
      parts: [
        {
          part_kind: 'text',
          content: PROMPT,
          timestamp: new Date().toISOString(),
        },
      ],
      timestamp: new Date().toISOString(),
      status: 'complete',
    });

    // Persisted-parts response, as the server stores worker output: parts
    // carry source/source_id metadata, no lifecycle brackets.
    const responseMessage = () => {
      const nowIso = new Date().toISOString();
      return {
        message_id: RESPONSE_ID,
        chat_id: chatId,
        parent_id: REQUEST_ID,
        kind: 'response',
        parts: [
          { part_kind: 'text', content: 'LEAD-SUMMARY ', timestamp: nowIso },
          {
            part_kind: 'text',
            content: A_TEXT,
            timestamp: nowIso,
            metadata: { source: 'researcher', source_id: WORKER_A },
          },
          {
            part_kind: 'text',
            content: B_TEXT,
            timestamp: nowIso,
            metadata: { source: 'researcher', source_id: WORKER_B },
          },
          {
            part_kind: 'text',
            content: 'e2e-609: both workers reported.',
            timestamp: nowIso,
          },
        ],
        timestamp: nowIso,
        status: 'complete',
      };
    };

    await page.route('**/entmoot/api/v1/chat/*', (route) => {
      const req = route.request();
      if (
        req.method() !== 'GET' ||
        !chatId ||
        !new URL(req.url()).pathname.endsWith(
          `/chat/${encodeURIComponent(chatId)}`,
        )
      ) {
        return route.continue();
      }
      // Serve the full persisted transcript (request + metadata-tagged
      // response parts). Live streaming skips fetchMessages while active,
      // and any post-stream fetch must rebuild the identical grouping —
      // which is precisely the #609 reload contract under test.
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          chat_id: chatId,
          title: 'e2e-609',
          messages: [requestMessage(), responseMessage()],
        }),
      });
    });

    await mockExecution(page, {
      executionId: EXECUTION_ID,
      buildEvents: (ctx) => {
        return bracketEvents(ctx, [
          // Deliberately interleaved: lead / A / B / A-end / lead / B-end.
          { type: 'content', content: 'LEAD-SUMMARY ' },
          { type: 'worker_start', source_id: WORKER_A, role: 'researcher', goal: 'find alpha' },
          { type: 'worker_start', source_id: WORKER_B, role: 'researcher', goal: 'find bravo' },
          { type: 'content', source_id: WORKER_A, source: 'researcher', content: A_TEXT },
          { type: 'content', source_id: WORKER_B, source: 'researcher', content: B_TEXT },
          { type: 'worker_end', source_id: WORKER_A, role: 'researcher', status: 'completed' },
          { type: 'content', content: 'e2e-609: both workers reported.' },
          { type: 'worker_end', source_id: WORKER_B, role: 'researcher', status: 'completed' },
        ]);
      },
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill(PROMPT);
    await input.press('Enter');

    // --- Live grouping -------------------------------------------------------
    await expectGrouping(page);

    // --- Refresh grouping ----------------------------------------------------
    // Reload rebuilds the timeline from persisted parts alone (the mocked
    // chat fetch above now returns the full transcript) — grouping must be
    // identical despite the absence of worker_start/worker_end brackets.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });

    // The remounted chat viewport may show the conversation list; reopen the
    // conversation if the transcript isn't already on screen.
    const chat = page.locator('[data-viewport-id="chat"]');
    const transcriptVisible = await chat
      .getByText('LEAD-SUMMARY e2e-609')
      .first()
      .isVisible({ timeout: 5_000 })
      .catch(() => false);
    if (!transcriptVisible) {
      await chat.getByText('e2e-609').first().click();
    }

    await expectGrouping(page);
  });
});
