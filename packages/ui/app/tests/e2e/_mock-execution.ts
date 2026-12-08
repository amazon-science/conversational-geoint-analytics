import type { Page } from '@playwright/test';

/**
 * Deterministic fake-execution harness.
 *
 * Intercepts POST /entmoot/api/v1/executions and the follow-up SSE
 * GET /executions/{id}/events, so a spec can drive the REAL client pipeline
 * (submit → stream → handleStreamingEvent) with a scripted event sequence —
 * no Bedrock, no model latency, no flakiness. The chat session itself is
 * still created for real, so the UI flow (chat creation, optimistic message,
 * store wiring) is genuine; only the agent's event stream is scripted.
 *
 * Events are built lazily via a callback receiving the submission's
 * session_id (chat_id) so response_start/response_end can carry the real
 * chat id, which the message handlers validate.
 */

export interface MockExecutionOptions {
  executionId?: string;
  /** Build the scripted SSE events once the submission (with chat id) is seen. */
  buildEvents: (ctx: {
    chatId: string;
    executionId: string;
    responseId: string;
    requestId: string;
  }) => Array<Record<string, unknown>>;
}

export async function mockExecution(
  page: Page,
  options: MockExecutionOptions,
): Promise<void> {
  const executionId = options.executionId ?? `e2e-mock-${Date.now()}`;
  const responseId = `resp-${executionId}`;
  const requestId = `req-${executionId}`;

  let chatId: string | null = null;

  await page.route('**/entmoot/api/v1/executions', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const body = route.request().postDataJSON() as {
      params?: { session_id?: string };
    };
    chatId = body?.params?.session_id ?? null;
    await route.fulfill({
      status: 202,
      contentType: 'application/json',
      body: JSON.stringify({
        execution_id: executionId,
        status: 'queued',
        events_url: `/entmoot/api/v1/executions/${executionId}/events`,
      }),
    });
  });

  await page.route(
    `**/entmoot/api/v1/executions/${executionId}/events*`,
    async (route) => {
      const events = options.buildEvents({
        chatId: chatId ?? 'unknown-chat',
        executionId,
        responseId,
        requestId,
      });
      const sse = events
        .map(
          (e, i) =>
            `event: message\ndata: ${JSON.stringify({ sequence: i + 1, ...e })}\n\n`,
        )
        .join('');
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse,
      });
    },
  );

  // The stream loop may double-check liveness; report the mock as completed.
  await page.route(
    `**/entmoot/api/v1/executions/${executionId}/status`,
    (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ execution_id: executionId, status: 'completed' }),
      }),
  );
}

/** Standard bracketing events around a scripted middle. */
export function bracketEvents(
  ctx: { chatId: string; responseId: string; requestId: string },
  middle: Array<Record<string, unknown>>,
): Array<Record<string, unknown>> {
  return [
    {
      type: 'response_start',
      response_id: ctx.responseId,
      request_id: ctx.requestId,
      chat_id: ctx.chatId,
      task: 'chat',
      model_id: 'e2e-mock-model',
    },
    ...middle.map((e) => ({ response_id: ctx.responseId, ...e })),
    {
      type: 'response_end',
      response_id: ctx.responseId,
      chat_id: ctx.chatId,
      status: 'completed',
      metadata: {},
    },
  ];
}
