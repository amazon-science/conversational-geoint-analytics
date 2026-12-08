import { test, expect, type Page } from '@playwright/test';
import {
  VIEWPORT_READY_TIMEOUT_MS,
  cleanupWorkspace,
  openChatInput,
  openWorkspace,
} from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * E2E coverage for #566 — subagent visibility and skill loading, driven through
 * the real store and rendering pipeline with a scripted event stream.
 *
 * What each assertion here is protecting:
 *
 * - a skill activation reads as a one-line statement, and the playbook is NOT in
 *   the transcript until asked for — the wall-of-markdown this ticket removed;
 * - a worker's activation renders identically to the lead's, in its own box;
 * - the spawn card names its fan-out, so the boxes beneath it have a parent;
 * - a worker's goal is on screen BOTH live (from the `worker_start` bracket) and
 *   after a reload (recovered from the spawn call's persisted `tasks`, since the
 *   bracket is a lifecycle event and never persisted);
 * - the transcript does not overflow its panel — a subagent goal label once
 *   stretched the whole conversation column past the viewport, clipping every
 *   message including plain prose;
 * - a refused activation reads as a failure rather than a successful load.
 *
 * The event stream is scripted, so the chat session, store pipeline and
 * rendering are all real; only the agent's events are fixed. Backend behaviour
 * (a worker actually being able to activate a skill) is covered by
 * `packages/tests/integration/components/entmoot/test_worker_skill_activation.py`.
 */

const EXECUTION_ID = 'e2e-566-execution';
const RESPONSE_ID = `resp-${EXECUTION_ID}`;
const REQUEST_ID = `req-${EXECUTION_ID}`;
const WORKER = 'scout#1';
const WORKER_ROLE = 'scout';
const PROMPT = 'Load the playbook then spawn a scout e2e-566';

/** Unique so it cannot be confused with any other text on screen. */
const WORKER_GOAL = 'survey the harbour e2e-566';

/** A line that exists ONLY inside the playbook body. */
const PLAYBOOK_MARKER = 'SEGMENT-TRACKS-FIRST-e2e-566';
const PLAYBOOK = [
  '# Spatial analytics',
  '',
  `Guidance: ${PLAYBOOK_MARKER}`,
  '',
  '## Pipeline',
  '1. segment_tracks(dataset)',
].join('\n');

const STATEMENT = 'Loaded spatial-analytics skill';
const SPAWN_LABEL = 'Spawned 1 subagent';

// The reload must NOT resume the scripted SSE stream, or it would replay the
// live path and never exercise persisted parts. That isolation rests on the
// response id differing from the execution id, since the events route is keyed
// on the latter — which the `resp-` prefix above guarantees structurally. Do not
// "simplify" RESPONSE_ID to equal EXECUTION_ID: the reload would silently become
// a live replay and this spec would still pass while testing nothing new.

/** The chat panel's content must never be wider than the panel itself. */
async function expectNoHorizontalOverflow(page: Page) {
  const measured = await page
    .locator('[data-viewport-id="chat"]')
    .evaluate((chat) => {
      let widest = 0;
      let culprit = '';
      const walk = (el: Element, depth: number) => {
        if (depth > 22) return;
        const w = (el as HTMLElement).offsetWidth;
        if (w > widest) {
          widest = w;
          culprit = el.className?.toString().slice(0, 90) ?? '';
        }
        for (const child of Array.from(el.children)) walk(child, depth + 1);
      };
      walk(chat, 0);
      return { panel: (chat as HTMLElement).clientWidth, widest, culprit };
    });

  expect(
    measured.widest,
    `chat content overflows its panel by ${measured.widest - measured.panel}px ` +
      `(widest element: ${measured.culprit}). A non-wrapping descendant without ` +
      `min-w-0 stretches the whole column and clips every message.`,
  ).toBeLessThanOrEqual(measured.panel + 2);
}

/**
 * The contract, asserted identically against the live stream and the reloaded
 * transcript — which is the point: the two must be indistinguishable.
 */
