/**
 * Optimistic user-message lifecycle.
 *
 * The typed message must appear at send time (status "sending"), be swapped
 * for the server-assigned request message at response_start with no leftover
 * temp entries, and survive as a visible error state when the submit fails —
 * never silently vanish.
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

import { MessageState } from '@/lib/store/message/message-types';

let startMessageGeneration: any;
let onResponseStartEvent: any;

beforeAll(async () => {
  const core = await import('@/lib/store/message/message-core');
  const handlers = await import('@/lib/store/message/message-handlers');
  startMessageGeneration = core.startMessageGeneration;
  onResponseStartEvent = handlers.onResponseStartEvent;
});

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
    activeGenerations: new Set(),
    activeGenerationChats: {},
    lastEventSequence: {},
    researchProgress: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { bufferedEvents: 0 },
    error: null,
    ...initial,
  };
  const get = () => state as MessageState;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

describe('optimistic user message', () => {
  it('renders the message at send time with sending status', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: {
        // Never resolves — we only inspect the pre-submit state.
        submitExecution: jest.fn(() => new Promise(() => {})),
      },
    };

    startMessageGeneration(client, get, set, 'chat-1', 'hello world', null);
    // Give the sync portion a tick to run set().
    await new Promise((r) => setTimeout(r, 0));

    const s = state();
    const optimisticId = s.pendingOptimisticId;
    expect(optimisticId).toMatch(/^pending-/);
    expect(s.messages[optimisticId]).toMatchObject({
      kind: 'request',
      status: 'sending',
      chat_id: 'chat-1',
    });
    expect(s.messages[optimisticId].parts[0].content).toBe('hello world');
    expect(s.messagesByChat['chat-1']).toContain(optimisticId);
    expect(s.activeMessagePath['chat-1']).toContain(optimisticId);
  });

  it('swaps the temp message for server ids at response_start', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: { submitExecution: jest.fn(() => new Promise(() => {})) },
    };

    startMessageGeneration(client, get, set, 'chat-1', 'hello', null);
    await new Promise((r) => setTimeout(r, 0));
    const optimisticId = state().pendingOptimisticId;
    expect(optimisticId).toBeTruthy();

    onResponseStartEvent(get, set, {
      type: 'response_start',
      response_id: 'resp-real',
      request_id: 'req-real',
      chat_id: 'chat-1',
      sequence: 1,
    });

    const s = state();
    // Temp message fully gone, server pair present, path clean.
    expect(s.messages[optimisticId]).toBeUndefined();
    expect(s.messages['req-real']).toMatchObject({ kind: 'request' });
    expect(s.messages['req-real'].parts[0].content).toBe('hello');
    expect(s.messages['resp-real']).toMatchObject({ kind: 'response' });
    expect(s.messagesByChat['chat-1']).not.toContain(optimisticId);
    expect(s.activeMessagePath['chat-1']).toEqual(['req-real', 'resp-real']);
    expect(s.pendingOptimisticId).toBeNull();
  });

  it('swaps correctly on a follow-up turn (parent in path)', async () => {
    const { get, set, state } = makeStore({
      messages: {
        'req-old': { message_id: 'req-old', chat_id: 'chat-1', kind: 'request', parts: [], parent_id: null, timestamp: '', status: 'complete' },
        'resp-old': { message_id: 'resp-old', chat_id: 'chat-1', kind: 'response', parts: [], parent_id: 'req-old', timestamp: '', status: 'complete' },
      } as any,
      messagesByChat: { 'chat-1': ['req-old', 'resp-old'] },
      activeMessagePath: { 'chat-1': ['req-old', 'resp-old'] },
    });
    const client: any = {
      entmoot: { submitExecution: jest.fn(() => new Promise(() => {})) },
    };

    startMessageGeneration(client, get, set, 'chat-1', 'follow up', 'resp-old');
    await new Promise((r) => setTimeout(r, 0));
    const optimisticId = state().pendingOptimisticId;
    expect(state().activeMessagePath['chat-1']).toEqual([
      'req-old',
      'resp-old',
      optimisticId,
    ]);

    onResponseStartEvent(get, set, {
      type: 'response_start',
      response_id: 'resp-new',
      request_id: 'req-new',
      chat_id: 'chat-1',
      sequence: 1,
    });

    const s = state();
    expect(s.messages[optimisticId]).toBeUndefined();
    // Parent chain preserved: history + new pair, no temp id anywhere.
    expect(s.activeMessagePath['chat-1']).toEqual([
      'req-old',
      'resp-old',
      'req-new',
      'resp-new',
    ]);
    expect(s.messagesByChat['chat-1']).toEqual([
      'req-old',
      'resp-old',
      'req-new',
      'resp-new',
    ]);
  });

  it('still sends in an insecure context (no crypto.randomUUID)', async () => {
    // Review/CI envs serve the app over plain HTTP on an ELB hostname — an
    // insecure context where crypto.randomUUID is undefined. Generating the
    // optimistic id must not throw there, or the message (and the whole
    // agent turn) is silently lost before submitExecution is ever called.
    const original = globalThis.crypto.randomUUID;
    // @ts-expect-error — simulating an insecure browsing context
    delete globalThis.crypto.randomUUID;
    try {
      const { get, set, state } = makeStore();
      const submitExecution = jest.fn(() => new Promise(() => {}));
      const client: any = { entmoot: { submitExecution } };

      startMessageGeneration(client, get, set, 'chat-1', 'hello insecure', null);
      await new Promise((r) => setTimeout(r, 0));

      const s = state();
      const optimisticId = s.pendingOptimisticId;
      expect(optimisticId).toMatch(/^pending-/);
      expect(s.messages[optimisticId].parts[0].content).toBe('hello insecure');
      expect(submitExecution).toHaveBeenCalled();
    } finally {
      globalThis.crypto.randomUUID = original;
    }
  });

  it('marks the temp message as errored when submit fails', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockRejectedValue(new Error('network down')),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-1', 'doomed', null);

    const s = state();
    const optimisticEntries = Object.values(s.messages).filter((m: any) =>
      m.message_id.startsWith('pending-'),
    );
    // Message still visible, in error state — not silently vanished.
    expect(optimisticEntries).toHaveLength(1);
    expect((optimisticEntries[0] as any).status).toBe('error');
    expect(s.error).toBe('network down');
    expect(s.isStreaming).toBe(false);
    expect(s.pendingOptimisticId).toBeNull();
  });
});
