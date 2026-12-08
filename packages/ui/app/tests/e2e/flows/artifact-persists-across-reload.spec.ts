import { test, expect } from '@playwright/test';
import {
  cleanupWorkspace,
  EnterWorkspaceError,
  latestAssistantMessageId,
  messagesAreMonotonic,
  openChatInput,
  openWorkspace,
  snapshotMessageCount,
  viewportsPresent,
  waitForAssistantAnswer,
} from './_invariants';
import * as narrate from './_narrate';

/**
 * UX flow: an agent-created artifact appears live AND survives a page reload.
 *
 * The reported bug class: the artifact viewer only knew about artifacts it
 * saw on the live SSE stream — after a refresh it claimed there were none,
 * even though the artifact was durably stored (visible in the data explorer).
 *
 * Two fixes under test, both directions of the seam:
 *   1. LIVE: the agent authors the artifact and persists it via
 *      artifacts.write (SaveArtifact); its compact tool_return is
 *      mapped to an artifact stub client-side and the artifacts viewport
 *      auto-opens (maybeSurfaceArtifactFromToolReturn).
 *   2. RELOAD: fetchMessages replays persisted tool_return parts through the
 *      same handler (replayPersistedEvents), and workspace-load hydration
 *      lists persisted artifacts from xylem — so the viewer must show the
 *      artifact after a hard refresh, not "no artifacts".
 *
 * Also asserts the D1 durability ordering: reloading right after stream end
 * must not lose the just-completed exchange (persist-before-emit).
 */

// The agent authors the artifact itself and persists it via
// artifacts.write (the roots-platform-artifacts SaveArtifact tool) — grounded in
// a dataset it drew from. Have it produce a tiny dataset first, then build the
// report from it. Phrased in plain language (not a raw tool name): the agent
// picks the tool, per the artifact-authoring skill.
const ASK_ARTIFACT =
  'First create a tiny dataset: run a SQL query like ' +
  "SELECT 'alpha' AS name, 1 AS value UNION ALL SELECT 'beta', 2 " +
  'and save the result to the workspace. Then write a very short markdown ' +
  'report titled "E2E Smoke Report" summarizing that dataset in one or two ' +
  'sentences, and save it as an artifact.';

test.describe('Flow: artifact appears live and persists across reload', () => {
  // No retries for this one flow. It drives a full live-agent turn (compute a
  // dataset, author a report, persist it) that legitimately runs several
  // minutes; with the suite-wide retries: 2 a single slow run could consume
  // ~3× its timeout and blow the 15-minute job budget — starving every other
  // spec (exactly what happened). One attempt keeps this heavy live-LLM journey
  // bounded; a genuine regression still fails it. Determinism for the flow is
  // in the assertions (grounded artifact + reload persistence), not in retrying
  // a nondeterministic LLM turn.
  test.describe.configure({ retries: 0 });

  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted (shared-cluster hygiene, #587/#638).
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('agent-created artifact shows in the viewer before and after refresh', async ({
    page,
  }, testInfo) => {
    // One live-agent turn: the agent computes a dataset, authors the report,
    // and persists it — a multi-step turn that can take minutes. Give it room.
    test.setTimeout(420_000);

    narrate.describeFlow(
      'Artifact persists across reload',
      'Open a workspace and start a new chat',
      `Ask the agent to create a small artifact: "${ASK_ARTIFACT}"`,
      'The artifacts viewport opens live with the artifact listed',
      'Reload the page — the artifact must still be listed (not "no artifacts")',
      'The chat transcript must also survive the reload intact',
    );

    const consoleErrors: string[] = [];
    page.on('console', (m) => m.type() === 'error' && consoleErrors.push(m.text()));
    page.on('pageerror', (e) => consoleErrors.push(`PAGE ERROR: ${e.message}`));

    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // --- Step 1: workspace + fresh chat --------------------------------------
    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (e) {
      // Capture the workspace we DID mint so afterEach still archives it.
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15000 });
    await viewportsPresent(page, ['chat']);

    const chat = page.locator('[data-viewport-id="chat"]');
    const input = await openChatInput(page, 'chat');
    const messagesBefore = await snapshotMessageCount(chat);

    // --- Step 2: ask for an artifact ------------------------------------------
    const assistantBeforeAsk = await latestAssistantMessageId(page);
    await input.fill(ASK_ARTIFACT);
    await input.press('Enter');

    await expect
      .poll(async () => chat.locator('[data-message-id]').count(), {
        timeout: 120_000,
        message: 'agent never produced a message',
      })
      .toBeGreaterThan(messagesBefore);

    // --- Step 3: artifact surfaces LIVE ---------------------------------------
    // The artifacts viewport auto-opens when the SaveArtifact tool return
    // lands, and the artifact is listed. The agent's authoring turn can take
    // minutes, so poll on the viewport appearing.
    const artifactsViewport = page.locator('[data-viewport-type="artifacts"]');
    await expect(
      artifactsViewport,
      'artifacts viewport should auto-open when the artifact is created',
    ).toBeVisible({ timeout: 300_000 });

    const answer = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: assistantBeforeAsk,
    });
    narrate.turn(1, ASK_ARTIFACT, answer);

    // At least one artifact entry rendered inside the viewport (list or
    // detail title). Match on the requested title to avoid green-but-anemic.
    await expect(
      artifactsViewport.getByText(/E2E Smoke Report/i).first(),
      'the created artifact should be listed live in the viewer',
    ).toBeVisible({ timeout: 60_000 });

    const messagesAfterTurn = await snapshotMessageCount(chat);

    // --- Step 4: reload — artifact AND transcript persist ---------------------
    // Reload promptly after stream end: this also exercises the
    // persist-before-emit ordering (the exchange must already be durable).
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 30000 });

    // Transcript intact — the "message vanished on refresh" class.
    await messagesAreMonotonic(
      page.locator('[data-viewport-id="chat"]'),
      messagesAfterTurn,
    );

    // Artifact viewer still knows the artifact. Depending on the persisted
    // layout the artifacts viewport may or may not be open after reload; if
    // absent, that is itself a failure since the layout (with the auto-opened
    // viewport) was saved before reload.
    const artifactsAfterReload = page.locator('[data-viewport-type="artifacts"]');
    await expect(
      artifactsAfterReload,
      'artifacts viewport should be restored from the persisted layout',
    ).toBeVisible({ timeout: 30000 });
    await expect(
      artifactsAfterReload.getByText(/E2E Smoke Report/i).first(),
      'after reload the artifact must still be listed — not "no artifacts"',
    ).toBeVisible({ timeout: 60_000 });

    await testInfo.attach('diagnostics', {
      body: JSON.stringify({ consoleErrors }, null, 2),
      contentType: 'application/json',
    });
  });
});
