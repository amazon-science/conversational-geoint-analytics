/**
 * Behavioral contract of lib/store/message/message-slice.ts
 *
 * message-slice assembles the zustand message store. Derived from its exports
 * and MessageState (message-types.ts):
 *
 * Store lifecycle:
 * - The module registers exactly one store instance in storeRegistry; a
 *   subsequent import reuses a pre-registered instance instead of creating a
 *   new one.
 * - On window 'auth:logout' the store clears message state (messages,
 *   activeMessagePath, streaming flags) while retaining the chat list.
 *
 * Initial state:
 * - Empty maps for messages/messagesByChat/activeMessagePath/eventTimeline/
 *   researchProgress, empty notifications, default notificationPreferences,
 *   isStreaming false, chats [].
 *
 * Actions (observable through getState() after invocation):
 * - Chat: fetchChats populates chats from client.entmoot.getChats and clears
 *   isLoadingChats; fetchChat upserts a single chat; createChat prepends the
 *   created chat; updateChatTitle renames a chat after the API accepts;
 *   deleteChat removes the chat plus its messages/paths; startTitleAnimation
 *   stages a title in animatingTitles; completeTitleAnimation commits it to
 *   the chat and removes the staging entry.
 * - Messages: updateMessageContent replaces the first part's content;
 *   updateMessageStatus sets status (and synthesizes error eventData when
 *   transitioning to 'error'); appendToMessage appends a content delta to an
 *   existing message (or defensively buffers when the message is unknown);
 *   setActiveMessagePath dedupes ids and persists the branch leaf;
 *   navigateMessageBranch swaps to the sibling branch;
 *   addDocumentToMessage appends a document part.
 * - Queries: getMessageChildren/getMessageSiblings/messageHasNextSibling/
 *   messageHasPreviousSibling reflect the parent/child graph ordered by
 *   timestamp.
 * - Generation: startMessageGeneration adds an optimistic pending request
 *   message and marks it 'error' when submission fails; editMessage updates
 *   the content then regenerates; regenerateMessage resubmits the parent
 *   request content; interruptChat (#615) requests cancellation of the
 *   chat's real execution and leaves terminal state to the server's
 *   response_end(status="cancelled"); interruptStream does so for all
 *   active streams.
 * - Research progress: updateResearchProgress tracks phase and counts phase
 *   transitions; completeResearch finalizes; isMessageResearching and
 *   getResearchPhase read back.
 * - Timeline: addEventToTimeline indexes an event chronologically, by type,
 *   and as latest-of-type; getEventTimeline returns null when absent;
 *   getEventsByType returns [] when absent.
 * - Notifications: markNotificationRead affects only the target;
 *   markAllNotificationsRead marks every one; clearNotificationsForChat
 *   removes only that chat's; updateNotificationPreferences merges.
 * - Cleanup: clearMessages resets message state but keeps chats;
 *   clearChatMessages removes a single chat's messages/path only.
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

import { useMessageStore } from '@/lib/store/message/message-slice';
import {
  setStreamControl,
  getStreamControl,
  clearStreamState,
} from '@/lib/store/message/sse-abort';

type AnyState = ReturnType<typeof useMessageStore.getState>;

const BASE_STATE: Partial<AnyState> = {
  messages: {},
  messagesByChat: {},
  activeMessagePath: {},
  chats: [],
  isLoadingChats: false,
  isStreaming: false,
  currentStreamingId: null,
  pendingChatId: null,
  pendingContent: null,
  pendingParentId: null,
  pendingOptimisticId: null,
  error: null,
  animatingTitles: {},
  eventTimeline: {},
  researchProgress: {},
  notifications: [],
  notificationPreferences: {
    showInactive: true,
    showErrors: true,
    showDocuments: true,
  },
  chatDocuments: {},
  chatCitations: {},
  activeGenerations: new Set<string>(),
  activeGenerationChats: {},
  lastEventSequence: {},
  contentEventBuffer: {},
  documentEventBuffer: {},
  bufferTimeouts: {},
  bufferStats: { totalEvents: 0, bufferedEvents: 0, immediateEvents: 0 },
  messageStatus: {},
  messageMetadata: {},
  usageStats: {},
} as any;

function resetStore(overrides: Partial<AnyState> = {}) {
  useMessageStore.setState({ ...BASE_STATE, ...overrides } as any, false);
}

const msg = (
  id: string,
  chatId: string,
  kind: 'request' | 'response',
  parentId: string | null,
  content: string,
  timestamp: string,
): any => ({
  message_id: id,
  chat_id: chatId,
  kind,
  parent_id: parentId,
  parts: [{ part_kind: 'text', content, timestamp }],
  timestamp,
});

beforeEach(() => {
  resetStore();
  clearStreamState();
  localStorage.clear();
  jest.clearAllMocks();
});

// ---------------------------------------------------------------------------
// This test MUST run before any test that calls clearMessages(), because
// clearMessages tears down the module's registered auth:logout listener.
// ---------------------------------------------------------------------------
describe('auth logout wiring', () => {
  it('clears message state on window auth:logout but keeps the chat list', () => {
    resetStore({
      messages: { m1: msg('m1', 'c1', 'request', null, 'hi', '2026-01-01') },
      messagesByChat: { c1: ['m1'] },
      activeMessagePath: { c1: ['m1'] },
      isStreaming: true,
      currentStreamingId: 'm1',
      chats: [{ chat_id: 'c1', title: 'Keep me' }] as any,
    });

    window.dispatchEvent(new Event('auth:logout'));

    const s = useMessageStore.getState();
    expect(s.messages).toEqual({});
    expect(s.messagesByChat).toEqual({});
    expect(s.activeMessagePath).toEqual({});
    expect(s.isStreaming).toBe(false);
    expect(s.currentStreamingId).toBeNull();
    // Chats survive logout-driven clears
    expect(s.chats).toEqual([{ chat_id: 'c1', title: 'Keep me' }]);
  });
});

describe('store singleton behavior', () => {
  it('reuses a pre-registered store instance instead of creating a new one', () => {
    jest.isolateModules(() => {
      const { storeRegistry } = require('@/lib/store/core-registry');
      const sentinel: any = { __sentinel: true };
      storeRegistry.registerStoreInstance(sentinel);
      const slice = require('@/lib/store/message/message-slice');
      expect(slice.useMessageStore).toBe(sentinel);
    });
  });
});

describe('initial state shape', () => {
  it('starts with empty message state and default notification preferences', () => {
    // The singleton store was created at module import; reset back to the
    // documented initial state and verify keys the UI depends on exist.
    resetStore();
    const s = useMessageStore.getState();
    expect(s.messages).toEqual({});
    expect(s.notifications).toEqual([]);
    expect(s.notificationPreferences).toEqual({
      showInactive: true,
      showErrors: true,
      showDocuments: true,
    });
    expect(typeof s.fetchChats).toBe('function');
    expect(typeof s.addEventToTimeline).toBe('function');
    expect(typeof s.clearMessages).toBe('function');
  });
});

describe('chat actions', () => {
  it('fetchChats loads chats from the client and clears the loading flag', async () => {
    const client: any = {
      entmoot: {
        getChats: jest.fn().mockResolvedValue({
          chats: [{ chat_id: 'c1', title: 'One' }],
        }),
      },
    };
    await useMessageStore.getState().fetchChats(client, 'user-fetchchats', 100);
    const s = useMessageStore.getState();
    expect(s.chats).toEqual([{ chat_id: 'c1', title: 'One' }]);
    expect(s.isLoadingChats).toBe(false);
  });

  it('fetchChat upserts a chat that is not yet in the list', async () => {
    resetStore({ chats: [{ chat_id: 'c1', title: 'Old' }] as any });
    const client: any = {
      entmoot: {
        getChat: jest
          .fn()
          .mockResolvedValue({ chat_id: 'c2', title: 'Fetched' }),
      },
    };
    const chat = await useMessageStore.getState().fetchChat(client, 'c2');
    expect(chat).toEqual({ chat_id: 'c2', title: 'Fetched' });
    expect(useMessageStore.getState().chats).toEqual([
      { chat_id: 'c1', title: 'Old' },
      { chat_id: 'c2', title: 'Fetched' },
    ]);
  });

  it('createChat prepends the newly created chat', async () => {
    resetStore({ chats: [{ chat_id: 'old', title: 'Old' }] as any });
    const client: any = {
      entmoot: {
        createChat: jest
          .fn()
          .mockResolvedValue({ chat_id: 'new', title: 'Fresh' }),
      },
    };
    const created = await useMessageStore
      .getState()
      .createChat(client, 'Fresh', 'user-1');
    expect(created).toEqual({ chat_id: 'new', title: 'Fresh' });
    expect(useMessageStore.getState().chats.map((c: any) => c.chat_id)).toEqual(
      ['new', 'old'],
    );
    expect(client.entmoot.createChat).toHaveBeenCalledWith({ title: 'Fresh' });
  });

  it('updateChatTitle renames the chat once the API accepts', async () => {
    resetStore({ chats: [{ chat_id: 'c1', title: 'Old title' }] as any });
    const client: any = {
      entmoot: { updateChat: jest.fn().mockResolvedValue({}) },
    };
    await useMessageStore.getState().updateChatTitle(client, 'c1', 'New title');
    expect(useMessageStore.getState().chats[0].title).toBe('New title');
  });

  it('deleteChat removes the chat and all of its message state', async () => {
    resetStore({
      chats: [{ chat_id: 'c1' }, { chat_id: 'c2' }] as any,
      messages: {
        m1: msg('m1', 'c1', 'request', null, 'a', '2026-01-01'),
        m2: msg('m2', 'c2', 'request', null, 'b', '2026-01-01'),
      },
      messagesByChat: { c1: ['m1'], c2: ['m2'] },
      activeMessagePath: { c1: ['m1'], c2: ['m2'] },
    });
    const client: any = {
      entmoot: { deleteChat: jest.fn().mockResolvedValue({}) },
    };
    await useMessageStore.getState().deleteChat(client, 'c1');
    const s = useMessageStore.getState();
    expect(s.chats).toEqual([{ chat_id: 'c2' }]);
    expect(s.messages).toEqual({
      m2: expect.objectContaining({ message_id: 'm2' }),
    });
    expect(s.messagesByChat).toEqual({ c2: ['m2'] });
    expect(s.activeMessagePath).toEqual({ c2: ['m2'] });
  });

  it('startTitleAnimation stages the title; completeTitleAnimation commits it', () => {
    resetStore({ chats: [{ chat_id: 'c1', title: 'Old' }] as any });
    useMessageStore.getState().startTitleAnimation('c1', 'Animated');
    // Not applied yet — staged for the typewriter animation
    expect(useMessageStore.getState().chats[0].title).toBe('Old');
    expect(useMessageStore.getState().animatingTitles).toEqual({
      c1: 'Animated',
    });

    useMessageStore.getState().completeTitleAnimation('c1');
    const s = useMessageStore.getState();
    expect(s.chats[0].title).toBe('Animated');
    expect(s.animatingTitles).toEqual({});
  });

  it('completeTitleAnimation is a no-op when nothing is animating', () => {
    resetStore({ chats: [{ chat_id: 'c1', title: 'Old' }] as any });
    useMessageStore.getState().completeTitleAnimation('c1');
    expect(useMessageStore.getState().chats[0].title).toBe('Old');
  });

  it('fetchMessages populates messages, per-chat index, and active path', async () => {
    const serverMessages = [
      msg('r1', 'c1', 'request', null, 'question', '2026-01-01T00:00:00Z'),
      msg('a1', 'c1', 'response', 'r1', 'answer', '2026-01-01T00:00:05Z'),
    ];
    const client: any = {
      entmoot: {
        getChat: jest
          .fn()
          .mockResolvedValue({ chat_id: 'c1', messages: serverMessages }),
      },
    };
    await useMessageStore.getState().fetchMessages(client, 'c1');
    const s = useMessageStore.getState();
    expect(Object.keys(s.messages).sort()).toEqual(['a1', 'r1']);
    expect(s.messagesByChat.c1).toEqual(['r1', 'a1']);
    expect(s.activeMessagePath.c1).toEqual(['r1', 'a1']);
    // Parts are converted into an event timeline so renderers work
    expect(s.eventTimeline.a1).toBeTruthy();
  });
});

describe('message manipulation actions', () => {
  it('updateMessageContent replaces the first part content only', () => {
    resetStore({
      messages: {
        m1: {
          ...msg('m1', 'c1', 'response', null, 'before', '2026-01-01'),
          parts: [
            { part_kind: 'text', content: 'before' },
            { part_kind: 'tool-call', content: 'keep' },
          ],
        },
      },
    });
    useMessageStore.getState().updateMessageContent('m1', 'after');
    const parts = useMessageStore.getState().messages.m1.parts;
    expect(parts[0].content).toBe('after');
    expect(parts[1].content).toBe('keep');
  });

  it('updateMessageContent ignores unknown message ids', () => {
    useMessageStore.getState().updateMessageContent('ghost', 'x');
    expect(useMessageStore.getState().messages).toEqual({});
  });

  it('updateMessageStatus sets the status', () => {
    resetStore({
      messages: { m1: msg('m1', 'c1', 'response', null, 'x', '2026-01-01') },
    });
    useMessageStore.getState().updateMessageStatus('m1', 'complete' as any);
    expect(useMessageStore.getState().messages.m1.status).toBe('complete');
  });

  it('updateMessageStatus synthesizes error eventData from an error part', () => {
    resetStore({
      messages: {
        m1: {
          ...msg('m1', 'c1', 'response', null, 'x', '2026-01-01'),
          parts: [
            {
              part_kind: 'error',
              content: 'fallback',
              error_message: 'It exploded',
              error_type: 'ValueError',
            },
          ],
        },
      },
    });
    useMessageStore.getState().updateMessageStatus('m1', 'error' as any);
    const m = useMessageStore.getState().messages.m1 as any;
    expect(m.status).toBe('error');
    expect(m.eventType).toBe('error');
    expect(m.eventData).toMatchObject({
      message: 'It exploded',
      error_type: 'ValueError',
      response_id: 'm1',
    });
  });

  it('appendToMessage appends the delta and marks the message streaming', () => {
    resetStore({
      messages: {
        m1: msg('m1', 'c1', 'response', 'r1', 'Hello', '2026-01-01'),
      },
      activeMessagePath: { c1: ['r1', 'm1'] },
    });
    useMessageStore.getState().appendToMessage('m1', ', world');
    const s = useMessageStore.getState();
    expect(s.messages.m1.parts[0].content).toBe('Hello, world');
    expect(s.currentStreamingId).toBe('m1');
  });

  it('appendToMessage defensively buffers deltas for unknown messages', () => {
    jest.useFakeTimers();
    try {
      useMessageStore.getState().appendToMessage('not-yet', 'early delta');
      let s = useMessageStore.getState();
      expect(s.messages['not-yet']).toBeUndefined();
      expect(s.contentEventBuffer['not-yet']).toHaveLength(1);
      expect(s.contentEventBuffer['not-yet'][0]).toMatchObject({
        type: 'content',
        content: 'early delta',
        response_id: 'not-yet',
      });
      expect(s.bufferStats.bufferedEvents).toBe(1);

      // The defensive buffer self-cleans after its timeout
      jest.runAllTimers();
      s = useMessageStore.getState();
      expect(s.contentEventBuffer['not-yet']).toBeUndefined();
    } finally {
      jest.useRealTimers();
    }
  });

  it('setActiveMessagePath dedupes ids and persists the branch leaf', () => {
    useMessageStore.getState().setActiveMessagePath('c1', ['a', 'b', 'a', 'c']);
    expect(useMessageStore.getState().activeMessagePath.c1).toEqual([
      'a',
      'b',
      'c',
    ]);
    // Leaf persisted so the selected branch survives reload
    expect(localStorage.getItem('activeLeaf:c1')).toBe(JSON.stringify('c'));
  });

  it('addDocumentToMessage appends a document part with metadata', () => {
    resetStore({
      messages: { m1: msg('m1', 'c1', 'response', null, 'x', '2026-01-01') },
    });
    useMessageStore.getState().addDocumentToMessage('m1', {
      title: 'Report',
      pointer: 's3://bucket/report.pdf',
      mime_type: 'application/pdf',
      page_count: 3,
      word_count: 900,
    } as any);
    const parts = useMessageStore.getState().messages.m1.parts;
    expect(parts).toHaveLength(2);
    expect(parts[1]).toMatchObject({
      part_kind: 'document',
      content: 'Report',
      metadata: expect.objectContaining({
        pointer: 's3://bucket/report.pdf',
        mime_type: 'application/pdf',
      }),
    });
  });
});

describe('message tree queries and branch navigation', () => {
  const TREE = {
    root: msg('root', 'c1', 'request', null, 'q', '2026-01-01T00:00:00Z'),
    child1: msg('child1', 'c1', 'response', 'root', 'a1', '2026-01-01T00:01:00Z'),
    child2: msg('child2', 'c1', 'response', 'root', 'a2', '2026-01-01T00:02:00Z'),
    grand1: msg('grand1', 'c1', 'request', 'child2', 'f', '2026-01-01T00:03:00Z'),
  };

  beforeEach(() => {
    resetStore({
      messages: { ...TREE },
      activeMessagePath: { c1: ['root', 'child1'] },
    });
  });

  it('getMessageChildren returns direct children', () => {
    expect(useMessageStore.getState().getMessageChildren('root').sort()).toEqual(
      ['child1', 'child2'],
    );
    expect(useMessageStore.getState().getMessageChildren('grand1')).toEqual([]);
  });

  it('getMessageSiblings returns same-parent messages sorted by timestamp', () => {
    expect(useMessageStore.getState().getMessageSiblings('child2')).toEqual([
      'child1',
      'child2',
    ]);
    // Root has no parent → no siblings
    expect(useMessageStore.getState().getMessageSiblings('root')).toEqual([]);
  });

  it('messageHasNextSibling / messageHasPreviousSibling reflect timestamp order', () => {
    const s = useMessageStore.getState();
    expect(s.messageHasNextSibling('child1')).toBe(true);
    expect(s.messageHasNextSibling('child2')).toBe(false);
    expect(s.messageHasPreviousSibling('child1')).toBe(false);
    expect(s.messageHasPreviousSibling('child2')).toBe(true);
    // Only children lacking siblings
    expect(s.messageHasNextSibling('grand1')).toBe(false);
  });

  it('navigateMessageBranch("next") swaps to the sibling branch including its descendants', () => {
    useMessageStore.getState().navigateMessageBranch('c1', 'child1', 'next');
    expect(useMessageStore.getState().activeMessagePath.c1).toEqual([
      'root',
      'child2',
      'grand1',
    ]);
  });

  it('navigateMessageBranch("previous") wraps around to the last sibling', () => {
    useMessageStore.getState().navigateMessageBranch('c1', 'child1', 'previous');
    expect(useMessageStore.getState().activeMessagePath.c1).toEqual([
      'root',
      'child2',
      'grand1',
    ]);
  });

  it('navigateMessageBranch is a no-op for a message with no siblings', () => {
    resetStore({
      messages: { ...TREE },
      activeMessagePath: { c1: ['root', 'child2', 'grand1'] },
    });
    useMessageStore.getState().navigateMessageBranch('c1', 'grand1', 'next');
    expect(useMessageStore.getState().activeMessagePath.c1).toEqual([
      'root',
      'child2',
      'grand1',
    ]);
  });
});

describe('generation actions', () => {
  it('startMessageGeneration renders an optimistic request and marks it error on submit failure', async () => {
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockRejectedValue(new Error('submit down')),
      },
    };
    await useMessageStore
      .getState()
      .startMessageGeneration(client, 'c1', 'hello there', null);

    const s = useMessageStore.getState();
    expect(s.error).toBe('submit down');
    expect(s.isStreaming).toBe(false);
    // The optimistic message stays visible in an error state
    const pendingIds = Object.keys(s.messages).filter((id) =>
      id.startsWith('pending-'),
    );
    expect(pendingIds).toHaveLength(1);
    const optimistic = s.messages[pendingIds[0]] as any;
    expect(optimistic.kind).toBe('request');
    expect(optimistic.status).toBe('error');
    expect(optimistic.parts[0].content).toBe('hello there');
  });

  it('editMessage updates the content and resubmits from the same parent', async () => {
    resetStore({
      messages: {
        r1: msg('r1', 'c1', 'request', null, 'original', '2026-01-01'),
      },
      messagesByChat: { c1: ['r1'] },
      activeMessagePath: { c1: ['r1'] },
    });
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockRejectedValue(new Error('offline')),
      },
    };
    await useMessageStore.getState().editMessage(client, 'r1', 'edited text');
    const s = useMessageStore.getState();
    expect(s.messages.r1.parts[0].content).toBe('edited text');
    // A generation was attempted (and failed at the network boundary)
    expect(s.error).toBe('offline');
  });

  it('editMessage does nothing for an unknown message', async () => {
    const client: any = { entmoot: { submitExecution: jest.fn() } };
    await useMessageStore.getState().editMessage(client, 'ghost', 'nope');
    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();
    expect(useMessageStore.getState().error).toBeNull();
  });

  it('regenerateMessage only regenerates responses that have a parent request', async () => {
    resetStore({
      messages: {
        r1: msg('r1', 'c1', 'request', null, 'the question', '2026-01-01'),
        a1: msg('a1', 'c1', 'response', 'r1', 'the answer', '2026-01-02'),
      },
    });
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockRejectedValue(new Error('offline')),
      },
    };

    // Requests cannot be regenerated
    await useMessageStore.getState().regenerateMessage(client, 'r1');
    expect(client.entmoot.submitExecution).not.toHaveBeenCalled();

    // Responses resubmit the EXISTING request id (#614): no optimistic
    // pending message is created — the original request already renders —
    // and the submission carries regenerate_request_id so the server reuses
    // the persisted request instead of duplicating it.
    await useMessageStore.getState().regenerateMessage(client, 'a1');
    expect(client.entmoot.submitExecution).toHaveBeenCalledTimes(1);
    const submission = client.entmoot.submitExecution.mock.calls[0][0];
    expect(submission.params.regenerate_request_id).toBe('r1');
    const pendingIds = Object.keys(useMessageStore.getState().messages).filter(
      (id) => id.startsWith('pending-'),
    );
    expect(pendingIds).toHaveLength(0);
    // Failed submission releases the click guard for retry.
    expect(useMessageStore.getState().pendingRegenerateRequestId).toBeNull();
  });

  it('initializeHandlers marks handlers initialized exactly once', () => {
    resetStore({ handlersInitialized: false } as any);
    useMessageStore.getState().initializeHandlers();
    expect(useMessageStore.getState().handlersInitialized).toBe(true);
    // Second call is a registry-guarded no-op (must not throw)
    useMessageStore.getState().initializeHandlers();
    expect(useMessageStore.getState().handlersInitialized).toBe(true);
  });

  it('interruptChat requests cancellation but leaves terminal state to response_end (#615)', () => {
    resetStore({
      messages: {
        respA: {
          ...msg('respA', 'chatA', 'response', null, 'x', '2026-01-01'),
          status: 'streaming',
        },
        respB: {
          ...msg('respB', 'chatB', 'response', null, 'y', '2026-01-01'),
          status: 'streaming',
        },
      },
      activeGenerations: new Set(['respA', 'respB']),
      activeGenerationChats: { respA: 'chatA', respB: 'chatB' },
    });
    const cancelExecution = jest.fn().mockResolvedValue(undefined);
    const controller = new AbortController();
    setStreamControl('chatA', {
      abortController: controller,
      executionId: 'exec-A',
      client: { entmoot: { cancelExecution } } as any,
    });

    useMessageStore.getState().interruptChat('chatA');

    const s = useMessageStore.getState();
    // Cancel requested against the real execution id...
    expect(cancelExecution).toHaveBeenCalledWith('exec-A');
    // ...but nothing is optimistically finalized: the stream stays open and
    // response_end(status="cancelled") owns the terminal transition.
    expect(controller.signal.aborted).toBe(false);
    expect(getStreamControl('chatA')).toMatchObject({ phase: 'cancelling' });
    expect(Array.from(s.activeGenerations).sort()).toEqual(['respA', 'respB']);
    expect(s.messages.respA.status).toBe('streaming');
    expect(s.messages.respB.status).toBe('streaming');
  });

  it('interruptStream requests cancellation for every active stream (#615)', () => {
    resetStore({
      messages: {
        respA: {
          ...msg('respA', 'chatA', 'response', null, 'x', '2026-01-01'),
          status: 'streaming',
        },
      },
      isStreaming: true,
      currentStreamingId: 'respA',
      activeGenerations: new Set(['respA']),
      activeGenerationChats: { respA: 'chatA' },
    });
    const cancelExecution = jest.fn().mockResolvedValue(undefined);
    setStreamControl('chatA', {
      abortController: new AbortController(),
      executionId: 'exec-A',
      client: { entmoot: { cancelExecution } } as any,
    });

    useMessageStore.getState().interruptStream();

    expect(cancelExecution).toHaveBeenCalledWith('exec-A');
    // Terminal state still belongs to the response_end event.
    const s = useMessageStore.getState();
    expect(s.messages.respA.status).toBe('streaming');
    expect(getStreamControl('chatA')).toMatchObject({ phase: 'cancelling' });
  });

  it('checkAndResumeActiveGenerations consults the server for running executions', async () => {
    const listExecutions = jest.fn().mockResolvedValue({ items: [] });
    const client: any = { entmoot: { listExecutions } };
    useMessageStore.getState().checkAndResumeActiveGenerations(client, 'c1');
    await Promise.resolve();
    expect(listExecutions).toHaveBeenCalledWith({
      status: 'running',
      limit: 50,
    });
    // Nothing running → no generations tracked, no error surfaced
    const s = useMessageStore.getState();
    expect(Array.from(s.activeGenerations)).toEqual([]);
    expect(s.error).toBeNull();
  });
});

describe('research progress actions', () => {
  it('updateResearchProgress counts phase transitions, not repeats', () => {
    const store = useMessageStore.getState();
    store.updateResearchProgress('m1', 'searching');
    expect(useMessageStore.getState().researchProgress.m1).toMatchObject({
      isResearching: true,
      phase: 'searching',
      completedAt: null,
      totalPhases: 1,
    });

    // Same phase again → totalPhases unchanged
    useMessageStore.getState().updateResearchProgress('m1', 'searching');
    expect(useMessageStore.getState().researchProgress.m1.totalPhases).toBe(1);

    // New phase → totalPhases increments
    useMessageStore.getState().updateResearchProgress('m1', 'reading');
    expect(useMessageStore.getState().researchProgress.m1.totalPhases).toBe(2);
  });

  it('updateResearchProgress("complete") stamps completedAt', () => {
    useMessageStore.getState().updateResearchProgress('m1', 'complete');
    const p = useMessageStore.getState().researchProgress.m1;
    expect(p.phase).toBe('complete');
    expect(typeof p.completedAt).toBe('string');
  });

  it('completeResearch finalizes an in-flight research phase', () => {
    useMessageStore.getState().updateResearchProgress('m1', 'searching');
    useMessageStore.getState().completeResearch('m1');
    const p = useMessageStore.getState().researchProgress.m1;
    expect(p.isResearching).toBe(false);
    expect(p.phase).toBe('complete');
    expect(typeof p.completedAt).toBe('string');
  });

  it('isMessageResearching and getResearchPhase read back progress', () => {
    expect(useMessageStore.getState().isMessageResearching('m1')).toBe(false);
    expect(useMessageStore.getState().getResearchPhase('m1')).toBeNull();
    useMessageStore.getState().updateResearchProgress('m1', 'searching');
    expect(useMessageStore.getState().isMessageResearching('m1')).toBe(true);
    expect(useMessageStore.getState().getResearchPhase('m1')).toBe('searching');
  });
});

describe('event timeline actions', () => {
  it('addEventToTimeline indexes chronologically, by type, and latest-of-type', () => {
    const store = useMessageStore.getState();
    const e1 = { type: 'content', response_id: 'm1', sequence: 1 } as any;
    const e2 = { type: 'status', response_id: 'm1', sequence: 2 } as any;
    const e3 = { type: 'content', response_id: 'm1', sequence: 3 } as any;
    store.addEventToTimeline(e1);
    store.addEventToTimeline(e2);
    store.addEventToTimeline(e3);

    const timeline = useMessageStore.getState().getEventTimeline('m1')!;
    expect(timeline.events).toEqual([e1, e2, e3]);
    expect(timeline.eventsByType.content).toEqual([e1, e3]);
    expect(timeline.latestEventByType.content).toBe(e3);
    expect(timeline.latestEventByType.status).toBe(e2);
  });

  it('getEventTimeline returns null and getEventsByType returns [] when absent', () => {
    expect(useMessageStore.getState().getEventTimeline('nope')).toBeNull();
    expect(
      useMessageStore.getState().getEventsByType('nope', 'content'),
    ).toEqual([]);
  });

  it('getEventsByType returns only events of the requested type', () => {
    const store = useMessageStore.getState();
    store.addEventToTimeline({ type: 'content', response_id: 'm1' } as any);
    store.addEventToTimeline({ type: 'status', response_id: 'm1' } as any);
    expect(
      useMessageStore.getState().getEventsByType('m1', 'content'),
    ).toHaveLength(1);
    expect(
      useMessageStore.getState().getEventsByType('m1', 'citation'),
    ).toEqual([]);
  });
});

describe('chat context getters', () => {
  it('getChatDocuments and getChatCitations return per-chat data or []', () => {
    resetStore({
      chatDocuments: { c1: [{ id: 'd1' }] } as any,
      chatCitations: { c1: [{ id: 'x1' }] } as any,
    });
    const s = useMessageStore.getState();
    expect(s.getChatDocuments('c1')).toEqual([{ id: 'd1' }]);
    expect(s.getChatDocuments('c2')).toEqual([]);
    expect(s.getChatCitations('c1')).toEqual([{ id: 'x1' }]);
    expect(s.getChatCitations('c2')).toEqual([]);
  });
});

describe('notification actions', () => {
  const NOTIFS = [
    { id: 'n1', chatId: 'c1', eventType: 'error', read: false },
    { id: 'n2', chatId: 'c2', eventType: 'alert_triggered', read: false },
    { id: 'n3', chatId: 'c1', eventType: 'document', read: true },
  ];

  beforeEach(() => {
    resetStore({ notifications: [...NOTIFS] as any });
  });

  it('markNotificationRead marks only the target notification', () => {
    useMessageStore.getState().markNotificationRead('n1');
    const notifications = useMessageStore.getState().notifications as any[];
    expect(notifications.find((n) => n.id === 'n1')!.read).toBe(true);
    expect(notifications.find((n) => n.id === 'n2')!.read).toBe(false);
  });

  it('markAllNotificationsRead marks every notification', () => {
    useMessageStore.getState().markAllNotificationsRead();
    expect(
      (useMessageStore.getState().notifications as any[]).every((n) => n.read),
    ).toBe(true);
  });

  it('clearNotificationsForChat removes only that chat notifications', () => {
    useMessageStore.getState().clearNotificationsForChat('c1');
    expect(
      (useMessageStore.getState().notifications as any[]).map((n) => n.id),
    ).toEqual(['n2']);
  });

  it('updateNotificationPreferences merges partial preferences', () => {
    useMessageStore
      .getState()
      .updateNotificationPreferences({ showErrors: false } as any);
    expect(useMessageStore.getState().notificationPreferences).toEqual({
      showInactive: true,
      showErrors: false,
      showDocuments: true,
    });
  });
});

describe('cleanup actions', () => {
  it('clearMessages resets message state but keeps chats', () => {
    resetStore({
      messages: { m1: msg('m1', 'c1', 'request', null, 'a', '2026-01-01') },
      messagesByChat: { c1: ['m1'] },
      activeMessagePath: { c1: ['m1'] },
      isStreaming: true,
      currentStreamingId: 'm1',
      error: 'boom',
      handlersInitialized: true,
      chats: [{ chat_id: 'c1', title: 'Kept' }] as any,
    });
    useMessageStore.getState().clearMessages();
    const s = useMessageStore.getState();
    expect(s.messages).toEqual({});
    expect(s.messagesByChat).toEqual({});
    expect(s.activeMessagePath).toEqual({});
    expect(s.isStreaming).toBe(false);
    expect(s.error).toBeNull();
    expect(s.handlersInitialized).toBe(false);
    expect(s.chats).toEqual([{ chat_id: 'c1', title: 'Kept' }]);
  });

  it('clearChatMessages removes only the target chat state', () => {
    resetStore({
      messages: {
        m1: msg('m1', 'c1', 'request', null, 'a', '2026-01-01'),
        m2: msg('m2', 'c2', 'request', null, 'b', '2026-01-01'),
      },
      messagesByChat: { c1: ['m1'], c2: ['m2'] },
      activeMessagePath: { c1: ['m1'], c2: ['m2'] },
    });
    useMessageStore.getState().clearChatMessages('c1');
    const s = useMessageStore.getState();
    expect(Object.keys(s.messages)).toEqual(['m2']);
    expect(s.messagesByChat).toEqual({ c2: ['m2'] });
    expect(s.activeMessagePath).toEqual({ c2: ['m2'] });
  });
});