async function expectSkillPresentation(page: Page) {
  const chat = page.locator('[data-viewport-id="chat"]');

  // The fan-out that produced the boxes below names itself.
  await expect(chat.getByText(SPAWN_LABEL).first()).toBeVisible({
    timeout: 30_000,
  });

  const leadStatement = chat.getByText(STATEMENT).first();
  await expect(leadStatement, 'lead skill statement missing').toBeVisible({
    timeout: 30_000,
  });

  // The playbook is NOT dumped into the transcript.
  await expect(
    chat.getByText(PLAYBOOK_MARKER),
    'the playbook was rendered without being asked for',
  ).toHaveCount(0);

  // Clicking reveals it; clicking again puts it away.
  await leadStatement.click();
  await expect(chat.getByText(PLAYBOOK_MARKER).first()).toBeVisible();
  await leadStatement.click();
  await expect(chat.getByText(PLAYBOOK_MARKER)).toHaveCount(0);

  // The worker's own box: collapsed, captioned with its goal, reporting work.
  const section = chat.locator(`[data-worker-source-id="${WORKER}"]`);
  await expect(section, 'worker section missing').toHaveCount(1);
  await expect(
    section.getByText(STATEMENT),
    "the lead's activation leaked into the worker section",
  ).toHaveCount(0);
  await expect(
    section.getByText(WORKER_GOAL),
    'worker box has no goal — live it comes from worker_start, on reload from the spawn args',
  ).toBeVisible();
  // Exact: the regression this pins is an INFLATED count, and a substring match
  // on '1 tool' is also satisfied by '11 tools'.
  await expect(section.getByText(/^1 tool$/)).toBeVisible();

  // Opening it shows the worker's activation, rendered the same way.
  await section.getByText(WORKER).click();
  await expect(section.getByText(STATEMENT)).toHaveCount(1);
  await expect(chat.getByText(PLAYBOOK_MARKER)).toHaveCount(0);
  await section.getByText(STATEMENT).click();
  await expect(section.getByText(PLAYBOOK_MARKER).first()).toBeVisible();

  await expectNoHorizontalOverflow(page);
}

