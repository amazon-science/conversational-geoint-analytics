import { create, type UseBoundStore, type StoreApi } from 'zustand';
import { MessageState } from '@/lib/store/message/message-types';
import { MessagePart } from '@/lib/types';
import { storeRegistry, listenerRegistry } from '@/lib/store/core-registry';
import { restoreFromLocalStorage } from '@/lib/utils/storage';
import { env } from '@/lib/env';

if (!env.isProductionBuild) {
  import('./debug-logs').catch((err) =>
    console.log('Debug utilities not loaded:', err),
  );
}

import {
  initializeHandlers,
  interruptStream,
  interruptChat,
  checkAndResumeActiveGenerations,
} from '@/lib/store/message/message-handlers';
import {
  updateMessageContent,
  updateMessageStatus,
  appendToMessage,
  setActiveMessagePath,
  getMessageChildren,
  getMessageSiblings,
  navigateMessageBranch,
  editMessage as editMessageCore,
  regenerateMessage as regenerateMessageCore,
  messageHasNextSibling,
  messageHasPreviousSibling,
  addDocumentToMessage,
  startMessageGeneration as startMessageGenerationCore,
  clearMessages,
} from './message-core';
import {
  fetchChats,
  fetchChat,
  createChat,
  addChat,
  updateChatTitle,
  startTitleAnimation,
  completeTitleAnimation,
  deleteChat,
  fetchMessages,
  clearChatMessages,
} from './chat-slice';
import {
  addEventToTimeline,
  getEventTimeline,
  getEventsByType,
} from './message-handlers'; // Timeline functions moved to message-handlers
import {
  enqueueQueuedSubmission,
  updateQueuedSubmissionStatus,
  releaseQueuedSubmission,
  dequeueQueuedSubmission,
  reconcileQueuedSubmission,
} from './queued-submission';

const eventCleanupFunctions: Array<() => void> = [];

const safeAddEventListener = (
  target: EventTarget,
  event: string,
  handler: EventListenerOrEventListenerObject,
): void => {
  target.addEventListener(event, handler);

  eventCleanupFunctions.push(() => {
    target.removeEventListener(event, handler);
    console.debug(`Removed event listener for ${event}`);
  });

  console.debug(
    `Added event listener for ${event} (total active: ${eventCleanupFunctions.length})`,
  );
};

const cleanupAllEventListeners = (): void => {
  while (eventCleanupFunctions.length > 0) {
    const cleanup = eventCleanupFunctions.pop();
    if (cleanup) cleanup();
  }
  console.debug('All event listeners cleaned up');
};

// Create or reuse the message store - done outside of conditionals to avoid export errors
let messageStore: UseBoundStore<StoreApi<MessageState>>;

