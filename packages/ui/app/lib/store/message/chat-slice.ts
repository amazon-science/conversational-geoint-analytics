import { MessageState } from '@/lib/store/message/message-types';
import { ChatSession } from '@/lib/types';
import { isGone } from '@/lib/react-query';
import { clearActiveLeaf, restoreActiveLeaf } from '@/lib/utils/storage';
import type { FangornClient } from '@fangorn/core';

// Track in-flight requests to prevent duplicates
const chatFetchPromises = new Map<string, Promise<void>>();

export const fetchChats = async (
  client: FangornClient,
  get: () => MessageState,
  set: (state: Partial<MessageState>) => void,
  userId?: string,
  limit: number = 100,
) => {
  // userId is a signed-in gate and scopes the dedupe key per user; the
  // server lists the authenticated principal's chats and never reads it.
  if (!userId) {
    console.error('fetchChats requires a signed-in user');
    return;
  }

  const cacheKey = `chats-${userId}-${limit}`;

  if (chatFetchPromises.has(cacheKey)) {
    return chatFetchPromises.get(cacheKey);
  }

  const { isLoadingChats } = get();

  if (isLoadingChats) {
    return;
  }

  const fetchPromise = (async () => {
    set({ isLoadingChats: true });
    try {
      const response = await client.entmoot.getChats(limit);
      set({
        chats: response.chats as ChatSession[],
        isLoadingChats: false,
      });
    } catch (error) {
      console.error('Failed to fetch chats:', error);
      set({ isLoadingChats: false });
    } finally {
      chatFetchPromises.delete(cacheKey);
    }
  })();

  chatFetchPromises.set(cacheKey, fetchPromise);
  return fetchPromise;
};

const singleChatFetchPromises = new Map<string, Promise<ChatSession | null>>();

export const fetchChat = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
) => {
  // Skip API calls during SSR
  if (typeof window === 'undefined') return null;

  if (!chatId) {
    console.warn('No chat ID provided for fetchChat');
    return null;
  }

  if (singleChatFetchPromises.has(chatId)) {
    return singleChatFetchPromises.get(chatId) || null;
  }

  const fetchPromise = (async () => {
    try {
      const chat = (await client.entmoot.getChat(chatId)) as ChatSession;

      set((state) => {
        const updatedChats = state.chats.map((c) =>
          c.chat_id === chatId ? chat : c,
        );

        if (!updatedChats.some((c) => c.chat_id === chatId)) {
          updatedChats.push(chat);
        }

        return {
          chats: updatedChats,
        };
      });

      return chat;
    } catch (error) {
      console.error('Failed to fetch chat:', error);
      return null;
    } finally {
      singleChatFetchPromises.delete(chatId);
    }
  })();

  singleChatFetchPromises.set(chatId, fetchPromise);
  return fetchPromise;
};

/**
 * Put `chat` at the top of the chat list, replacing any entry with the same
 * id. The one place a created chat enters `state.chats`.
 */
export const addChat = (
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chat: ChatSession,
) => {
  set((state) => ({
    chats: [chat, ...state.chats.filter((c) => c.chat_id !== chat.chat_id)],
  }));
};

export const createChat = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  title: string,
  userId?: string,
) => {
  // Skip API calls during SSR - return early without throwing an error
  if (typeof window === 'undefined') {
    console.warn('Cannot create chat during server-side rendering');
    return Promise.reject(
      new Error('Cannot create chat during server-side rendering'),
    );
  }

  try {
    console.debug('Creating new chat:', { title, userId });

    // userId is only a signed-in gate: the server owns the chat as the
    // authenticated principal and is never sent it.
    if (!userId) {
      throw new Error('Cannot create a chat without a signed-in user');
    }

    const newChat = (await client.entmoot.createChat({ title })) as ChatSession;

    addChat(set, newChat);

    return newChat;
  } catch (error) {
    console.error('Failed to create chat:', error);
    throw error;
  }
};

// Start title animation (for SSE-driven title changes)
export const startTitleAnimation = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
  newTitle: string,
) => {
  // Store the new title in animating state instead of updating immediately
  set((state) => ({
    animatingTitles: {
      ...state.animatingTitles,
      [chatId]: newTitle,
    },
  }));
};

