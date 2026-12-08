/**
 * Store-owned queued submission lifecycle (#491).
 *
 * One full queued follow-up submission per chat, released exclusively by the
 * followed execution's terminal response_end — never a component isStreaming
 * transition. Covers:
 *
 * - every state transition (queued → sending → removed on acceptance;
 *   queued → editing; sending → failed on pre-acceptance failure;
 *   failed → editing);
 * - attachment references (uploaded pointers) surviving queueing and being
 *   dispatched verbatim;
 * - second-enqueue rejection (never silently replaces);
 * - duplicate terminal events releasing exactly once;
 * - editing racing an automatic release (editing never auto-sends);
 * - release only for the matching execution (or an unbound race item);
 * - all three terminal statuses (completed/failed/cancelled) releasing;
 * - submit-race binding of followsExecutionId at acceptance;
 * - reconcile-after-enqueue releasing an item whose followed execution
 *   terminated while attachments were uploading.
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));
jest.mock('@/lib/store/settings-slice', () => ({
  useSettingsStore: {
    getState: () => ({ selectedAgentId: 'chat' }),
  },
}));

import type { MessageState, QueuedSubmission } from '@/lib/store/message/message-types';
import type { MessagePart } from '@/lib/types';
import {
  enqueueQueuedSubmission,
  updateQueuedSubmissionStatus,
  releaseQueuedSubmission,
  dequeueQueuedSubmission,
  reconcileQueuedSubmission,
} from '@/lib/store/message/queued-submission';
import { onResponseEndEvent } from '@/lib/store/message/message-handlers';
import {
  setStreamControl,
  clearStreamState,
} from '@/lib/store/message/sse-abort';

const flush = () => new Promise((r) => setTimeout(r, 0));

function makeStore(initial: Partial<MessageState> = {}) {
  let state: any = {
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    chats: [],
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
    pendingOptimisticId: null,
    pendingRegenerateRequestId: null,
    activeGenerations: new Set<string>(),
    activeGenerationChats: {},
    lastEventSequence: {},
    researchProgress: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { totalEvents: 0, bufferedEvents: 0, immediateEvents: 0 },
    eventTimeline: {},
    messageStatus: {},
    messageMetadata: {},
    usageStats: {},
    chatDocuments: {},
    chatCitations: {},
    chatMetadata: {},
    notifications: [],
    queuedSubmissions: {},
    error: null,
    ...initial,
  };
  const get = () => state as MessageState;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  state.updateMessageStatus = (id: string, status: string) => {
    if (state.messages[id]) {
      state.messages = {
        ...state.messages,
        [id]: { ...state.messages[id], status },
      };
    }
  };
  return { get, set, state: () => state };
}

const textParts = (content: string): MessagePart[] =>
  [{ part_kind: 'text', content } as unknown as MessagePart];

const queuedItem = (
  overrides: Partial<QueuedSubmission> = {},
): QueuedSubmission => ({
  parts: textParts('queued follow-up'),
  parentId: null,
  followsExecutionId: 'exec-1',
  status: 'queued',
  ...overrides,
});

/** A client whose submitExecution resolves with a fresh execution id and
 *  whose SSE stream ends immediately (no events). */
function makeClient(execId = 'exec-next') {
  return {
    entmoot: {
      submitExecution: jest.fn().mockResolvedValue({ execution_id: execId }),
      streamExecutionEvents: jest.fn(() => (async function* () {})()),
      getExecutionStatus: jest
        .fn()
        .mockResolvedValue({ status: 'completed' }),
      resumeExecutionEvents: jest.fn().mockResolvedValue([]),
    },
  } as any;
}

/** Registers a terminal-phase stream control carrying the client so release
 *  can resolve a client without an explicit argument. */
function registerControl(
  chatId: string,
  client: any,
  executionId = 'exec-1',
  phase: 'streaming' | 'terminal' = 'terminal',
) {
  setStreamControl(chatId, {
    client,
    abortController: new AbortController(),
    executionId,
    phase,
  });
}

beforeEach(() => {
  clearStreamState();
});

