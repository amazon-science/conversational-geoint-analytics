/**
 * Contract of lib/store/message/chat-slice.ts (CRUD + title lifecycle):
 *
 * - fetchChats(client, get, set, userId?, limit?):
 *   - without a userId it does nothing (no client call, logs an error).
 *   - dedupes concurrent calls for the same user/limit (one network call),
 *     and refetches once the in-flight promise settles.
 *   - skips fetching while isLoadingChats is true.
 *   - success stores response.chats and clears isLoadingChats; failure
 *     clears isLoadingChats and leaves chats untouched.
 *
 * - fetchChat(client, get, set, chatId):
 *   - returns null for a missing chatId (warns, no client call).
 *   - replaces the matching chat in state.chats, or appends it when absent,
 *     and resolves with the fetched chat.
 *   - dedupes concurrent calls per chatId; on error resolves null and
 *     leaves state untouched.
 *
 * - createChat(client, get, set, title, userId?):
 *   - rejects when no userId is given (no client call).
 *   - sends { title } (the server takes the owner and workspace from the
 *     request), prepends the new chat to state.chats, and resolves with it.
 *     Client failures propagate.
 *
 * - addChat(set, chat): puts chat at the top of state.chats, replacing any
 *   entry with the same chat_id (so it is never listed twice).
 *
 * - startTitleAnimation / completeTitleAnimation:
 *   - start records the pending title in animatingTitles without touching
 *     the chat list; complete moves it onto the chat and clears the entry;
 *     complete is a no-op when nothing is animating for that chat.
 *
 * - updateChatTitle(client, get, set, chatId, title):
 *   - persists via the client then updates only the matching chat's title;
 *   - swallows client errors (state unchanged, error logged).
 *
 * - deleteChat(client, get, set, chatId):
 *   - deletes via the client, clears the persisted active-leaf for the chat,
 *     and removes the chat plus all of its message state (messages,
 *     messagesByChat, activeMessagePath, queuedSubmissions), leaving other
 *     chats intact.
 *   - client failure rethrows and leaves state untouched.
 *
 * - clearChatMessages(get, set, chatId): drops the chat's messages,
 *   messagesByChat and activeMessagePath entries without touching chats.
 *
 * - fetchMessages guards (complementing fetchMessages-*.test.ts):
 *   - skips the network call while the chat is actively streaming
 *     (currentStreamingId already indexed in messagesByChat[chatId]).
 *   - a response without messages leaves state untouched.
 *   - when a streaming message lives in the current active path, that path
 *     is preserved instead of the recomputed one.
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

let useMessageStore: any = null;
let chatSlice: any = null;
let storage: any = null;

beforeAll(async () => {
  const messageSlice = await import('@/lib/store/message/message-slice');
  chatSlice = await import('@/lib/store/message/chat-slice');
  storage = await import('@/lib/utils/storage');
  useMessageStore = messageSlice.useMessageStore;
});

const get = () => useMessageStore.getState();
const set = (s: any) =>
  useMessageStore.setState(
    typeof s === 'function' ? s(useMessageStore.getState()) : s,
  );

const resetStore = () => {
  useMessageStore.setState({
    chats: [],
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    animatingTitles: {},
    isLoadingChats: false,
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
  });
};

let errorSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;

beforeEach(() => {
  jest.clearAllMocks();
  resetStore();
  errorSpy = jest.spyOn(console, 'error').mockImplementation();
  warnSpy = jest.spyOn(console, 'warn').mockImplementation();
});

afterEach(() => {
  errorSpy.mockRestore();
  warnSpy.mockRestore();
});

describe('fetchChats', () => {
  const makeClient = (chats: any[] = []) => ({
    entmoot: {
      getChats: jest.fn().mockResolvedValue({ chats }),
    },
  });

  it('does nothing without a userId', async () => {
    const client = makeClient();
    const result = await chatSlice.fetchChats(client, get, set);

    expect(result).toBeUndefined();
    expect(client.entmoot.getChats).not.toHaveBeenCalled();
    expect(get().chats).toEqual([]);
    expect(errorSpy).toHaveBeenCalled();
  });

  it('stores the fetched chats and clears the loading flag', async () => {
    const chats = [
      { chat_id: 'c1', title: 'one' },
      { chat_id: 'c2', title: 'two' },
    ];
    const client = makeClient(chats);

    await chatSlice.fetchChats(client, get, set, 'user-1');

    expect(client.entmoot.getChats).toHaveBeenCalledWith(100);
    expect(get().chats).toEqual(chats);
    expect(get().isLoadingChats).toBe(false);
  });

  it('passes a custom limit through to the client', async () => {
    const client = makeClient([]);
    await chatSlice.fetchChats(client, get, set, 'user-1', 25);
    expect(client.entmoot.getChats).toHaveBeenCalledWith(25);
  });

  it('dedupes concurrent fetches for the same user/limit', async () => {
    let resolveFetch!: (v: any) => void;
    const client = {
      entmoot: {
        getChats: jest.fn().mockReturnValue(
          new Promise((resolve) => {
            resolveFetch = resolve;
          }),
        ),
      },
    };

    const p1 = chatSlice.fetchChats(client, get, set, 'user-1');
    const p2 = chatSlice.fetchChats(client, get, set, 'user-1');
    expect(get().isLoadingChats).toBe(true);

    resolveFetch({ chats: [{ chat_id: 'c1', title: 'one' }] });
    await Promise.all([p1, p2]);

    expect(client.entmoot.getChats).toHaveBeenCalledTimes(1);
    expect(get().chats).toEqual([{ chat_id: 'c1', title: 'one' }]);
  });

  it('fetches again after a previous request completes', async () => {
    const client = makeClient([{ chat_id: 'c1', title: 'one' }]);

    await chatSlice.fetchChats(client, get, set, 'user-1');
    await chatSlice.fetchChats(client, get, set, 'user-1');

    expect(client.entmoot.getChats).toHaveBeenCalledTimes(2);
  });

  it('skips fetching while isLoadingChats is true', async () => {
    useMessageStore.setState({ isLoadingChats: true });
    const client = makeClient([{ chat_id: 'c1', title: 'one' }]);

    const result = await chatSlice.fetchChats(client, get, set, 'user-2');

    expect(result).toBeUndefined();
    expect(client.entmoot.getChats).not.toHaveBeenCalled();
    expect(get().chats).toEqual([]);
  });

  it('clears the loading flag and keeps chats on failure', async () => {
    useMessageStore.setState({ chats: [{ chat_id: 'keep', title: 'keep' }] });
    const client = {
      entmoot: { getChats: jest.fn().mockRejectedValue(new Error('boom')) },
    };

    await chatSlice.fetchChats(client, get, set, 'user-err');

    expect(get().isLoadingChats).toBe(false);
    expect(get().chats).toEqual([{ chat_id: 'keep', title: 'keep' }]);
    expect(errorSpy).toHaveBeenCalled();

    // The failed promise must not stay cached — a retry hits the network.
    await chatSlice.fetchChats(client, get, set, 'user-err');
    expect(client.entmoot.getChats).toHaveBeenCalledTimes(2);
  });
});

describe('fetchChat', () => {
  it('returns null and warns when no chatId is given', async () => {
    const client = { entmoot: { getChat: jest.fn() } };
    const result = await chatSlice.fetchChat(client, get, set, '');

    expect(result).toBeNull();
    expect(client.entmoot.getChat).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalled();
  });

  it('replaces the matching chat in the store and resolves with it', async () => {
    useMessageStore.setState({
      chats: [
        { chat_id: 'a', title: 'old' },
        { chat_id: 'b', title: 'other' },
      ],
    });
    const fresh = { chat_id: 'a', title: 'new title' };
    const client = { entmoot: { getChat: jest.fn().mockResolvedValue(fresh) } };

    const result = await chatSlice.fetchChat(client, get, set, 'a');

    expect(result).toEqual(fresh);
    expect(get().chats).toEqual([fresh, { chat_id: 'b', title: 'other' }]);
  });

  it('appends the chat when it is not already in the store', async () => {
    useMessageStore.setState({ chats: [{ chat_id: 'x', title: 'x' }] });
    const fresh = { chat_id: 'new-chat', title: 'brand new' };
    const client = { entmoot: { getChat: jest.fn().mockResolvedValue(fresh) } };

    await chatSlice.fetchChat(client, get, set, 'new-chat');

    expect(get().chats).toEqual([{ chat_id: 'x', title: 'x' }, fresh]);
  });

  it('dedupes concurrent fetches for the same chatId', async () => {
    let resolveFetch!: (v: any) => void;
    const client = {
      entmoot: {
        getChat: jest.fn().mockReturnValue(
          new Promise((resolve) => {
            resolveFetch = resolve;
          }),
        ),
      },
    };

    const p1 = chatSlice.fetchChat(client, get, set, 'dup');
    const p2 = chatSlice.fetchChat(client, get, set, 'dup');

    resolveFetch({ chat_id: 'dup', title: 'dedup' });
    const [r1, r2] = await Promise.all([p1, p2]);

    expect(client.entmoot.getChat).toHaveBeenCalledTimes(1);
    expect(r1).toEqual({ chat_id: 'dup', title: 'dedup' });
    expect(r2).toEqual({ chat_id: 'dup', title: 'dedup' });
  });

  it('resolves null and leaves state untouched on failure', async () => {
    useMessageStore.setState({ chats: [{ chat_id: 'a', title: 'keep' }] });
    const client = {
      entmoot: { getChat: jest.fn().mockRejectedValue(new Error('nope')) },
    };

    const result = await chatSlice.fetchChat(client, get, set, 'a');

    expect(result).toBeNull();
    expect(get().chats).toEqual([{ chat_id: 'a', title: 'keep' }]);
    expect(errorSpy).toHaveBeenCalled();
  });
});

describe('addChat', () => {
  it('prepends a new chat', () => {
    useMessageStore.setState({ chats: [{ chat_id: 'old', title: 'old' }] });
    chatSlice.addChat(set, { chat_id: 'new', title: 'new' });
    expect(get().chats.map((c) => c.chat_id)).toEqual(['new', 'old']);
  });

  it('moves a chat already listed to the top instead of listing it twice', () => {
    useMessageStore.setState({
      chats: [
        { chat_id: 'a', title: 'a' },
        { chat_id: 'b', title: 'stale' },
      ],
    });
    chatSlice.addChat(set, { chat_id: 'b', title: 'fresh' });
    expect(get().chats).toEqual([
      { chat_id: 'b', title: 'fresh' },
      { chat_id: 'a', title: 'a' },
    ]);
  });

  it('is exposed as the store action the New Chat operator uses', () => {
    useMessageStore.setState({ chats: [] });
    useMessageStore.getState().addChat({ chat_id: 'x', title: 'x' });
    expect(get().chats.map((c) => c.chat_id)).toEqual(['x']);
  });
});

describe('createChat', () => {
  it('rejects without a signed-in user and makes no client call', async () => {
    const client = { entmoot: { createChat: jest.fn() } };

    await expect(
      chatSlice.createChat(client, get, set, 'untitled'),
    ).rejects.toThrow('Cannot create a chat without a signed-in user');
    expect(client.entmoot.createChat).not.toHaveBeenCalled();
    expect(get().chats).toEqual([]);
  });

  it('creates a chat and prepends it to the list', async () => {
    useMessageStore.setState({ chats: [{ chat_id: 'old', title: 'old' }] });
    const created = { chat_id: 'fresh', title: 'My chat' };
    const client = {
      entmoot: { createChat: jest.fn().mockResolvedValue(created) },
    };

    const result = await chatSlice.createChat(
      client,
      get,
      set,
      'My chat',
      'user-1',
    );

    // No user or workspace id: Entmoot takes both from the request.
    expect(client.entmoot.createChat).toHaveBeenCalledWith({ title: 'My chat' });
    expect(result).toEqual(created);
    expect(get().chats).toEqual([created, { chat_id: 'old', title: 'old' }]);
  });

  it('propagates client failures and leaves state untouched', async () => {
    const client = {
      entmoot: { createChat: jest.fn().mockRejectedValue(new Error('down')) },
    };

    await expect(
      chatSlice.createChat(client, get, set, 'x', 'user-1'),
    ).rejects.toThrow('down');
    expect(get().chats).toEqual([]);
  });
});

describe('title animation lifecycle', () => {
  it('startTitleAnimation stages the title without changing the chat', () => {
    useMessageStore.setState({
      chats: [{ chat_id: 'c1', title: 'Original' }],
      animatingTitles: { other: 'Other pending' },
    });

    chatSlice.startTitleAnimation(get, set, 'c1', 'Shiny new title');

    expect(get().animatingTitles).toEqual({
      other: 'Other pending',
      c1: 'Shiny new title',
    });
    expect(get().chats[0].title).toBe('Original');
  });

  it('completeTitleAnimation applies the staged title and clears it', () => {
    useMessageStore.setState({
      chats: [
        { chat_id: 'c1', title: 'Original' },
        { chat_id: 'c2', title: 'Untouched' },
      ],
      animatingTitles: { c1: 'Shiny new title', c2Later: 'x' },
    });

    chatSlice.completeTitleAnimation(get, set, 'c1');

    expect(get().chats).toEqual([
      { chat_id: 'c1', title: 'Shiny new title' },
      { chat_id: 'c2', title: 'Untouched' },
    ]);
    expect(get().animatingTitles).toEqual({ c2Later: 'x' });
  });

  it('completeTitleAnimation is a no-op when nothing is animating', () => {
    useMessageStore.setState({
      chats: [{ chat_id: 'c1', title: 'Original' }],
      animatingTitles: {},
    });

    chatSlice.completeTitleAnimation(get, set, 'c1');

    expect(get().chats).toEqual([{ chat_id: 'c1', title: 'Original' }]);
    expect(get().animatingTitles).toEqual({});
  });
});

describe('updateChatTitle', () => {
  it('persists the title and updates only the matching chat', async () => {
    useMessageStore.setState({
      chats: [
        { chat_id: 'a', title: 'old a' },
        { chat_id: 'b', title: 'old b' },
      ],
    });
    const client = {
      entmoot: { updateChat: jest.fn().mockResolvedValue(undefined) },
    };

    await chatSlice.updateChatTitle(client, get, set, 'a', 'renamed');

    expect(client.entmoot.updateChat).toHaveBeenCalledWith('a', {
      title: 'renamed',
    });
    expect(get().chats).toEqual([
      { chat_id: 'a', title: 'renamed' },
      { chat_id: 'b', title: 'old b' },
    ]);
  });

  it('leaves state untouched when the client call fails', async () => {
    useMessageStore.setState({ chats: [{ chat_id: 'a', title: 'old a' }] });
    const client = {
      entmoot: { updateChat: jest.fn().mockRejectedValue(new Error('nope')) },
    };

    await expect(
      chatSlice.updateChatTitle(client, get, set, 'a', 'renamed'),
    ).resolves.toBeUndefined();

    expect(get().chats).toEqual([{ chat_id: 'a', title: 'old a' }]);
    expect(errorSpy).toHaveBeenCalled();
  });
});

describe('deleteChat', () => {
  it('removes the chat, its messages, paths, and persisted leaf', async () => {
    storage.persistActiveLeaf('doomed', 'm2');
    storage.persistActiveLeaf('survivor', 'sm1');
    useMessageStore.setState({
      chats: [
        { chat_id: 'doomed', title: 'bye' },
        { chat_id: 'survivor', title: 'hi' },
      ],
      messages: {
        m1: { message_id: 'm1' },
        m2: { message_id: 'm2' },
        sm1: { message_id: 'sm1' },
      },
      messagesByChat: { doomed: ['m1', 'm2'], survivor: ['sm1'] },
      activeMessagePath: { doomed: ['m1', 'm2'], survivor: ['sm1'] },
    });
    const client = {
      entmoot: { deleteChat: jest.fn().mockResolvedValue(undefined) },
    };

    await chatSlice.deleteChat(client, get, set, 'doomed');

    expect(client.entmoot.deleteChat).toHaveBeenCalledWith('doomed');
    const state = get();
    expect(state.chats).toEqual([{ chat_id: 'survivor', title: 'hi' }]);
    expect(state.messages).toEqual({ sm1: { message_id: 'sm1' } });
    expect(state.messagesByChat).toEqual({ survivor: ['sm1'] });
    expect(state.activeMessagePath).toEqual({ survivor: ['sm1'] });
    expect(storage.restoreActiveLeaf('doomed')).toBeNull();
    expect(storage.restoreActiveLeaf('survivor')).toBe('sm1');
    storage.clearActiveLeaf('survivor');
  });

  it("drops the chat's queued submission so it cannot be released later", async () => {
    const queued = (followsExecutionId: string) => ({
      status: 'queued',
      followsExecutionId,
    });
    useMessageStore.setState({
      chats: [
        { chat_id: 'doomed', title: 'bye' },
        { chat_id: 'survivor', title: 'hi' },
      ],
      messagesByChat: { doomed: [], survivor: [] },
      activeMessagePath: {},
      queuedSubmissions: {
        doomed: queued('exec-doomed'),
        survivor: queued('exec-survivor'),
      },
    } as never);
    const client = {
      entmoot: { deleteChat: jest.fn().mockResolvedValue(undefined) },
    };

    await chatSlice.deleteChat(client, get, set, 'doomed');

    expect(get().queuedSubmissions).toEqual({
      survivor: queued('exec-survivor'),
    });
  });

  it('rethrows client failures and leaves state untouched', async () => {
    useMessageStore.setState({
      chats: [{ chat_id: 'doomed', title: 'bye' }],
      messages: { m1: { message_id: 'm1' } },
      messagesByChat: { doomed: ['m1'] },
      activeMessagePath: { doomed: ['m1'] },
    });
    const client = {
      entmoot: { deleteChat: jest.fn().mockRejectedValue(new Error('locked')) },
    };

    await expect(
      chatSlice.deleteChat(client, get, set, 'doomed'),
    ).rejects.toThrow('locked');

    const state = get();
    expect(state.chats).toEqual([{ chat_id: 'doomed', title: 'bye' }]);
    expect(state.messagesByChat).toEqual({ doomed: ['m1'] });
  });
});

describe('clearChatMessages', () => {
  it("drops the chat's message state but keeps the chat entry", () => {
    useMessageStore.setState({
      chats: [{ chat_id: 'c1', title: 'still here' }],
      messages: {
        m1: { message_id: 'm1' },
        m2: { message_id: 'm2' },
        other: { message_id: 'other' },
      },
      messagesByChat: { c1: ['m1', 'm2'], c2: ['other'] },
      activeMessagePath: { c1: ['m1', 'm2'], c2: ['other'] },
    });

    chatSlice.clearChatMessages(get, set, 'c1');

    const state = get();
    expect(state.chats).toEqual([{ chat_id: 'c1', title: 'still here' }]);
    expect(state.messages).toEqual({ other: { message_id: 'other' } });
    expect(state.messagesByChat).toEqual({ c2: ['other'] });
    expect(state.activeMessagePath).toEqual({ c2: ['other'] });
  });

  it('is safe when the chat has no messages', () => {
    useMessageStore.setState({
      messages: { keep: { message_id: 'keep' } },
      messagesByChat: {},
      activeMessagePath: {},
    });

    chatSlice.clearChatMessages(get, set, 'unknown');

    expect(get().messages).toEqual({ keep: { message_id: 'keep' } });
  });
});

describe('fetchMessages guards', () => {
  it('skips the fetch while this chat is actively streaming', async () => {
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: 'stream-1',
      messagesByChat: { 'chat-live': ['stream-1'] },
    });
    const client = { entmoot: { getChat: jest.fn() } };

    await chatSlice.fetchMessages(client, get, set, 'chat-live');

    expect(client.entmoot.getChat).not.toHaveBeenCalled();
  });

  it('still fetches when a different chat is streaming', async () => {
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: 'stream-1',
      messagesByChat: { 'other-chat': ['stream-1'] },
    });
    const client = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({ messages: [] }),
      },
    };

    await chatSlice.fetchMessages(client, get, set, 'chat-idle');

    expect(client.entmoot.getChat).toHaveBeenCalledWith('chat-idle');
  });

  it('skips the fetch while a generation is pending for this chat', async () => {
    useMessageStore.setState({ pendingChatId: 'chat-pending' });
    const client = { entmoot: { getChat: jest.fn() } };

    await chatSlice.fetchMessages(client, get, set, 'chat-pending');

    expect(client.entmoot.getChat).not.toHaveBeenCalled();
  });

  it('leaves state untouched when the response has no messages', async () => {
    useMessageStore.setState({
      messagesByChat: { 'chat-x': ['existing'] },
      messages: { existing: { message_id: 'existing' } },
    });
    const client = {
      entmoot: { getChat: jest.fn().mockResolvedValue({}) },
    };

    await chatSlice.fetchMessages(client, get, set, 'chat-x');

    expect(get().messagesByChat).toEqual({ 'chat-x': ['existing'] });
    expect(errorSpy).toHaveBeenCalled();
  });

  it('preserves the current active path when it contains the streaming message', async () => {
    // currentStreamingId is in the active path but not yet indexed in
    // messagesByChat, so the early streaming guard does not fire — but the
    // path-preservation branch must keep the in-flight path intact.
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: 'stream-live',
      messagesByChat: { 'chat-s': [] },
      activeMessagePath: { 'chat-s': ['m1', 'stream-live'] },
      messages: {},
    });
    const serverMessages = [
      {
        message_id: 'm1',
        parent_id: null,
        timestamp: '2026-01-01T00:00:00Z',
        parts: [],
      },
    ];
    const client = {
      entmoot: { getChat: jest.fn().mockResolvedValue({ messages: serverMessages }) },
    };

    await chatSlice.fetchMessages(client, get, set, 'chat-s');

    expect(get().activeMessagePath['chat-s']).toEqual(['m1', 'stream-live']);
    // The server message is still indexed even though the path is preserved.
    expect(get().messagesByChat['chat-s']).toEqual(['m1']);
  });

  it('replaces a stale path when the streaming message belongs elsewhere', async () => {
    // Streaming is active, but currentStreamingId is NOT in this chat's
    // active path (it belongs to another chat). The preservation branch must
    // NOT fire: the recomputed path from the server response wins, dropping
    // the stale entry.
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: 'stream-elsewhere',
      messagesByChat: { 'chat-s': [] },
      activeMessagePath: { 'chat-s': ['stale-old'] },
      messages: {},
    });
    const serverMessages = [
      {
        message_id: 'm1',
        parent_id: null,
        timestamp: '2026-01-01T00:00:00Z',
        parts: [],
      },
      {
        message_id: 'm2',
        parent_id: 'm1',
        timestamp: '2026-01-01T00:01:00Z',
        parts: [],
      },
    ];
    const client = {
      entmoot: { getChat: jest.fn().mockResolvedValue({ messages: serverMessages }) },
    };

    await chatSlice.fetchMessages(client, get, set, 'chat-s');

    expect(get().activeMessagePath['chat-s']).toEqual(['m1', 'm2']);
    expect(get().messagesByChat['chat-s']).toEqual(['m1', 'm2']);
  });
});
