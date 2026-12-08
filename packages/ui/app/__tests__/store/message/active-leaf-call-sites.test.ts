/**
 * Call-site coverage for the #490 active-leaf persistence (Gandalf review gap).
 *
 * storage.test.ts covers the leaf helpers in isolation and
 * fetchMessages-regenerated-branch.test.ts covers the *restore* path — but it
 * seeds the leaf by calling `persistActiveLeaf` directly, so nothing exercised
 * the three places that actually write/clear it. A regression in that wiring
 * (wrong id persisted, call dropped, or leaf not cleared) would pass every
 * other test. These tests drive the real store through each call site and
 * assert `restoreActiveLeaf(chatId)` reflects the action:
 *
 *   - setActiveMessagePath  -> persists the tip of the path (branch navigation)
 *   - onResponseEndEvent     -> persists response_id, incl. the chat_id fallback
 *   - deleteChat             -> clears the leaf (no stale entry outlives the chat)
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
jest.mock('@/lib/store/workspace-slice', () => ({
  useWorkspaceStore: { getState: () => ({ activeWorkspaceId: 'default' }) },
}));

let useMessageStore: any = null;
let setActiveMessagePath: any = null;
let deleteChat: any = null;
let onResponseEndEvent: any = null;
let restoreActiveLeaf: any = null;
let clearActiveLeaf: any = null;
let createResponseEndEvent: any = null;

beforeAll(async () => {
  const messageSlice = await import('@/lib/store/message/message-slice');
  const messageCore = await import('@/lib/store/message/message-core');
  const chatSlice = await import('@/lib/store/message/chat-slice');
  const handlers = await import('@/lib/store/message/message-handlers');
  const storage = await import('@/lib/utils/storage');
  const helpers = await import('@/__tests__/helpers/eventHelpers');
  useMessageStore = messageSlice.useMessageStore;
  setActiveMessagePath = messageCore.setActiveMessagePath;
  deleteChat = chatSlice.deleteChat;
  onResponseEndEvent = handlers.onResponseEndEvent;
  restoreActiveLeaf = storage.restoreActiveLeaf;
  clearActiveLeaf = storage.clearActiveLeaf;
  createResponseEndEvent = helpers.createResponseEndEvent;
});

describe('active-leaf write/clear call sites (#490)', () => {
  const chatId = 'chat-callsites-1';

  const get = () => useMessageStore.getState();
  const set = (s: any) =>
    useMessageStore.setState(
      typeof s === 'function' ? s(useMessageStore.getState()) : s,
    );

  beforeEach(() => {
    clearActiveLeaf(chatId);
    useMessageStore.setState({
      messages: {},
      messagesByChat: {},
      activeMessagePath: {},
      eventTimeline: {},
      usageStats: {},
      activeGenerations: new Set<string>(),
      activeGenerationChats: {},
      isStreaming: false,
      currentStreamingId: null,
      chats: [],
    });
  });

  describe('setActiveMessagePath', () => {
    it('persists the tip of the path as the leaf', () => {
      setActiveMessagePath(get, set, chatId, ['req-1', 'resp-1', 'req-2', 'resp-2']);

      expect(restoreActiveLeaf(chatId)).toBe('resp-2');
    });

    it('persists the newly selected tip after navigating back to an older branch', () => {
      // Simulate the "navigate back to an older branch, then reload" path the
      // fix promises: the last selection wins.
      setActiveMessagePath(get, set, chatId, ['req-1', 'resp-newest']);
      setActiveMessagePath(get, set, chatId, ['req-1', 'resp-older']);

      expect(restoreActiveLeaf(chatId)).toBe('resp-older');
    });

    it('does not persist a leaf for an empty path', () => {
      setActiveMessagePath(get, set, chatId, []);

      expect(restoreActiveLeaf(chatId)).toBeNull();
    });
  });

  describe('onResponseEndEvent', () => {
    it('persists response_id as the leaf using the message chat_id', () => {
      const responseId = 'resp-completed';
      // The message is already in the store with its chat_id — the primary path.
      useMessageStore.setState({
        messages: {
          [responseId]: {
            message_id: responseId,
            chat_id: chatId,
            kind: 'response',
            parts: [],
            status: 'streaming',
          },
        },
        messagesByChat: { [chatId]: [responseId] },
      });

      const event = createResponseEndEvent('complete', undefined, responseId);
      onResponseEndEvent(get, set, event);

      expect(restoreActiveLeaf(chatId)).toBe(responseId);
    });

    it('falls back to the event chat_id when the message is not in the store', () => {
      // Covers `messages[response_id]?.chat_id || chat_id`: no message record,
      // so the chat_id carried on the event must be used.
      const responseId = 'resp-no-message';
      const event = createResponseEndEvent('complete', undefined, responseId, 1, {
        chat_id: chatId,
      } as any);

      onResponseEndEvent(get, set, event);

      expect(restoreActiveLeaf(chatId)).toBe(responseId);
    });
  });

  describe('deleteChat', () => {
    it('clears the persisted leaf so no stale entry outlives the chat', async () => {
      setActiveMessagePath(get, set, chatId, ['req-1', 'resp-1']);
      expect(restoreActiveLeaf(chatId)).toBe('resp-1');

      const mockClient = {
        entmoot: { deleteChat: jest.fn().mockResolvedValue(undefined) },
      };

      await deleteChat(mockClient as any, get, set, chatId);

      expect(mockClient.entmoot.deleteChat).toHaveBeenCalledWith(chatId);
      expect(restoreActiveLeaf(chatId)).toBeNull();
    });
  });
});