export const completeTitleAnimation = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
) => {
  const state = get();
  const newTitle = state.animatingTitles[chatId];

  if (newTitle) {
    const updatedChats = state.chats.map((chat) =>
      chat.chat_id === chatId ? { ...chat, title: newTitle } : chat,
    );

    const updatedAnimatingTitles = { ...state.animatingTitles };
    delete updatedAnimatingTitles[chatId];

    set({
      chats: updatedChats,
      animatingTitles: updatedAnimatingTitles,
    });
  }
};

// Update chat title (for direct user edits - immediate update)
export const updateChatTitle = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
  title: string,
) => {
  // Skip API calls during SSR
  if (typeof window === 'undefined') return;

  try {
    await client.entmoot.updateChat(chatId, { title });

    set((state) => {
      const updatedChats = state.chats.map((chat) =>
        chat.chat_id === chatId ? { ...chat, title } : chat,
      );

      return { chats: updatedChats };
    });
  } catch (error) {
    console.error('Failed to update chat title:', error);
  }
};

// Drop every local trace of a chat: its persisted branch leaf, list row,
// messages, active path and queued submission. Shared by deleteChat and the
// 404 path in fetchMessages so the two can't drift.
const purgeChatLocally = (
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
) => {
  clearActiveLeaf(chatId);
  set((state) => {
    const updatedMessages = { ...state.messages };
    (state.messagesByChat[chatId] || []).forEach((msgId) => {
      delete updatedMessages[msgId];
    });
    const { [chatId]: _, ...remainingMessagesByChat } = state.messagesByChat;
    const { [chatId]: __, ...remainingActivePath } = state.activeMessagePath;
    // Drop the chat's queued submission, or a late terminal event could
    // release the follow-up into the gone chat.
    const { [chatId]: ___, ...remainingQueued } = state.queuedSubmissions ?? {};
    return {
      chats: state.chats.filter((chat) => chat.chat_id !== chatId),
      messages: updatedMessages,
      messagesByChat: remainingMessagesByChat,
      activeMessagePath: remainingActivePath,
      queuedSubmissions: remainingQueued,
    };
  });
};

export const deleteChat = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
) => {
  // Skip API calls during SSR
  if (typeof window === 'undefined') {
    console.warn('Cannot delete chat during server-side rendering');
    return Promise.reject(
      new Error('Cannot delete chat during server-side rendering'),
    );
  }

  try {
    await client.entmoot.deleteChat(chatId);

    purgeChatLocally(set, chatId);
  } catch (error) {
    console.error('Failed to delete chat:', error);
    throw error;
  }
};

