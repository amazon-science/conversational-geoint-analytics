import { MessageStatus, Message, MessagePart, ChatSession } from '@/lib/types';
import {
  ContentEvent,
  DocumentEvent,
  StreamingEvent,
  CitationEvent,
} from '@/lib/services/streaming-types';
import type { FangornClient } from '@fangorn/core';

export interface EventTimeline {
  events: StreamingEvent[]; // All events in chronological order
  eventsByType: Record<string, StreamingEvent[]>; // Events grouped by type
  latestEventByType: Record<string, StreamingEvent>; // Most recent event of each type
}

export interface EventTimelineState {
  [responseId: string]: EventTimeline; // Timeline data indexed by message ID
}

// One full queued follow-up submission per chat. Lives in browser
// session memory only (zustand store) — never persisted, never restored and
// auto-sent after a browser restart.
export type QueuedSubmissionStatus = 'queued' | 'editing' | 'sending' | 'failed';

export interface QueuedSubmission {
  /** Fully-built message parts: uploaded image/document references + text. */
  parts: MessagePart[];
  /** Parent response id captured at enqueue time (fallback for dispatch). */
  parentId: string | null;
  /**
   * Execution whose terminal response_end releases this item. Null when the
   * user queued during the submit race — bound to the real execution id as
   * soon as the submission returns (message-core).
   */
  followsExecutionId: string | null;
  status: QueuedSubmissionStatus;
  error?: string;
}

export interface Notification {
  id: string; // Unique identifier for the notification
  eventType: string; // Type of event that triggered the notification
  chatId?: string; // Chat ID associated with the notification
  responseId?: string; // Response ID associated with the notification
  message: string; // User-friendly notification message
  timestamp: string; // When the notification was created
  read: boolean; // Whether the notification has been read
}

export interface MessageState {
  messages: Record<string, Message>; // All messages indexed by ID
  messagesByChat: Record<string, string[]>; // Message IDs indexed by chat ID
  activeMessagePath: Record<string, string[]>; // Message paths by chat ID (thread history)
  isStreaming: boolean;
  currentStreamingId: string | null;
  pendingChatId: string | null;
  pendingContent: string | MessagePart[] | any[] | null;
  pendingParentId: string | null;
  pendingOptimisticId: string | null; // Temp id of the optimistic user message (swapped at response_start)
  pendingRegenerateRequestId: string | null; // Existing request id of an in-flight regenerate submission (click guard; cleared when submission resolves)
  error: string | null;
  handlersInitialized: boolean;
  messageStatus: Record<string, string>;
  messageMetadata: Record<string, Record<string, any>>; // Additional metadata by message ID
  usageStats: Record<string, Record<string, any>>; // Usage statistics by message ID

  // Event buffering for race condition handling
  contentEventBuffer: Record<string, ContentEvent[]>; // messageId → buffered content events
  documentEventBuffer: Record<string, DocumentEvent[]>; // messageId → buffered document events
  bufferTimeouts: Record<string, NodeJS.Timeout>; // cleanup timers for buffered events
  bufferStats: {
    totalEvents: number;
    bufferedEvents: number;
    immediateEvents: number;
  };

  researchProgress: Record<
    string,
    {
      isResearching: boolean;
      phase:
        | 'start'
        | 'planning'
        | 'searching'
        | 'evaluating'
        | 'analyzing'
        | 'complete'
        | null;
      completedAt: string | null;
      totalPhases: number; // Total research phases completed
    }
  >;

  eventTimeline: EventTimelineState; // Event timelines indexed by message ID

  // Stream resume state (for handling disconnections)
  lastEventSequence: Record<string, number>; // response_id → last sequence number seen
  activeGenerations: Set<string>; // response_ids currently streaming
  activeGenerationChats: Record<string, string>; // response_id → chat_id mapping

  chatDocuments: Record<string, DocumentEvent[]>; // Documents indexed by chat ID
  chatCitations: Record<string, CitationEvent[]>; // Citations indexed by chat ID
  chatMetadata: Record<string, Record<string, any>>; // Additional metadata by chat ID

  notifications: Notification[];
  notificationPreferences: {
    showInactive: boolean; // Show notifications for inactive chats
    showErrors: boolean;
    showDocuments: boolean;
  };

  chats: ChatSession[];
  isLoadingChats: boolean;
  animatingTitles: Record<string, string>; // Chat ID -> new title being animated
  // Chats whose GET returned 404 (deleted elsewhere). The chat viewport
  // reads this to recover to the list instead of showing an empty pane.
  missingChatIds: Record<string, true>;

  // One full queued follow-up submission per chat, keyed by chat ID.
  // Owned by the store (not a component) so it survives viewport
  // unmount/remount. Session memory only — never persisted.
  queuedSubmissions: Record<string, QueuedSubmission>;