const existingStore = storeRegistry.getStoreInstance();
if (existingStore) {
  console.debug('Reusing existing message store instance');
  messageStore = existingStore as UseBoundStore<StoreApi<MessageState>>;
} else {
  console.debug('Creating new message store instance');

  messageStore = storeRegistry.registerStoreInstance(
    create<MessageState>((set, get) => {
      if (typeof window !== 'undefined') {
        listenerRegistry.registerAuthLogoutListener();

        const logoutHandler = () => {
          console.debug('Auth logout detected, clearing state');
          // Safe to use get() here since the store is already initialized
          get().clearMessages();
          console.debug('State cleared due to logout');
        };

        safeAddEventListener(window, 'auth:logout', logoutHandler);
      }

      return {
        messages: {},
        messagesByChat: {},
        activeMessagePath: {},
        isStreaming: false,
        currentStreamingId: null,
        pendingChatId: null,
        pendingContent: null,
        pendingParentId: null,
        pendingOptimisticId: null,
        pendingRegenerateRequestId: null,
        error: null,
        chats: [],
        isLoadingChats: false,
        animatingTitles: {},
        missingChatIds: {},
        queuedSubmissions: {},
        handlersInitialized: false,
        messageStatus: {},
        messageMetadata: {},
        usageStats: {},

        chatDocuments: {},
        chatCitations: {},
        chatMetadata: {},

        notifications: [],
        notificationPreferences: {
          showInactive: true,
          showErrors: true,
          showDocuments: true,
        },

        contentEventBuffer: {},
        documentEventBuffer: {},
        bufferTimeouts: {},
        bufferStats: {
          totalEvents: 0,
          bufferedEvents: 0,
          immediateEvents: 0,
        },

        researchProgress: {},

        eventTimeline: {},

        lastEventSequence: restoreFromLocalStorage('lastEventSequence', {}),
        activeGenerations: restoreFromLocalStorage(
          'activeGenerations',
          new Set<string>(),
        ),
        activeGenerationChats: restoreFromLocalStorage(
          'activeGenerationChats',
          {},
        ),

        fetchChats: (client, userId, limit) => fetchChats(client, get, set, userId, limit),
        fetchChat: (client, chatId) => fetchChat(client, get, set, chatId),
        createChat: (client, title, userId) => createChat(client, get, set, title, userId),
        addChat: (chat) => addChat(set, chat),
        updateChatTitle: (client, chatId, title) =>
          updateChatTitle(client, get, set, chatId, title),
        startTitleAnimation: (chatId, newTitle) =>
          startTitleAnimation(get, set, chatId, newTitle),
        completeTitleAnimation: (chatId) =>
          completeTitleAnimation(get, set, chatId),
        deleteChat: (client, chatId) => deleteChat(client, get, set, chatId),
        fetchMessages: (client, chatId) => fetchMessages(client, get, set, chatId),
        checkAndResumeActiveGenerations: (client, chatId) =>
          checkAndResumeActiveGenerations(client, chatId, get, set),

        startMessageGeneration: (client, chatId, content, parentId, options) =>
          startMessageGenerationCore(
            client, get, set, chatId, content, parentId, options,
          ),
        initializeHandlers: () => initializeHandlers(get, set),
        interruptStream: () => interruptStream(get, set),
        interruptChat: (chatId: string) => interruptChat(chatId, get, set),

        updateMessageContent: (messageId, content) =>
          updateMessageContent(get, set, messageId, content),
        updateMessageStatus: (messageId, status) =>
          updateMessageStatus(get, set, messageId, status),
        appendToMessage: (messageId, contentDelta) =>
          appendToMessage(get, set, messageId, contentDelta),
        setActiveMessagePath: (chatId, messageIds) =>
          setActiveMessagePath(get, set, chatId, messageIds),
        navigateMessageBranch: (chatId, messageId, direction) =>
          navigateMessageBranch(get, set, chatId, messageId, direction),
        addDocumentToMessage: (messageId, documentEvent) =>
          addDocumentToMessage(get, set, messageId, documentEvent),

        getMessageChildren: (messageId) => getMessageChildren(get, messageId),
        getMessageSiblings: (messageId) => getMessageSiblings(get, messageId),
        messageHasNextSibling: (messageId) =>
          messageHasNextSibling(get, messageId),
        messageHasPreviousSibling: (messageId) =>
          messageHasPreviousSibling(get, messageId),

        editMessage: (client, messageId, newContent) => {
          const startMsgGen = (
            chatId: string,
            content: string | MessagePart[] | any[],
            parentId?: string | null,
          ) => startMessageGenerationCore(client, get, set, chatId, content, parentId);
          return editMessageCore(
            get,
            set,
            startMsgGen,
            messageId,
            newContent,
          );
        },
        regenerateMessage: (client, messageId) => {
          const startMsgGen = (
            chatId: string,
            content: string | MessagePart[] | any[],
            parentId?: string | null,
            options?: { regenerateRequestId?: string },
          ) =>
            startMessageGenerationCore(
              client, get, set, chatId, content, parentId, options,
            );
          return regenerateMessageCore(
            get,
            set,
            startMsgGen,
            messageId,
          );
        },

        updateResearchProgress: (messageId, phase, isResearching = true) => {
          set((state) => ({
            researchProgress: {
              ...state.researchProgress,
              [messageId]: {
                isResearching,
                phase,
                completedAt:
                  phase === 'complete' ? new Date().toISOString() : null,
                totalPhases:
                  (state.researchProgress[messageId]?.totalPhases || 0) +
                  (phase !== state.researchProgress[messageId]?.phase ? 1 : 0),
              },
            },
          }));
        },
        completeResearch: (messageId) => {
          set((state) => ({
            researchProgress: {
              ...state.researchProgress,
              [messageId]: {
                ...state.researchProgress[messageId],
                isResearching: false,
                phase: 'complete',
                completedAt: new Date().toISOString(),
              },
            },
          }));
        },
        isMessageResearching: (messageId) => {
          const state = get();
          return state.researchProgress[messageId]?.isResearching || false;
        },
        getResearchPhase: (messageId) => {
          const state = get();
          return state.researchProgress[messageId]?.phase || null;
        },

        addEventToTimeline: (event) => addEventToTimeline(get, set, event),
        getEventTimeline: (responseId) => getEventTimeline(get, responseId),
        getEventsByType: (responseId, eventType) =>
          getEventsByType(get, responseId, eventType),

        getChatDocuments: (chatId) => get().chatDocuments[chatId] || [],
        getChatCitations: (chatId) => get().chatCitations[chatId] || [],

        enqueueQueuedSubmission: (chatId, submission, client) => {
          const accepted = enqueueQueuedSubmission(get, set, chatId, submission);
          if (accepted) {
            // Reconcile immediately: if the followed execution terminated
            // while attachments were uploading, run the same guarded
            // release so the item cannot be stranded.
            reconcileQueuedSubmission(get, set, chatId, client);
          }
          return accepted;
        },
        updateQueuedSubmissionStatus: (chatId, status, error) =>
          updateQueuedSubmissionStatus(get, set, chatId, status, error),
        releaseQueuedSubmission: (chatId, executionId) => {
          void releaseQueuedSubmission(get, set, chatId, executionId);
        },
        dequeueQueuedSubmission: (chatId) =>
          dequeueQueuedSubmission(get, set, chatId),

        markNotificationRead: (notificationId) => {
          set((state) => ({
            notifications: state.notifications.map((n) =>
              n.id === notificationId ? { ...n, read: true } : n,
            ),
          }));
        },
        markAllNotificationsRead: () => {
          set((state) => ({
            notifications: state.notifications.map((n) => ({
              ...n,
              read: true,
            })),
          }));
        },
        clearNotificationsForChat: (chatId) => {
          set((state) => ({
            notifications: state.notifications.filter(
              (n) => n.chatId !== chatId,
            ),
          }));
        },
        updateNotificationPreferences: (preferences) => {
          set((state) => ({
            notificationPreferences: {
              ...state.notificationPreferences,
              ...preferences,
            },
          }));
        },

        clearMessages: () => {
          // Clean up event listeners when clearing messages to prevent memory leaks
          cleanupAllEventListeners();
          clearMessages(set);
        },
        clearChatMessages: (chatId) => clearChatMessages(get, set, chatId),
      };
    }),
  );
}

export const useMessageStore = messageStore;