// Fetch messages for a specific chat.
//
// Resolves true when the chat's messages are in the store (or the fetch was
// intentionally skipped), false when the fetch failed retryably — callers
// (useChatMessages) retry on false, because on a fresh page load this call
// races auth/workspace readiness and a swallowed failure leaves the chat
// empty until a remount.
export const fetchMessages = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
): Promise<boolean> => {
  try {
    // Skip API calls during SSR
    if (typeof window === 'undefined') return true;

    if (!chatId || chatId === 'new') return true;

    // Skip fetch if we have a pending generation for this chat — the SSE
    // stream will populate messages. Fetching now would return an empty
    // result and wipe the activeMessagePath (race condition).
    const { pendingChatId, isStreaming, currentStreamingId, messagesByChat } = get();
    const streamingThisChat =
      isStreaming && !!currentStreamingId &&
      (messagesByChat[chatId] ?? []).includes(currentStreamingId);
    if (pendingChatId === chatId || streamingThisChat) return true;

    console.debug('Fetching messages for chat:', chatId);
    const chatResponse = await client.entmoot.getChat(chatId);

    if (!chatResponse || !chatResponse.messages) {
      console.error('No messages returned for chat', chatId);
      return false;
    }

    console.log(
      '[FETCH-MESSAGES] Received messages:',
      chatResponse.messages.length,
    );

    console.log('[FETCH-MESSAGES] Importing part-to-event converter...');
    const { convertPartsToEvents } = await import('@/lib/utils/part-to-event');
    console.log('[FETCH-MESSAGES] Part converter imported successfully');

    // Read the persisted branch leaf once, outside the state updater — it's
    // localStorage I/O and must not run inside the set() builder.
    const persistedLeaf = restoreActiveLeaf(chatId);

    // Convert parts to events BEFORE set(): the builder must stay pure, and
    // the flat event list also feeds the side-effect replay after set().
    const messagesById: Record<string, any> = {};
    const chatMessageIds: string[] = [];
    const newEventTimelines: Record<string, any> = {};
    const allConvertedEvents: any[] = [];

    chatResponse.messages.forEach((message) => {
      messagesById[message.message_id] = message;
      chatMessageIds.push(message.message_id);

      // This ensures all parts from the API are rendered with proper event renderers
      if (message.parts && message.parts.length > 0) {
        const events = convertPartsToEvents(message.parts, message.message_id);
        if (events.length > 0) {
          const eventsByType: Record<string, any[]> = {};
          const latestEventByType: Record<string, any> = {};

          events.forEach((event) => {
            const type = event.type;
            if (!eventsByType[type]) {
              eventsByType[type] = [];
            }  // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            eventsByType[type].push(event);
            latestEventByType[type] = event;
          });

          newEventTimelines[message.message_id] = {
            events,  // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            eventsByType,
            latestEventByType,  // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
          };
          allConvertedEvents.push(...events);
          console.log(
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            `[PARTS-TO-EVENTS] Created ${events.length} events from parts for message ${message.message_id}`,
            events,
          );
        }
      }
    });

    set((state) => {
      let messagePath: string[] = [];

      // Prefer the branch the analyst was last viewing: walk parent links
      // from the persisted leaf up to its root, building the path forward
      // with unshift. This restores the exact selected branch across reload —
      // including older branches the user navigated back to via the sibling
      // arrows. Falls through to the newest-branch heuristic below if
      // no leaf is stored or it's stale.
      if (persistedLeaf && messagesById[persistedLeaf]) {
        const visited = new Set<string>();
        let cursor: string | null | undefined = persistedLeaf;
        // visited guards against a malformed parent cycle in the data.
        while (cursor && messagesById[cursor] && !visited.has(cursor)) {
          messagePath.unshift(cursor);
          visited.add(cursor);
          cursor = messagesById[cursor].parent_id;
        }
      }

      if (messagePath.length === 0 && chatResponse.messages.length > 0) {
        // Find root messages (those without parents or with parents outside the chat)
        const rootMessages = chatResponse.messages
          .filter(
            (msg) => !msg.parent_id || !chatMessageIds.includes(msg.parent_id),
          )
          .sort(
            (a, b) =>
              new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime(),
          );

        if (rootMessages.length > 0) {
          // Start with the newest root message. When a response is
          // regenerated (or an edited message re-run), the new branch is
          // created as a sibling and stored alongside the old one. The
          // active path must follow the latest branch at every fork so that
          // a refresh shows the regenerated conversation, not the original
          // interrupted one. Older branches remain reachable via the
          // sibling navigation arrows, which recompute the path on demand.
          const currentMessage = rootMessages[0];

          // Track IDs that have already been included to prevent duplicates
          const seenMessageIds = new Set<string>([currentMessage.message_id]);

          // Helper function to get the latest-branch descendant chain with
          // duplicate prevention. At each fork we take only the newest child
          // and descend into it, rather than concatenating every branch.
          const getDescendantTree = (parentId: string): string[] => {
            const children = chatResponse.messages
              .filter((msg) => msg.parent_id === parentId)
              .sort(
                (a, b) =>
                  new Date(b.timestamp).getTime() -
                  new Date(a.timestamp).getTime(),
              );

            for (const child of children) {
              // Follow the newest not-yet-seen child and stop — siblings are
              // alternate branches, not continuations of this conversation.
              if (!seenMessageIds.has(child.message_id)) {
                seenMessageIds.add(child.message_id);
                return [
                  child.message_id,
                  ...getDescendantTree(child.message_id),
                ];
              }
            }
            return [];
          };

          messagePath = [
            currentMessage.message_id,
            ...getDescendantTree(currentMessage.message_id),
          ];

          messagePath = messagePath.filter(
            (id, index) => messagePath.indexOf(id) === index,
          );
        }
      }

      // Preserve existing active path if we have streaming messages
      const currentPath = state.activeMessagePath[chatId] || [];
      const isStreaming = state.isStreaming && state.currentStreamingId;
      const hasStreamingMessage =
        isStreaming && currentPath.includes(state.currentStreamingId || '');

      // Preserve the client-only optimistic message — the pending-* user
      // message doesn't persist to chat history until the server assigns a
      // real id, so it only exists in client state. Without this, a refetch
      // racing the submit wipes the just-typed message and it appears to
      // "vanish" from the chat. We identify it by ID prefix (pending-*) and
      // append it to the path/index after the backend's messages. It is the
      // only client-only message in the path, so only pending-* needs this.
      const syntheticIds = currentPath.filter((id) =>
        id.startsWith('pending-'),
      );
      const syntheticById: Record<string, any> = {};
      const syntheticInChat: string[] = [];
      for (const id of syntheticIds) {
        const msg = state.messages[id];
        if (msg) {
          syntheticById[id] = msg;
          syntheticInChat.push(id);
        }
      }

      // Use existing path if streaming, otherwise use the computed path
      // with the optimistic pending message appended (preserving order).
      const finalMessagePath = hasStreamingMessage
        ? currentPath
        : [...messagePath, ...syntheticIds.filter((id) => !messagePath.includes(id))];

      const finalChatMessageIds = [
        ...chatMessageIds,
        ...syntheticInChat.filter((id) => !chatMessageIds.includes(id)),
      ];

      console.debug('Active path decision:', {
        chatId,
        isStreaming,
        currentStreamingId: state.currentStreamingId,
        hasStreamingMessage,
        currentPathLength: currentPath.length,
        computedPathLength: messagePath.length,
        syntheticPreserved: syntheticIds.length,
        usingExistingPath: hasStreamingMessage,
      });

      return {
        messages: { ...state.messages, ...syntheticById, ...messagesById },
        messagesByChat: {
          ...state.messagesByChat,
          [chatId]: finalChatMessageIds,
        },
        activeMessagePath: {
          ...state.activeMessagePath,
          [chatId]: finalMessagePath,
        },
        // This ensures parts from the API are available for rendering
        eventTimeline: {
          ...state.eventTimeline,
          ...newEventTimelines,
        },
      };
    });

    // Repopulate side-effect stores (artifacts, citations, sidebar docs)
    // from the persisted parts — the same handlers the live SSE stream uses,
    // gated for replay (idempotent, no viewport auto-open, no notifications).
    if (allConvertedEvents.length > 0) {
      const { replayPersistedEvents } = await import(
        '@/lib/store/message/message-handlers'
      );
      replayPersistedEvents(get, set, allConvertedEvents);
    }
    return true;
  } catch (error) {
    if (isGone(error)) {
      // The chat genuinely doesn't exist — retrying won't change that.
      // Forget it locally and mark it missing so the viewport recovers to
      // the list; the list's next fetch confirms it is gone server-side.
      purgeChatLocally(set, chatId);
      set((state) => ({
        missingChatIds: { ...(state.missingChatIds ?? {}), [chatId]: true },
      }));
      return true;
    }
    console.error('Failed to fetch messages:', error);
    return false;
  }
};

export const clearChatMessages = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
) => {
  set((state) => {
    const chatMessageIds = state.messagesByChat[chatId] || [];

    const updatedMessages = { ...state.messages };
    chatMessageIds.forEach((messageId) => {
      delete updatedMessages[messageId];
    });

    const { [chatId]: _, ...remainingMessagesByChat } = state.messagesByChat;

    const { [chatId]: __, ...remainingActivePaths } = state.activeMessagePath;

    // Drop the chat's queued submission — nothing left to follow.
    const { [chatId]: ___, ...remainingQueued } =
      state.queuedSubmissions ?? {};

    return {
      messages: updatedMessages,
      messagesByChat: remainingMessagesByChat,
      activeMessagePath: remainingActivePaths,
      queuedSubmissions: remainingQueued,
    };
  });
};