// ---------------------------------------------------------------------------
// enqueue
// ---------------------------------------------------------------------------

describe('enqueueQueuedSubmission', () => {
  it('stores the item and returns true', () => {
    const { get, set, state } = makeStore();
    const ok = enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());
    expect(ok).toBe(true);
    expect(state().queuedSubmissions['chat-1']).toMatchObject({
      status: 'queued',
      followsExecutionId: 'exec-1',
    });
  });

  it('rejects a second enqueue over a queued item and keeps the first', () => {
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());
    const ok = enqueueQueuedSubmission(
      get,
      set,
      'chat-1',
      queuedItem({ parts: textParts('usurper') }),
    );
    expect(ok).toBe(false);
    expect(state().queuedSubmissions['chat-1'].parts[0].content).toBe(
      'queued follow-up',
    );
  });

  it('rejects a second enqueue over a sending item', () => {
    const { get, set } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem({ status: 'sending' }));
    expect(
      enqueueQueuedSubmission(get, set, 'chat-1', queuedItem()),
    ).toBe(false);
  });

  it('replaces an editing item (its parts are already in the composer)', () => {
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem({ status: 'editing' }));
    const ok = enqueueQueuedSubmission(
      get,
      set,
      'chat-1',
      queuedItem({ parts: textParts('edited') }),
    );
    expect(ok).toBe(true);
    expect(state().queuedSubmissions['chat-1'].parts[0].content).toBe('edited');
  });

  it('preserves attachment references (uploaded pointers) verbatim', () => {
    const { get, set, state } = makeStore();
    const parts = [
      {
        part_kind: 'image',
        file_id: 'file-img',
        pointer: 'file-img',
        mime_type: 'image/png',
        metadata: { filename: 'shot.png' },
      },
      {
        part_kind: 'document',
        file_id: 'file-doc',
        pointer: 'file-doc',
        mime_type: 'application/pdf',
        title: 'report.pdf',
      },
      { part_kind: 'text', content: 'see attached' },
    ] as unknown as MessagePart[];

    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem({ parts }));
    expect(state().queuedSubmissions['chat-1'].parts).toEqual(parts);
  });
});

// ---------------------------------------------------------------------------
// status transitions and dequeue
// ---------------------------------------------------------------------------

describe('updateQueuedSubmissionStatus / dequeueQueuedSubmission', () => {
  it('patches status and error; no-op when absent', () => {
    const { get, set, state } = makeStore();
    updateQueuedSubmissionStatus(get, set, 'chat-1', 'failed', 'x'); // absent
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();

    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());
    updateQueuedSubmissionStatus(get, set, 'chat-1', 'editing');
    expect(state().queuedSubmissions['chat-1'].status).toBe('editing');

    updateQueuedSubmissionStatus(get, set, 'chat-1', 'failed', 'boom');
    expect(state().queuedSubmissions['chat-1']).toMatchObject({
      status: 'failed',
      error: 'boom',
    });
  });

  it('dequeue removes only the target chat item', () => {
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());
    enqueueQueuedSubmission(get, set, 'chat-2', queuedItem());
    dequeueQueuedSubmission(get, set, 'chat-1');
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
    expect(state().queuedSubmissions['chat-2']).toBeDefined();
  });
});

// ---------------------------------------------------------------------------
// release
// ---------------------------------------------------------------------------