test.describe('Skill activation rendering (#566)', () => {
  // Every spec that mints a workspace must release it; with retries: 2 a leak
  // is up to 3 stale workspaces per run, which is the accumulation these specs
  // blame for UI-E2E flakiness.
  let workspaceId: string | null = null;
  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('reads as a one-line statement in lead and worker, live and after reload', async ({
    page,
  }) => {
    test.setTimeout(240_000);
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    let chatId: string | null = null;
    // Count transcript fetches so the reload phase can prove it re-fetched
    // rather than re-rendering surviving store state.
    let transcriptFetches = 0;

    await page.route('**/entmoot/api/v1/chat', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const resp = await route.fetch();
      const body = await resp.json().catch(() => null);
      // Only the FIRST created session is ours; a later POST (e.g. the UI
      // minting another chat) must not steal the id out from under the stubs.
      if (body?.chat_id && !chatId) chatId = body.chat_id;
      await route.fulfill({ response: resp, body: JSON.stringify(body) });
    });

    const nowIso = () => new Date().toISOString();

    /** The spawn call, persisted — this is where a reloaded goal comes from. */
    const spawnParts = () => [
      {
        part_kind: 'tool-call',
        tool_name: 'spawn',
        tool_id: 'spawn-1',
        tool_args: { tasks: [{ role: WORKER_ROLE, goal: WORKER_GOAL }] },
        timestamp: nowIso(),
      },
      {
        part_kind: 'tool-return',
        tool_name: 'spawn',
        tool_id: 'spawn-1',
        result: JSON.stringify({ workers: [{ role: WORKER_ROLE, status: 'completed' }] }),
        timestamp: nowIso(),
      },
    ];

    /** A persisted skills call/return pair, optionally worker-tagged. */
    const skillParts = (worker?: string) => {
      const metadata = worker
        ? { metadata: { source: WORKER_ROLE, source_id: worker } }
        : {};
      const toolId = worker ? 'w-skill' : 'l-skill';
      return [
        {
          part_kind: 'tool-call',
          tool_name: 'skills',
          tool_id: toolId,
          tool_args: { skill_name: 'spatial-analytics' },
          timestamp: nowIso(),
          ...metadata,
        },
        {
          part_kind: 'tool-return',
          tool_name: 'skills',
          tool_id: toolId,
          result: PLAYBOOK,
          timestamp: nowIso(),
          ...metadata,
        },
      ];
    };

    const requestMessage = () => ({
      message_id: REQUEST_ID,
      chat_id: chatId,
      parent_id: null,
      kind: 'request',
      parts: [{ part_kind: 'text', content: PROMPT, timestamp: nowIso() }],
      timestamp: nowIso(),
      status: 'complete',
    });

    // Deliberately carries NO worker_start/worker_end: those are lifecycle
    // events the server never persists, so this is what a reload really sees.
    const responseMessage = () => ({
      message_id: RESPONSE_ID,
      chat_id: chatId,
      parent_id: REQUEST_ID,
      kind: 'response',
      parts: [
        { part_kind: 'text', content: 'LEAD-566: reading the playbook. ', timestamp: nowIso() },
        ...skillParts(),
        // Prose between the two activations, as a real agent produces ("now
        // I'll spawn a scout…"). It also SPLITS them into separate cards:
        // consecutive top-level activities merge into one "Used 2 tools" group
        // whose individual labels only appear once expanded.
        { part_kind: 'text', content: 'LEAD-566: now spawning. ', timestamp: nowIso() },
        ...spawnParts(),
        ...skillParts(WORKER),
        { part_kind: 'text', content: 'LEAD-566: done.', timestamp: nowIso() },
      ],
      timestamp: nowIso(),
      status: 'complete',
    });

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
      // ALWAYS serve the full persisted transcript, never the request row
      // alone. Live streaming skips this fetch while a response is active, but
      // the app re-fetches once the stream ends — and a response-less payload
      // then REPLACES the streamed message, so the statement under test
      // vanishes mid-assertion. (That is exactly how this spec first failed in
      // CI: `toBeVisible` passed, then `.click()` timed out with the locator
      // resolving to nothing.) Serving the equivalent transcript makes the
      // post-stream fetch a visual no-op, and the reload phase below renders
      // the same content from parts.
      transcriptFetches += 1;
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          chat_id: chatId,
          title: 'e2e-566',
          messages: [requestMessage(), responseMessage()],
        }),
      });
    });

    /** A paired skills activation on the live stream. */
    const skillEvents = (toolId: string, worker?: string) => {
      const tag = worker ? { source: WORKER_ROLE, source_id: worker } : {};
      return [
        {
          type: 'tool_call',
          tool_id: toolId,
          tool_name: 'skills',
          tool_args: { skill_name: 'spatial-analytics' },
          ...tag,
        },
        {
          type: 'tool_return',
          tool_id: toolId,
          tool_name: 'skills',
          result: PLAYBOOK,
          ...tag,
        },
      ];
    };

    await mockExecution(page, {
      executionId: EXECUTION_ID,
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          { type: 'content', content: 'LEAD-566: reading the playbook. ' },
          ...skillEvents('l-skill'),
          // Prose between the activations, as a real agent produces — and it
          // keeps them as separate cards rather than one merged "Used 2 tools".
          { type: 'content', content: 'LEAD-566: now spawning. ' },
          {
            type: 'tool_call',
            tool_id: 'spawn-1',
            tool_name: 'spawn',
            tool_args: { tasks: [{ role: WORKER_ROLE, goal: WORKER_GOAL }] },
          },
          {
            type: 'worker_start',
            source_id: WORKER,
            role: WORKER_ROLE,
            goal: WORKER_GOAL,
          },
          ...skillEvents('w-skill', WORKER),
          {
            type: 'worker_end',
            source_id: WORKER,
            role: WORKER_ROLE,
            status: 'completed',
          },
          {
            type: 'tool_return',
            tool_id: 'spawn-1',
            tool_name: 'spawn',
            result: JSON.stringify({
              workers: [{ role: WORKER_ROLE, status: 'completed' }],
            }),
          },
          { type: 'content', content: 'LEAD-566: done.' },
        ]),
    });

    workspaceId = await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });
    const input = await openChatInput(page, 'chat');
    await input.fill(PROMPT);
    await input.press('Enter');

    // --- Live: the goal comes from the worker_start bracket ----------------
    await expectSkillPresentation(page);

    const chat = page.locator('[data-viewport-id="chat"]');
    await expect(chat.locator('[data-message-content]').last()).toContainText(
      'LEAD-566: done.',
    );

    // --- Reloaded: no brackets, so the goal must be recovered --------------
    // The worker section is rebuilt from part metadata alone, its statement
    // named from the persisted skills args, and its goal from the persisted
    // spawn args.
    transcriptFetches = 0;
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    // Wait for the transcript properly. `isVisible({timeout})` does NOT wait —
    // the option is ignored — so probing it right after domcontentloaded always
    // reports false.
    await expect(chat.getByText('LEAD-566: done.').first()).toBeVisible({
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    // Prove the reload took the persisted-parts path rather than re-rendering
    // surviving store state or replaying the SSE mock.
    expect(
      transcriptFetches,
      'the reload did not re-fetch the transcript, so the persisted-parts path was not exercised',
    ).toBeGreaterThan(0);

    await expectSkillPresentation(page);
  });

  test('a refused activation reads as a failure, not a successful load', async ({
    page,
  }) => {
    test.setTimeout(180_000);

    const EXEC = 'e2e-566-refusal';
    const REFUSAL =
      "Skill 'maritime-forensics' not found. Available skills: spatial-analytics";
    let chatId: string | null = null;

    await page.route('**/entmoot/api/v1/chat', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const resp = await route.fetch();
      const body = await resp.json().catch(() => null);
      if (body?.chat_id && !chatId) chatId = body.chat_id;
      await route.fulfill({ response: resp, body: JSON.stringify(body) });
    });

    const nowIso = () => new Date().toISOString();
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
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          chat_id: chatId,
          title: 'e2e-566-refusal',
          messages: [
            {
              message_id: `req-${EXEC}`,
              chat_id: chatId,
              parent_id: null,
              kind: 'request',
              parts: [{ part_kind: 'text', content: 'Load a missing skill e2e-566', timestamp: nowIso() }],
              timestamp: nowIso(),
              status: 'complete',
            },
            {
              message_id: `resp-${EXEC}`,
              chat_id: chatId,
              parent_id: `req-${EXEC}`,
              kind: 'response',
              parts: [
                {
                  part_kind: 'tool-call',
                  tool_name: 'skills',
                  tool_id: 'r-skill',
                  tool_args: { skill_name: 'maritime-forensics' },
                  timestamp: nowIso(),
                },
                {
                  part_kind: 'tool-return',
                  tool_name: 'skills',
                  tool_id: 'r-skill',
                  result: REFUSAL,
                  timestamp: nowIso(),
                },
                { part_kind: 'text', content: 'REFUSAL-566: no such skill.', timestamp: nowIso() },
              ],
              timestamp: nowIso(),
              status: 'complete',
            },
          ],
        }),
      });
    });

    await mockExecution(page, {
      executionId: EXEC,
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          {
            type: 'tool_call',
            tool_id: 'r-skill',
            tool_name: 'skills',
            tool_args: { skill_name: 'maritime-forensics' },
          },
          {
            type: 'tool_return',
            tool_id: 'r-skill',
            tool_name: 'skills',
            result: REFUSAL,
          },
          { type: 'content', content: 'REFUSAL-566: no such skill.' },
        ]),
    });

    workspaceId = await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });
    const input = await openChatInput(page, 'chat');
    await input.fill('Load a missing skill e2e-566');
    await input.press('Enter');

    const chat = page.locator('[data-viewport-id="chat"]');

    // The refusal is prose, not an error shape, so the generic classifier reads
    // it as a success. It must not say "Loaded".
    await expect(
      chat.getByText('No maritime-forensics skill available').first(),
      'a refused activation must not read as a load',
    ).toBeVisible({ timeout: 30_000 });
    await expect(chat.getByText(/^Loaded/)).toHaveCount(0);

    // And it is surfaced as a failure without being expanded.
    await expect(chat.getByText('1 failed').first()).toBeVisible();

    await expectNoHorizontalOverflow(page);
  });
});