  startMessageGeneration: (
    client: FangornClient,
    chatId: string,
    content: string | MessagePart[] | any[],
    parentId?: string | null,
    options?: { regenerateRequestId?: string },
  ) => Promise<void>;
  /** Resolves false when the fetch failed retryably (see chat-slice). */
  fetchMessages: (client: FangornClient, chatId: string) => Promise<boolean>;
  checkAndResumeActiveGenerations: (client: FangornClient, chatId: string) => void;
  updateMessageContent: (messageId: string, content: string) => void;
  updateMessageStatus: (messageId: string, status: MessageStatus) => void;
  appendToMessage: (messageId: string, contentDelta: string) => void;
  setActiveMessagePath: (chatId: string, messageIds: string[]) => void;
  navigateMessageBranch: (
    chatId: string,
    messageId: string,
    direction: 'next' | 'previous',
  ) => void;
  getMessageChildren: (messageId: string) => string[];
  getMessageSiblings: (messageId: string) => string[];

  fetchChats: (client: FangornClient, userId?: string, limit?: number) => Promise<void>;
  fetchChat: (client: FangornClient, chatId: string) => Promise<ChatSession | null>;
  createChat: (client: FangornClient, title: string, userId?: string) => Promise<ChatSession>;
  /** Put a created chat at the top of the list (replacing a same-id entry). */
  addChat: (chat: ChatSession) => void;
  updateChatTitle: (client: FangornClient, chatId: string, title: string) => Promise<void>;
  deleteChat: (client: FangornClient, chatId: string) => Promise<void>;

  startTitleAnimation: (chatId: string, newTitle: string) => void;
  completeTitleAnimation: (chatId: string) => void;

  initializeHandlers: () => void;
  interruptStream: () => void;
  interruptChat: (chatId: string) => void;

  editMessage: (client: FangornClient, messageId: string, newContent: string) => Promise<void>;
  regenerateMessage: (client: FangornClient, messageId: string) => Promise<void>;

  updateResearchProgress: (
    messageId: string,
    phase:
      | 'start'
      | 'planning'
      | 'searching'
      | 'evaluating'
      | 'analyzing'
      | 'complete',
    isResearching?: boolean,
  ) => void;
  completeResearch: (messageId: string) => void;
  isMessageResearching: (messageId: string) => boolean;
  getResearchPhase: (
    messageId: string,
  ) =>
    | 'start'
    | 'planning'
    | 'searching'
    | 'evaluating'
    | 'analyzing'
    | 'complete'
    | null;

  messageHasNextSibling: (messageId: string) => boolean;
  messageHasPreviousSibling: (messageId: string) => boolean;
  addDocumentToMessage: (
    messageId: string,
    documentEvent: DocumentEvent,
  ) => void;

  clearMessages: () => void;
  clearChatMessages: (chatId: string) => void;

  addEventToTimeline: (event: StreamingEvent) => void;
  getEventTimeline: (responseId: string) => EventTimeline | null;
  getEventsByType: (responseId: string, eventType: string) => StreamingEvent[];

  getChatDocuments: (chatId: string) => DocumentEvent[];
  getChatCitations: (chatId: string) => CitationEvent[];

  // Queued submission actions
  /**
   * Enqueue one full submission for the chat. Returns false (and leaves the
   * existing item untouched) when the chat already has a queued submission —
   * callers surface visible feedback; the store never silently replaces.
   * On success it immediately reconciles: if the followed execution's
   * terminal event arrived while attachments were uploading, the same
   * guarded release runs so the item cannot be stranded.
   */
  enqueueQueuedSubmission: (
    chatId: string,
    submission: QueuedSubmission,
    client?: FangornClient,
  ) => boolean;
  /** Patch the queued item's status (and optional error). No-op when absent. */
  updateQueuedSubmissionStatus: (
    chatId: string,
    status: QueuedSubmissionStatus,
    error?: string,
  ) => void;
  /**
   * Guarded release: dispatch a `queued` item for `chatId` whose
   * followsExecutionId matches `executionId` (or is null — queued during the
   * submit race and never bound) through the normal submission path. Exactly
   * once per item: the transition to `sending` happens synchronously before
   * dispatch, so duplicate terminal events find nothing to release. Items in
   * `editing`/`sending`/`failed` states are never auto-released.
   */
  releaseQueuedSubmission: (chatId: string, executionId: string | null) => void;
  /** Explicit dequeue/cancel: drop the chat's queued submission entirely. */
  dequeueQueuedSubmission: (chatId: string) => void;

  markNotificationRead: (notificationId: string) => void;
  markAllNotificationsRead: () => void;
  clearNotificationsForChat: (chatId: string) => void;
  updateNotificationPreferences: (
    preferences: Partial<MessageState['notificationPreferences']>,
  ) => void;
}