describe('releaseQueuedSubmission', () => {
  it('dispatches a queued item through the normal submission path and clears it at acceptance', async () => {
    const client = makeClient('exec-2');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    // Cleared at the acceptance point (execution id returned), not left in
    // sending forever.
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('dispatches attachment reference parts verbatim', async () => {
    const client = makeClient('exec-2');
    const { get, set } = makeStore();
    const parts = [
      {
        part_kind: 'image',
        file_id: 'f-1',
        pointer: 'f-1',
        mime_type: 'image/png',
      },
      { part_kind: 'text', content: 'with attachment' },
    ] as unknown as MessagePart[];
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem({ parts }));

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);

    // The optimistic request message carries the exact queued parts.
    const state = get() as any;
    const optimistic = Object.values(state.messages).find(
      (m: any) => m.kind === 'request',
    ) as any;
    expect(optimistic.parts).toEqual(parts);
  });

  it('does not release for a non-matching execution id', async () => {
    const client = makeClient();
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-other', client);

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('queued');
  });

  it('releases an unbound item (null followsExecutionId) from any terminal event', async () => {
    const client = makeClient();
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(
      get,
      set,
      'chat-1',
      queuedItem({ followsExecutionId: null }),
    );

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-whatever', client);

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('never auto-releases an editing item (editing cannot race release)', async () => {
    const client = makeClient();
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem({ status: 'editing' }));

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('editing');
  });

  it('releases exactly once for duplicate/concurrent terminal events', async () => {
    // submitExecution resolves on a later tick so the two release calls
    // overlap: the second must be rejected by the synchronous claim.
    const client = makeClient('exec-2');
    let resolveSubmit!: (v: any) => void;
    client.entmoot.submitExecution = jest.fn(
      () => new Promise((r) => (resolveSubmit = r)),
    );
    const { get, set } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    const p1 = releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);
    const p2 = releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);
    resolveSubmit({ execution_id: 'exec-2' });
    await Promise.all([p1, p2]);
    await flush();

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
  });

  it('retains the item as failed for retry on pre-acceptance failure', async () => {
    const client = makeClient();
    client.entmoot.submitExecution = jest
      .fn()
      .mockRejectedValue(new Error('503 from entmoot'));
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);

    const item = state().queuedSubmissions['chat-1'];
    expect(item.status).toBe('failed');
    expect(item.parts[0].content).toBe('queued follow-up');
    // A later terminal event must not re-dispatch a failed item.
    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);
    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
  });

  it('fails the item when no client is resolvable', async () => {
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1');

    expect(state().queuedSubmissions['chat-1'].status).toBe('failed');
  });

  it('resolves the client from the retained stream control', async () => {
    const client = makeClient('exec-2');
    registerControl('chat-1', client, 'exec-1', 'terminal');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1');

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('threads after the freshest response leaf on the active path', async () => {
    const client = makeClient('exec-2');
    const { get, set } = makeStore({
      messages: {
        'resp-new': {
          message_id: 'resp-new',
          chat_id: 'chat-1',
          parent_id: 'req-1',
          kind: 'response',
          parts: [{ part_kind: 'text', content: 'answer', timestamp: 't' }],
          timestamp: 't',
          status: 'complete',
        },
      } as any,
      activeMessagePath: { 'chat-1': ['req-1', 'resp-new'] },
    });
    enqueueQueuedSubmission(
      get,
      set,
      'chat-1',
      queuedItem({ parentId: 'resp-stale' }),
    );

    await releaseQueuedSubmission(get, set, 'chat-1', 'exec-1', client);

    const submission = client.entmoot.submitExecution.mock.calls[0][0];
    expect(submission.params.parent_message_id).toBe('resp-new');
  });
});

// ---------------------------------------------------------------------------
// terminal-event wiring (onResponseEndEvent)
// ---------------------------------------------------------------------------

describe('onResponseEndEvent → queued release', () => {
  const endEvent = (status: string, responseId = 'exec-1') =>
    ({
      type: 'response_end',
      response_id: responseId,
      chat_id: 'chat-1',
      status,
      metadata: {},
      timestamp: `t-${status}-${Math.random()}`,
    }) as any;

  it.each(['completed', 'failed', 'cancelled'])(
    'releases the queued item on terminal status %s',
    async (status) => {
      const client = makeClient('exec-2');
      registerControl('chat-1', client, 'exec-1', 'streaming');
      const { get, set, state } = makeStore();
      enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

      onResponseEndEvent(get, set, endEvent(status));
      await flush();

      expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
      expect(state().queuedSubmissions['chat-1']).toBeUndefined();
    },
  );

  it('duplicate terminal events release exactly once', async () => {
    const client = makeClient('exec-2');
    registerControl('chat-1', client, 'exec-1', 'streaming');
    const { get, set } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    onResponseEndEvent(get, set, endEvent('completed'));
    onResponseEndEvent(get, set, endEvent('completed'));
    await flush();

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
  });

  it('a different execution\'s terminal event does not release a bound item', async () => {
    const client = makeClient();
    registerControl('chat-1', client, 'exec-other', 'streaming');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem()); // follows exec-1

    onResponseEndEvent(get, set, endEvent('completed', 'exec-other'));
    await flush();

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('queued');
  });

  it('an item flipped to editing before the terminal event is not released', async () => {
    const client = makeClient();
    registerControl('chat-1', client, 'exec-1', 'streaming');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());
    // User clicks the badge just before response_end lands.
    updateQueuedSubmissionStatus(get, set, 'chat-1', 'editing');

    onResponseEndEvent(get, set, endEvent('completed'));
    await flush();

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('editing');
  });
});

