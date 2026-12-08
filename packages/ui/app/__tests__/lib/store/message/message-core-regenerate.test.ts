/**
 * Regenerate-from-existing-request (#614) — UI submission path.
 *
 * startMessageGeneration with { regenerateRequestId }:
 *  - submits regenerate_request_id on the agent params;
 *  - creates NO optimistic `pending-*` request message (the original request
 *    is already rendered);
 *  - tracks the pending regenerate separately in
 *    state.pendingRegenerateRequestId (local click guard), releasing it once
 *    the submission is accepted or fails;
 *  - onResponseStartEvent keeps the existing request message intact (no
 *    duplicate in messages/messagesByChat/activeMessagePath) and parents the
 *    new response to it (assistant sibling).
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));
jest.mock('@/lib/store/settings-slice', () => ({
  useSettingsStore: {
    getState: () => ({ selectedAgentId: 'chat' }),
  },
}));

import type { MessageState } from '@/lib/store/message/message-types';

let core: typeof import('@/lib/store/message/message-core');
let handlers: typeof import('@/lib/store/message/message-handlers');

beforeAll(async () => {
  core = await import('@/lib/store/message/message-core');
  handlers = await import('@/lib/store/message/message-handlers');
});

function makeStore(initial: Partial<Record<string, unknown>> = {}) {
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
    activeGenerations: new Set(),
    activeGenerationChats: {},
    lastEventSequence: {},
    researchProgress: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { bufferedEvents: 0 },
    eventTimeline: {},
    messageMetadata: {},
    notifications: [],
    error: null,
    isMessageResearching: () => false,
    getResearchPhase: () => null,
    ...initial,
  };
  const get = () => state as MessageState;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

const frame = (data: any) => ({ event: data.type, data });

// Existing conversation: request 'req-1' (child of root response 'root-r')
// already has response 'resp-old'.
function existingTree() {
  return {
    'req-1': {
      message_id: 'req-1',
      chat_id: 'chat-1',
      parent_id: null,
      kind: 'request',
      parts: [
        { part_kind: 'text', content: 'original question', timestamp: 't0' },
      ],
      timestamp: '2026-01-01T00:00:01Z',
      status: 'complete',
    },
    'resp-old': {
      message_id: 'resp-old',
      chat_id: 'chat-1',
      parent_id: 'req-1',
      kind: 'response',
      parts: [{ part_kind: 'text', content: 'old answer', timestamp: 't1' }],
      timestamp: '2026-01-01T00:00:02Z',
      status: 'complete',
    },
  };
}

let debugSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;
let logSpy: jest.SpyInstance;

beforeEach(() => {
  debugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {});
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  window.localStorage.clear();
});

afterEach(() => {
  debugSpy.mockRestore();
  warnSpy.mockRestore();
  errorSpy.mockRestore();
  logSpy.mockRestore();
});

describe('startMessageGeneration (regenerate mode)', () => {
  it('submits regenerate_request_id and skips the optimistic request', async () => {
    const { get, set, state } = makeStore({
      messages: existingTree(),
      messagesByChat: { 'chat-1': ['req-1', 'resp-old'] },
      activeMessagePath: { 'chat-1': ['req-1', 'resp-old'] },
    });
    const submissions: any[] = [];
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async (sub: any) => {
          submissions.push(sub);
          // While the submission is in flight the click guard is held and
          // NO optimistic request message exists.
          const s: any = get();
          expect(s.pendingRegenerateRequestId).toBe('req-1');
          expect(s.pendingOptimisticId).toBeNull();
          expect(
            Object.keys(s.messages).filter((id) => id.startsWith('pending-')),
          ).toEqual([]);
          return { execution_id: 'exec-regen' };
        }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: 'exec-regen',
              sequence: 5,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(
      client,
      get,
      set,
      'chat-1',
      'original question',
      null,
      { regenerateRequestId: 'req-1' },
    );

    expect(submissions[0].params).toMatchObject({
      type: 'agent',
      session_id: 'chat-1',
      regenerate_request_id: 'req-1',
    });
    // Guard released after the submission was accepted.
    expect(state().pendingRegenerateRequestId).toBeNull();
    // The existing request/response pair is untouched.
    expect(state().messages['req-1'].parts[0].content).toBe(
      'original question',
    );
    expect(state().messages['resp-old']).toBeDefined();
  });

  it('releases the click guard when the submission fails', async () => {
    const { get, set, state } = makeStore({ messages: existingTree() });
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => {
          throw new Error('submit failed');
        }),
      },
    };

    await core.startMessageGeneration(
      client,
      get,
      set,
      'chat-1',
      'original question',
      null,
      { regenerateRequestId: 'req-1' },
    );

    const s = state();
    expect(s.pendingRegenerateRequestId).toBeNull();
    expect(s.error).toBe('submit failed');
    // No orphaned optimistic message was created or errored.
    expect(
      Object.keys(s.messages).filter((id) => id.startsWith('pending-')),
    ).toEqual([]);
  });

  it('normal (non-regenerate) turns still create the optimistic request', async () => {
    const { get, set } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async (sub: any) => {
          const s: any = get();
          expect(s.pendingOptimisticId).toMatch(/^pending-/);
          expect(s.pendingRegenerateRequestId).toBeNull();
          expect(sub.params.regenerate_request_id).toBeUndefined();
          return { execution_id: 'exec-n' };
        }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: 'exec-n',
              sequence: 2,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(client, get, set, 'chat-1', 'hi', null);

    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
  });
});

describe('onResponseStartEvent (regenerate: reused request id)', () => {
  it('keeps the existing request message and parents the sibling response to it', () => {
    const { get, set, state } = makeStore({
      messages: existingTree(),
      messagesByChat: { 'chat-1': ['req-1', 'resp-old'] },
      activeMessagePath: { 'chat-1': ['req-1', 'resp-old'] },
      // Regenerate pending state: no optimistic id, parent is the request's
      // own parent (grandparent of the response being regenerated).
      pendingChatId: 'chat-1',
      pendingContent: 'original question',
      pendingParentId: null,
      pendingOptimisticId: null,
    });

    handlers.onResponseStartEvent(get, set, {
      type: 'response_start',
      response_id: 'resp-new',
      request_id: 'req-1',
      chat_id: 'chat-1',
      timestamp: '2026-01-01T00:01:00Z',
      sequence: 1,
    } as any);

    const s = state();
    // The request keeps its original message object — not rebuilt/clobbered.
    expect(s.messages['req-1'].timestamp).toBe('2026-01-01T00:00:01Z');
    expect(s.messages['req-1'].status).toBe('complete');
    // New response is a sibling of resp-old under the same request.
    expect(s.messages['resp-new'].parent_id).toBe('req-1');
    expect(s.messages['resp-old'].parent_id).toBe('req-1');
    // No duplicate request id anywhere.
    const ids = s.messagesByChat['chat-1'];
    expect(ids.filter((id: string) => id === 'req-1')).toHaveLength(1);
    const path = s.activeMessagePath['chat-1'];
    expect(path.filter((id: string) => id === 'req-1')).toHaveLength(1);
    // Active path shows the new branch.
    expect(path).toContain('resp-new');
  });
});

describe('regenerateMessage (request content extraction, #614)', () => {
  it('joins all text parts, skipping leading file parts (attachment message)', async () => {
    // buildSubmissionParts puts image/document parts BEFORE the text one, so
    // parts[0] on a message sent with an attachment is a file part whose
    // .content is undefined. Regenerate must submit the TEXT, not parts[0].
    const store = makeStore({
      messages: {
        'req-att': {
          message_id: 'req-att',
          chat_id: 'chat-1',
          parent_id: null,
          kind: 'request',
          parts: [
            { part_kind: 'image', content: undefined, timestamp: 't0' },
            { part_kind: 'document', content: undefined, timestamp: 't0' },
            { part_kind: 'text', content: 'describe this chart', timestamp: 't0' },
          ],
          timestamp: '2026-01-01T00:00:01Z',
          status: 'complete',
        },
        'resp-att': {
          message_id: 'resp-att',
          chat_id: 'chat-1',
          parent_id: 'req-att',
          kind: 'response',
          parts: [{ part_kind: 'text', content: 'a chart', timestamp: 't1' }],
          timestamp: '2026-01-01T00:00:02Z',
          status: 'complete',
        },
      },
    });

    let submittedContent: unknown;
    const startGen = jest.fn(async (_chatId, content) => {
      submittedContent = content;
    });

    await core.regenerateMessage(
      store.get,
      store.set,
      startGen as any,
      'resp-att',
    );

    // The text part is submitted — NOT parts[0].content (undefined), which
    // would have produced empty text and a 422 on the server's comparison.
    expect(submittedContent).toBe('describe this chart');
    expect(startGen).toHaveBeenCalledTimes(1);
  });

  it('joins multiple text parts with newlines, mirroring the server', async () => {
    const store = makeStore({
      messages: {
        'req-multi': {
          message_id: 'req-multi',
          chat_id: 'chat-1',
          parent_id: null,
          kind: 'request',
          parts: [
            { part_kind: 'text', content: 'line one', timestamp: 't0' },
            { part_kind: 'text', content: 'line two', timestamp: 't0' },
          ],
          timestamp: '2026-01-01T00:00:01Z',
          status: 'complete',
        },
        'resp-multi': {
          message_id: 'resp-multi',
          chat_id: 'chat-1',
          parent_id: 'req-multi',
          kind: 'response',
          parts: [{ part_kind: 'text', content: 'ans', timestamp: 't1' }],
          timestamp: '2026-01-01T00:00:02Z',
          status: 'complete',
        },
      },
    });

    let submittedContent: unknown;
    const startGen = jest.fn(async (_chatId, content) => {
      submittedContent = content;
    });

    await core.regenerateMessage(
      store.get,
      store.set,
      startGen as any,
      'resp-multi',
    );

    expect(submittedContent).toBe('line one\nline two');
  });
});