// ---------------------------------------------------------------------------
// reconcile after enqueue (stranding guard)
// ---------------------------------------------------------------------------

describe('reconcileQueuedSubmission', () => {
  it('releases an item whose followed execution terminated during upload', async () => {
    const client = makeClient('exec-2');
    // Terminal control retained by the finishing stream loop.
    registerControl('chat-1', client, 'exec-1', 'terminal');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    reconcileQueuedSubmission(get, set, 'chat-1', client);
    await flush();

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('releases when no control and no active generation remain (control already cleared)', async () => {
    const client = makeClient('exec-2');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    reconcileQueuedSubmission(get, set, 'chat-1', client);
    await flush();

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    expect(state().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('does nothing while the followed execution is still streaming', async () => {
    const client = makeClient();
    registerControl('chat-1', client, 'exec-1', 'streaming');
    const { get, set, state } = makeStore();
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    reconcileQueuedSubmission(get, set, 'chat-1', client);
    await flush();

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('queued');
  });

  it('does nothing while an active generation is still tracked for the chat', async () => {
    const client = makeClient();
    const { get, set, state } = makeStore({
      activeGenerationChats: { 'resp-live': 'chat-1' },
    });
    enqueueQueuedSubmission(get, set, 'chat-1', queuedItem());

    reconcileQueuedSubmission(get, set, 'chat-1', client);
    await flush();

    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(state().queuedSubmissions['chat-1'].status).toBe('queued');
  });
});

// ---------------------------------------------------------------------------
// submit-race binding (message-core acceptance)
// ---------------------------------------------------------------------------

describe('followsExecutionId binding at acceptance', () => {
  it('binds an unbound queued item to the real execution id when submission returns', async () => {
    const client = makeClient('exec-real');
    // Keep the SSE stream open so we can inspect mid-flight state.
    client.entmoot.streamExecutionEvents = jest.fn(
      () =>
        (async function* () {
          await new Promise(() => {});
        })(),
    );
    const { get, set, state } = makeStore();
    // User queued during the submit race — item exists, unbound.
    enqueueQueuedSubmission(
      get,
      set,
      'chat-1',
      queuedItem({ followsExecutionId: null }),
    );

    const { startMessageGeneration } = await import(
      '@/lib/store/message/message-core'
    );
    // Fire the submission; don't await (stream never ends).
    void startMessageGeneration(client, get, set, 'chat-1', 'hi', null);
    await flush();

    expect(state().queuedSubmissions['chat-1'].followsExecutionId).toBe(
      'exec-real',
    );
    expect(state().queuedSubmissions['chat-1'].status).toBe('queued');
  });

  it('exposes the acceptance point via onAccepted', async () => {
    const client = makeClient('exec-real');
    client.entmoot.streamExecutionEvents = jest.fn(
      () => (async function* () {})(),
    );
    const { get, set } = makeStore();
    const onAccepted = jest.fn();

    const { startMessageGeneration } = await import(
      '@/lib/store/message/message-core'
    );
    await startMessageGeneration(client, get, set, 'chat-1', 'hi', null, {
      onAccepted,
    });

    expect(onAccepted).toHaveBeenCalledWith('exec-real');
  });
});
