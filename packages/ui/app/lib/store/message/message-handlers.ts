// lib/store/message-handlers.ts
import { MessageState } from '@/lib/store/message/message-types';
import { handlerRegistry } from '@/lib/store/core-registry';
import {
  StreamingEvent,
  ContentEvent,
  ReasoningEvent,
  ResponseStartEvent,
  ResponseEndEvent,
  StatusEvent,
  ErrorEvent,
  ToolCallEvent,
  ToolReturnEvent,
  MetadataEvent,
  DocumentEvent,
  CitationEvent,
  UIActionEvent,
} from '@/lib/services/streaming-types';
import {
  getStreamControl,
  setStreamControl,
  updateStreamControl,
  clearStreamControl,
  getAllActiveStreams,
  getCurrentClient,
  type StreamControl,
} from '@/lib/store/message/sse-abort';
import {
  consumeExecutionStream,
  handleGuarded,
  isLeadTerminalEvent,
} from '@/lib/store/message/execution-stream';
import { toast } from '@/components/ui/use-toast';
import {
  enqueueUIAction,
  clearUIActionQueue,
} from '@/lib/store/ui-action-apply';
import { releaseQueuedSubmission } from '@/lib/store/message/queued-submission';
import type { FangornClient } from '@fangorn/core';
import { generateUUID } from '@fangorn/core';
import { Message, MessagePart } from '@/lib/types';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useCitationStore } from '@/lib/store/citation-slice';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { openChatId } from '@/lib/store/open-chat';
import { handleUIAction } from '@/lib/store/ui-action-handler';
import { useViewportStore } from '@/lib/store/viewport-slice';
// Import toast function from use-toast for notifications
import { showResponseCompletedToast } from '@/lib/services/notification-service';
// Import utilities
import { getEventId } from '@/lib/utils/event-utils';
import { artifactKindFromMime } from '@/lib/utils/artifact-mime';
import { persistActiveLeaf, persistToLocalStorage } from '@/lib/utils/storage';
import { toErrorEventFields } from '@/lib/utils/error-fields';
import { CallTracker } from '@/lib/utils/call-tracker';
// Import handler registry for auto-discovery
import { getEventHandler } from './event-handler-registry';
// Import streaming event bus for plugin subscriptions
import { emitStreamingEvent } from './streaming-event-bus';

// Keep track of processed event IDs to avoid duplicates
const processedEvents = new Set<string>();

// ============================================================================
// Replay context
// ============================================================================
// When persisted message parts are re-dispatched through handlers on chat
// reload (replayPersistedEvents), handlers must repopulate side-effect stores
// without live-stream effects (viewport auto-open, notifications, re-render
// pokes). Handlers are synchronous, so a module-level depth counter is
// race-free.
let replayDepth = 0;

export const isReplaying = (): boolean => replayDepth > 0;

export function withReplay(fn: () => void): void {
  replayDepth++;
  try {
    fn();
  } finally {
    replayDepth--;
  }
}

/**
 * Re-dispatch persisted message parts (converted to events) through the
 * side-effect handlers so stores repopulate on chat reload exactly as they
 * did live: artifacts from SaveArtifact tool returns, the citation store,
 * and the chat sidebar document/citation maps.
 *
 * Deliberately NOT routed through handleStreamingEvent — the timeline is
 * already built by fetchMessages, sequence-dedup state must not be polluted
 * with part indices, and notifications must not re-fire for history. Only a
 * whitelist of side-effect handlers runs, each idempotent so fetchMessages
 * can replay on every chat navigation:
 * - tool_return  → onToolReturnEvent (toolReturns dedupe by tool_id;
 *                  artifact stub upsert without viewport auto-open)
 * - citation     → onCitationEvent (citation store dedupe; no re-render
 *                  poke) + sidebar chatCitations
 * - document     → sidebar chatDocuments only (the document part itself is
 *                  already in message.parts from the fetch)
 * Skipped: content/reasoning/error (already in parts), tool_call (rendered
 * from the timeline).
 */
export function replayPersistedEvents(
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  events: StreamingEvent[],
): void {
  withReplay(() => {
    for (const event of events) {
      try {
        switch (event.type) {
          case 'tool_return':
            onToolReturnEvent(get, set, event as ToolReturnEvent);
            break;
          case 'citation':
            onCitationEvent(get, set, event as CitationEvent);
            routeToChatContext(get, set, event);
            break;
          case 'document':
            routeToChatContext(get, set, event);
            break;
          default:
            break;
        }
      } catch (error) {
        // One bad historical part must not break the rest of the reload.
        console.error('Replay of persisted event failed', { event, error });
      }
    }
  });
}

// Track recent resume requests to prevent double-calling (e.g., from React StrictMode)
const resumeCallTracker = new CallTracker();

// ============================================================================
// Event Timeline Management Functions
// ============================================================================

/**
 * Add a streaming event to the timeline
 * Moved from event-timeline-core.ts
 */
export function addEventToTimeline(
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void {
  const { response_id: responseId, type } = event;

  set((state: MessageState) => {
    // Get existing timeline or create new one
    const timeline = state.eventTimeline[responseId] || {
      events: [],
      eventsByType: {},
      latestEventByType: {},
    };

    // Add to chronological list
    const events = [...timeline.events, event];

    // Add to type-specific list
    const typeEvents = [...(timeline.eventsByType[type] || []), event];

    return {
      eventTimeline: {
        ...state.eventTimeline,
        [responseId]: {
          events,
          eventsByType: {
            ...timeline.eventsByType,
            [type]: typeEvents,
          },
          latestEventByType: {
            ...timeline.latestEventByType,
            [type]: event,
          },
        },
      },
    } as Partial<MessageState>;
  });
}

/**
 * Get the event timeline for a specific message
 * Moved from event-timeline-core.ts
 */
export function getEventTimeline(
  get: () => MessageState,
  responseId: string,
): ReturnType<MessageState['getEventTimeline']> {
  return get().eventTimeline[responseId] || null;
}

/**
 * Get events of a specific type for a message
 * Moved from event-timeline-core.ts
 */
export function getEventsByType(
  get: () => MessageState,
  responseId: string,
  eventType: string,
): StreamingEvent[] {
  const timeline = get().eventTimeline[responseId];
  if (!timeline) return [];

  return timeline.eventsByType[eventType] || [];
}

/**
 * Checks if a chat is currently in focus based on message ID.
 *
 * "In focus" = some chat viewport (in the workspace layout or floating)
 * is currently SHOWING that chat. The previous URL-based check returned
 * true on every path, so unfocused-chat signals (response-completed
 * toast, app-level notification routing) could never fire.
 *
 * Indeterminate states (unknown message, no chat_id, SSR) default to
 * focused — never spam toasts when we can't tell.
 *
 * @param responseId The response ID to check
 * @returns boolean True if the chat containing this message is in focus
 */
export function isChatInFocus(responseId: string): boolean {
  const state = useMessageStore.getState();
  const message = state.messages[responseId];
  if (!message) return true;

  const chatId = message.chat_id;
  if (!chatId) return true;
  if (typeof window === 'undefined') return true;

  const { layout, floatingViewport } = useViewportStore.getState();

  const showsChat = (node: unknown): boolean => {
    if (!node || typeof node !== 'object') return false;
    const n = node as Record<string, unknown>;
    if (n.type === 'viewport' && n.viewport === 'chat') {
      return (n.state as Record<string, unknown> | undefined)?.chatId === chatId;
    }
    if (Array.isArray(n.children)) {
      return n.children.some(showsChat);
    }
    return false;
  };

  if (showsChat(layout)) return true;
  if (
    floatingViewport?.type === 'chat' &&
    (floatingViewport.state as Record<string, unknown> | undefined)?.chatId === chatId
  ) {
    return true;
  }
  return false;
}

/**
 * Gets a user-friendly notification message for an event
 * @param event The streaming event
 * @returns string Notification message
 */
function getNotificationMessage(event: StreamingEvent): string {
  switch (event.type) {
    case 'document':
      return `New document: ${(event as DocumentEvent).title || 'Document'}`;
    case 'citation':
      return `New citation: ${(event as CitationEvent).document_title || 'Source'}`;
    case 'error':
      return `Error: ${(event as ErrorEvent).message || 'An error occurred'}`;
    case 'status':
      return `Status: ${(event as StatusEvent).status}${(event as StatusEvent).message ? `: ${(event as StatusEvent).message}` : ''}`;
    default:
      return `New ${event.type} event`;
  }
}

/**
 * Determines which contexts should receive this event
 * @param event The streaming event
 * @returns Object with context flags
 */
function determineEventContexts(event: StreamingEvent) {
  const contexts = {
    message: false, // events shown inline in messages
    chat: false, // events shown in chat context (sidebar)
    app: false, // events that need app-wide notification
  };

  switch (event.type) {
    case 'content':
    case 'reasoning':
    case 'tool_call':
    case 'tool_return':
      contexts.message = true;
      break;
    case 'citation':
      contexts.message = true;
      contexts.chat = true; // May want to show in sidebar too
      break;
    case 'document':
      contexts.message = true;
      contexts.chat = true; // Show in sidebar
      break;
    case 'status':
      contexts.message = true;
      // If status is important, show app-wide
      if ((event as StatusEvent).status === 'error') {
        contexts.app = true;
      }
      break;
    case 'error':
      contexts.message = true;
      contexts.app = true; // Always show errors app-wide
      break;
    case 'note':
      // Notes live on the server-side research board — nothing renders them,
      // so no context claims the event (and no notification is raised).
      break;
    default:
      contexts.message = true; // Default to message context
      break;
  }

  // Special case: if chat is not in focus, route to app for notification
  if (contexts.message && !isChatInFocus(event.response_id)) {
    contexts.app = true;
  }

  return contexts;
}

/**
 * Routes an event to the message context
 * @param get State getter function
 * @param set State setter function
 * @param event The streaming event
 */
function routeToMessageContext(
  _get: () => MessageState,
  _set: (state: Partial<MessageState>) => void,
  _event: StreamingEvent,
): void {
  // Most message context routing is handled by the existing type handlers
  // This is primarily here for future expansion
}

/**
 * Routes an event to the chat context (e.g., sidebar)
 * @param get State getter function
 * @param set State setter function
 * @param event The streaming event
 */
function routeToChatContext(
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void {
  // Get chat ID - either directly from event or from the associated message
  const chatId =
    'chat_id' in event
      ? (event as any).chat_id
      : get().messages[event.response_id]?.chat_id;

  if (!chatId) return;

  // Handle document events for the sidebar (dedupe by document_id — replay
  // re-routes persisted parts on every chat navigation)
  if (event.type === 'document') {
    const doc = event as DocumentEvent;
    set((state: MessageState) => {
      const existing = state.chatDocuments?.[chatId] || [];
      if (
        doc.document_id &&
        existing.some((d) => d.document_id === doc.document_id)
      ) {
        return {} as Partial<MessageState>;
      }
      return {
        chatDocuments: {
          ...(state.chatDocuments || {}),
          [chatId]: [...existing, doc],
        },
      } as Partial<MessageState>;
    });
  }

  // Handle citation events for the sidebar
  if (event.type === 'citation') {
    // Add citation to chat context if it has document info
    const citation = event as CitationEvent;
    if (citation.document_id) {
      set((state: MessageState) => {
        const existing = state.chatCitations?.[chatId] || [];
        if (
          citation.citation_id &&
          existing.some((c) => c.citation_id === citation.citation_id)
        ) {
          return {} as Partial<MessageState>;
        }
        return {
          chatCitations: {
            ...(state.chatCitations || {}),
            [chatId]: [...existing, citation],
          },
        } as Partial<MessageState>;
      });
    }
  }
}

/**
 * Routes an event to the application context (notifications)
 * @param get State getter function
 * @param set State setter function
 * @param event The streaming event
 */
function routeToAppContext(
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void {
  // Get chat ID - either directly from event or from the associated message
  const chatId =
    'chat_id' in event
      ? (event as any).chat_id
      : get().messages[event.response_id]?.chat_id;

  // Add to notifications
  set(
    (state: MessageState) =>
      ({
        notifications: [
          ...(state.notifications || []),
          {
            id: `${event.type}-${event.response_id}-${Date.now()}`,
            eventType: event.type,
            chatId: chatId,
            responseId: event.response_id,
            message: getNotificationMessage(event),
            timestamp: new Date().toISOString(),
            read: false,
          },
        ],
      }) as Partial<MessageState>,
  );
}

/**
 * Unified event handler for all streaming events
 * Processes events through the event timeline and then dispatches to specific handlers
 */
export const handleStreamingEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  // Generate a unique ID for this event to detect duplicates
  const eventId = getEventId(event);

  // Skip if we've already processed this exact event
  if (processedEvents.has(eventId)) {
    console.debug(`Skipping duplicate event: ${event.type} (ID: ${eventId})`);
    return;
  }

  // Mark this event as processed
  processedEvents.add(eventId);

  // Maintain a reasonable size for the Set by removing old events
  if (processedEvents.size > 1000) {
    // Convert to array, remove oldest entries, and convert back to Set
    const eventsArray = Array.from(processedEvents);
    const newEventsArray = eventsArray.slice(-500); // Keep the 500 most recent
    processedEvents.clear();
    newEventsArray.forEach((id) => processedEvents.add(id));
  }

  // Sequence-based deduplication for stream resume
  const sequence = event.sequence;

  const responseId = event.response_id;

  if (sequence !== undefined && responseId) {
    const state = get();
    const lastSeq = state.lastEventSequence[responseId] ?? -1;

    // Skip if we've already processed a later sequence
    if (sequence <= lastSeq) {
      console.debug(
        `Skipping event with old sequence: ${event.type} seq=${sequence}, lastSeq=${lastSeq}`,
      );
      return;
    }

    // Update last sequence
    set((state) => {
      const newLastEventSequence = {
        ...state.lastEventSequence,
        [responseId]: sequence,
      };

      // Persist to localStorage

      persistToLocalStorage('lastEventSequence', newLastEventSequence);

      return {
        lastEventSequence: newLastEventSequence,
      };
    });
  }

  console.debug(`Unified event handler processing ${event.type} event:`, {
    id: eventId,
    type: event.type,
    responseId: event.response_id,
    sequence: event.sequence,
    timestamp: event.timestamp || new Date().toISOString(),
    content:
      event.type === 'content'
        ? (event as any).content?.substring(0, 30) + '...'
        : undefined,
    processedEventsSize: processedEvents.size,
  });

  // Broadcast to plugin subscribers (after dedup, before store processing)
  emitStreamingEvent(event);

  // Add event to timeline (skip ui_action — those are side-effect commands
  // handled exclusively by the registered onUiActionEvent handler below).
  // Artifact events ARE added to timeline so we can render an inline card in chat
  if (event.type !== 'ui_action') {
    addEventToTimeline(get, set, event);
  }

  // NEW: Determine which contexts should receive this event
  const contexts = determineEventContexts(event);

  // NEW: Route the event to applicable contexts
  if (contexts.message) routeToMessageContext(get, set, event);
  if (contexts.chat) routeToChatContext(get, set, event);
  if (contexts.app) routeToAppContext(get, set, event);

  // Dispatch to specific handlers using auto-discovery registry
  // This replaces the manual switch statement with convention-based routing
  const handler = getEventHandler(event.type);

  if (handler) {
    // Call the discovered handler
    try {
      handler(get, set, event);
    } catch (error) {

      console.error(`Error in handler for ${event.type} event:`, error);
    }
  } else {
    // No specific handler found, use the unknown event handler
    console.debug(
      `No specific handler for event type: ${event.type}, using unknown handler`,
    );
    onUnknownEventType(get, set, event);
  }
};

/**
 * Handler for reasoning events
 */
export const onReasoningEvent = (
  get: () => MessageState,
  set: (state: Partial<MessageState>) => void,
  event: ReasoningEvent,
): void => {
  // Skip adding reasoning to message as it's handled by the unified timeline component
  console.debug('Reasoning event processed', event);
};

/**
 * Handler for tool return events
 */
/**
 * Surface a SaveArtifact tool return as an artifact in the chat UI store.
 *
 * SaveArtifact runs through the sandbox SDK (artifacts.write), so its
 * result arrives as a compact tool_return (WorkspaceRef fields — id/title/
 * mime_type/…), not as a dedicated artifact event. The artifact body stays
 * server-side; the stub is persisted:true so the viewer lazy-loads content from
 * xylem on open. The same mapping works for live SSE events and for persisted
 * parts replayed on chat reload (replay skips the viewport auto-open).
 */
export const maybeSurfaceArtifactFromToolReturn = (
  event: ToolReturnEvent,
  opts: { replay: boolean },
): void => {
  if (!event.tool_name?.endsWith('_SaveArtifact')) return;
  const result = event.result;
  if (!result || typeof result !== 'object' || Array.isArray(result)) return;
  const { id, title, mime_type } = result as {
    id?: unknown;
    title?: unknown;
    mime_type?: unknown;
  };
  if (typeof id !== 'string' || !id) return;

  useChatUIStore.getState().upsertArtifactStub({
    id,
    title: typeof title === 'string' && title ? title : id,
    content: '',
    ...artifactKindFromMime(typeof mime_type === 'string' ? mime_type : undefined),
    version: 1,
    persisted: true,
    chatId: openChatId() ?? undefined,
    messageId: event.response_id,
  });

  if (!opts.replay) {
    handleUIAction({ action: 'ensure_viewport', params: { viewport_type: 'artifacts' } });
  }
};

export const onToolReturnEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ToolReturnEvent,
): void => {
  const { response_id, tool_name, tool_id, result } = event;

  if (!response_id) {
    console.warn('Tool return event missing response_id:', event);
    return;
  }

  // Store in message metadata for use in rendering
  set((state: MessageState) => {
    const messageMetadata = state.messageMetadata[response_id] || {};
    const toolReturns = messageMetadata.toolReturns || [];

    // Idempotent under replay: fetchMessages re-dispatches persisted
    // tool_return parts on every chat navigation.
    if (tool_id && toolReturns.some((t: { tool_id?: string }) => t.tool_id === tool_id)) {
      return {} as Partial<MessageState>;
    }

    return {
      messageMetadata: {
        ...state.messageMetadata,
        [response_id]: {
          ...messageMetadata,
          toolReturns: [...toolReturns, { tool_name, tool_id, result }],
        },
      },
    } as Partial<MessageState>;
  });

  maybeSurfaceArtifactFromToolReturn(event, { replay: isReplaying() });

  console.debug('Tool return event processed', event);
};

/**
 * Handler for unknown event types
 * This ensures all event types are captured even if we don't have specific handling
 */
export const onUnknownEventType = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  const { response_id, type } = event;

  if (response_id) {
    // Store unknown event data in message metadata for future use
    set((state: MessageState) => {
      const messageMetadata = state.messageMetadata[response_id] || {};
      const unknownEvents = messageMetadata.unknownEvents || {};

      return {
        messageMetadata: {
          ...state.messageMetadata,
          [response_id]: {
            ...messageMetadata,
            unknownEvents: {
              ...unknownEvents,
              [type]: [...(unknownEvents[type] || []), event],
            },
          },
        },
      } as Partial<MessageState>;
    });
  }

  console.debug(`Unknown event type processed: ${type}`, event);
};

/**
 * Check for and resume any active generations when loading a chat
 * This should be called when navigating to a chat page
 *
 * Two sources, in order:
 * 1. localStorage-backed activeGenerations (fast path, synchronous) — the
 *    same browser that started the generation.
 * 2. Server query for running executions with this chat's session_id — the
 *    durable source. Covers a fresh browser/profile, cleared storage, or a
 *    localStorage set that drifted from reality.
 */
export const checkAndResumeActiveGenerations = (
  client: FangornClient,
  chatId: string,
  get: () => MessageState,
  set?: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
): void => {
  // Skip resume if there's already an active SSE stream for this chat
  const existingControl = getStreamControl(chatId);
  if (existingControl && !existingControl.abortController.signal.aborted) {
    return;
  }

  const state = get();

  // Fast path: locally-tracked generations for this chat.
  const locallyResumed = new Set<string>();
  const activeGenerationsArray = Array.from(state.activeGenerations);
  for (const responseId of activeGenerationsArray) {
    const responseChatId = state.activeGenerationChats[responseId];
    if (responseChatId === chatId) {
      locallyResumed.add(responseId);
      resumeStream(client, responseId, get, set);
    }
  }

  // Durable path: ask the server which executions are still running for
  // this chat. Fire-and-forget — resume must not block chat load, and a
  // failure here is fine (the localStorage path already ran).
  try {
    client.entmoot
      .listExecutions({ status: 'running', limit: 50 })
      .then(({ items }) => {
        for (const record of items ?? []) {
          if (record.session_id !== chatId) continue;
          if (locallyResumed.has(record.id)) continue;
          console.log(
            `Server reports running execution ${record.id} for chat ${chatId} — resuming`,
          );
          resumeStream(client, record.id, get, set);
        }
      })
      .catch((error) => {
        console.debug('Server-side resume discovery failed:', error);
      });
  } catch (error) {
    console.debug('Server-side resume discovery unavailable:', error);
  }
};

/**
 * Resume a streaming response after disconnection
 * Requests missed events from the server starting from last known sequence
 */
export const resumeStream = (
  client: FangornClient,
  responseId: string,
  get: () => MessageState,
  set?: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
): void => {
  // Guard against double-calling (e.g., from React StrictMode)
  if (!resumeCallTracker.shouldExecute(responseId, 1000)) {
    console.debug(
      `Skipping duplicate resume request for ${responseId} (called within last 1000ms)`,
    );
    return;
  }

  const state = get();

  // Check if the message exists in state
  const messageExists = !!state.messages[responseId];

  // A message the store already holds in a terminal state must never resume:
  // fetchMessages has restored the COMPLETE persisted text, so replaying the
  // buffer tail on top appends the same tokens again — duplicated/garbled
  // content until a refresh. This happens when a tab closed mid-generation
  // leaves stale activeGenerations/lastEventSequence in localStorage. Clean
  // the stale tracking up instead.
  const TERMINAL_MESSAGE_STATUSES = [
    'complete',
    'error',
    'cancelled',
    'incomplete',
  ];
  const existingStatus = state.messages[responseId]?.status;
  if (existingStatus && TERMINAL_MESSAGE_STATUSES.includes(existingStatus)) {
    console.debug(
      `Skipping resume for ${responseId}: message already ${existingStatus}`,
    );
    if (set) {
      set((s) => {
        const activeGenerations = new Set(s.activeGenerations);
        activeGenerations.delete(responseId);
        const activeGenerationChats = { ...s.activeGenerationChats };
        delete activeGenerationChats[responseId];
        persistToLocalStorage('activeGenerations', activeGenerations);
        persistToLocalStorage('activeGenerationChats', activeGenerationChats);
        return { activeGenerations, activeGenerationChats };
      });
    }
    return;
  }

  // If message doesn't exist (fresh page load), request all events from beginning
  // to get response_start which creates the message. Otherwise, request from last known sequence.
  const lastSeq = messageExists
    ? (state.lastEventSequence[responseId] ?? -1)
    : -1; // -1 will get all events including response_start

  console.log(
    `Attempting to resume stream for ${responseId} from sequence ${lastSeq} (messageExists: ${messageExists})`,
  );

  // If message doesn't exist, we need to reset lastEventSequence to allow processing all events
  // Otherwise deduplication will skip early events
  if (!messageExists && set) {
    set((state) => ({
      lastEventSequence: {
        ...state.lastEventSequence,
        [responseId]: -1, // Reset to -1 so all events will be processed
      },
    }));
    console.log(
      `Reset lastEventSequence for ${responseId} to -1 to process all events`,
    );
  }

  // Clear processed events for this response to allow replayed events through
  // The event ID deduplication would otherwise block resumed events
  const eventsToRemove: string[] = [];
  processedEvents.forEach((eventId) => {
    if (eventId.startsWith(responseId)) {
      eventsToRemove.push(eventId);
    }
  });

  eventsToRemove.forEach((eventId) => processedEvents.delete(eventId));

  if (eventsToRemove.length > 0) {
    console.log(
      `Cleared ${eventsToRemove.length} processed event IDs for ${responseId} to allow resume`,
    );
  }

  const executionId = responseId;

  client.entmoot.resumeExecutionEvents(executionId, lastSeq > 0 ? lastSeq : undefined)
    .then(async (events) => {
      console.log(
        `Resumed stream for ${responseId}: received ${events.length} events`,
      );
      if (!set) return;
      let sawEnd = false;
      let maxSeq = lastSeq;
      for (const event of events) {
        // One malformed event must not abandon the rest of the replay.
        handleGuarded((e) => handleStreamingEvent(get, set, e), event);
        if (isLeadTerminalEvent(event)) {
          sawEnd = true;
        }
        if (typeof event.sequence === 'number' && event.sequence > maxSeq) {
          maxSeq = event.sequence;
        }
      }

      // The JSON replay is a snapshot; a still-running execution keeps
      // producing events after it. Re-attach to the live SSE stream from
      // where the snapshot ended — reconnecting on drops, as
      // startMessageGeneration does — or the resumed view silently stalls.
      if (!sawEnd) {
        const chatId = get().messages[responseId]?.chat_id;
        const abortController = new AbortController();
        if (chatId) {
          setStreamControl(chatId, {
            abortController,
            executionId,
            client,
          });
        }
        try {
          await consumeExecutionStream({
            client,
            executionId,
            signal: abortController.signal,
            fromSequence: maxSeq,
            onEvent: (event) => handleStreamingEvent(get, set, event),
          });
        } catch (error) {
          if (!(error instanceof DOMException && error.name === 'AbortError')) {
            console.error(`Live re-subscribe failed for ${responseId}:`, error);
          }
        } finally {
          // Compare-and-clear: never delete a replacement stream's control
          // that superseded this resume's registration (#615).
          if (chatId) {
            clearStreamControl(chatId, { abortController });
          }
        }
      }
    })
    .catch((error) => {
      const status = error?.status ?? error?.response?.status;
      if (status === 404) return;

      console.error(`Failed to resume stream for ${responseId}:`, error);
    });
};

// Initialize event handlers (SSE is request-scoped so no persistent connection needed)
export const initializeHandlers = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
) => {
  // Check if handlers are already initialized to prevent duplicate registrations
  if (handlerRegistry.isInitialized()) {
    console.debug(
      'Event handlers already initialized (from registry), skipping',
    );
    return;
  }

  if (get().handlersInitialized) {
    console.debug(
      'Event handlers already initialized (from store state), skipping',
    );
    return;
  }

  // SSE is request-scoped (no persistent connection), so initialization
  // just marks handlers as ready. Streaming happens per-request in startMessageGeneration.
  console.debug('Event handlers initialized (SSE mode — no persistent connection)');

  // Mark handlers as initialized to prevent repeated attempts
  handlerRegistry.markInitialized();
  set({ handlersInitialized: true });
};

/**
 * Send a cancel request for a stream control that has a real execution id
 * (#615).
 *
 * Marks the control `cancelling` and POSTs the cancel. The SSE stream stays
 * open — `response_end(status="cancelled")` from the server remains the
 * authoritative terminal signal, and the existing reconnect/status path in
 * startMessageGeneration covers a dropped stream. On API failure the control
 * is retained, the phase reverts to `streaming` so Stop can be retried, and
 * a destructive toast surfaces the failure.
 *
 * Returns the cancel request promise (useful in tests).
 */
export const requestExecutionCancel = (
  chatId: string,
  control: StreamControl,
): Promise<void> => {
  const executionId = control.executionId;
  if (!executionId) return Promise.resolve();

  updateStreamControl(chatId, { phase: 'cancelling', cancelRequested: false });
  return control.client.entmoot
    .cancelExecution(executionId)
    .then(() => undefined)
    .catch((error: unknown) => {
      // A 409 means the execution is already terminal server-side — the
      // terminal event will (or did) arrive through the stream/replay path,
      // so there is nothing to retry.
      const status = (error as { status?: number })?.status;
      if (status === 409) {
        console.debug(
          `Cancel for ${executionId} returned 409 (already terminal)`,
        );
        return;
      }

      console.error(`Cancel request for ${executionId} failed:`, error);

      // Retain the control and allow Stop to be retried — but never revert
      // a control that reached terminal (or was replaced) while the cancel
      // request was in flight.
      const current = getStreamControl(chatId);
      if (
        current &&
        current.executionId === executionId &&
        current.phase === 'cancelling'
      ) {
        updateStreamControl(chatId, { phase: 'streaming' });
      }
      try {
        toast({
          title: 'Stop failed',
          description:
            'The cancel request could not be delivered. The agent is still running — press Stop to retry.',
          variant: 'destructive',
        });
      } catch (toastError) {
        console.error('Failed to show cancel-failure toast', toastError);
      }
    });
};

/**
 * Stop the chat's active generation (#615).
 *
 * - During submission (no execution id yet): only set `cancelRequested`.
 *   The submission-return path in startMessageGeneration cancels the real
 *   execution as soon as the id exists. Nothing is aborted, cleared, or
 *   marked complete here.

 * - While streaming (or retrying after a failed cancel): send the cancel

 *   request for the REAL execution id and keep the SSE stream open so
 *   `response_end(status="cancelled")` remains authoritative. Local state
 *   (message status, active generations, stream control) is only updated
 *   when that terminal event arrives (onResponseEndEvent).
 */
export const interruptChat = (
  chatId: string,
  _get: () => MessageState,
  _set: (state: Partial<MessageState> | ((state: MessageState) => Partial<MessageState>)) => void,
) => {
  const control = getStreamControl(chatId);
  if (!control) {
    console.debug(`interruptChat: no active stream control for ${chatId}`);
    return;
  }

  if (control.phase === 'terminal') return;

  if (!control.executionId) {
    // Still submitting — flag the intent; never cancel with an empty id.
    updateStreamControl(chatId, { cancelRequested: true });
    console.debug(
      `interruptChat: submission in flight for ${chatId} — cancel deferred`,
    );
    return;
  }

  void requestExecutionCancel(chatId, control);
};

export const interruptStream = (
  _get: () => MessageState,
  _set: (state: Partial<MessageState> | ((state: MessageState) => Partial<MessageState>)) => void,
) => {
  // Legacy: request cancellation of every active stream. Same #615
  // semantics as interruptChat — the SSE streams stay open and terminal
  // state is owned by each execution's response_end event.
  const allStreams = getAllActiveStreams();
  for (const [chatId, control] of allStreams) {
    if (control.phase === 'terminal') continue;
    if (!control.executionId) {
      updateStreamControl(chatId, { cancelRequested: true });
      continue;
    }
    void requestExecutionCancel(chatId, control);
  }
};

/**

 * Mark the stream control that owns this execution as terminal (#615).
 * The stream loop's finalizer then compare-and-clears it.
 */
function markStreamControlTerminal(
  get: () => MessageState,
  executionId: string,
  eventChatId?: string,
): void {
  const chatId =
    eventChatId || get().messages[executionId]?.chat_id || null;
  if (chatId) {
    const control = getStreamControl(chatId);
    if (control && control.executionId === executionId) {
      updateStreamControl(chatId, { phase: 'terminal' });
      return;
    }
  }
  // Fallback: find the control by execution id.
  for (const [cid, control] of getAllActiveStreams()) {
    if (control.executionId === executionId) {
      updateStreamControl(cid, { phase: 'terminal' });
      return;
    }
  }
}

// Add the individual event handlers that are referenced by the switch statement in handleStreamingEvent
export const onContentEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ContentEvent,
): void => {
  console.debug('Content event received:', event);
  const { response_id, content } = event;

  // Worker sub-stream content (#609) renders inside its source_id-keyed
  // section from the timeline — it must never merge into the lead message's
  // accumulated text (copy-to-clipboard, timeline-less fallback rendering).
  if (event.source_id) {
    console.debug(
      `Skipping appendToMessage for worker content (source_id=${event.source_id})`,
    );
    return;
  }

  // Use response_id from the event, or fall back to currentStreamingId if not provided
  const targetMessageId = response_id || get().currentStreamingId;

  if (!content || !targetMessageId) {
    console.warn('Cannot update content: Missing required data', {
      hasResponseId: !!response_id,
      hasCurrentStreamingId: !!get().currentStreamingId,
      hasContent: !!content,
    });
    return;
  }

  // Update stats
  set(
    (state: MessageState) =>
      ({
        bufferStats: {
          ...state.bufferStats,
          totalEvents: state.bufferStats.totalEvents + 1,
        },
      }) as Partial<MessageState>,
  );

  // Check if message exists in store
  const currentState = get();
  const message = currentState.messages[targetMessageId];

  if (message) {
    // Message exists - process immediately (normal case)
    console.debug(

      `Processing content immediately for ${targetMessageId}:`,
      content,
    );

    // Update immediate processing stats
    set(
      (state: MessageState) =>
        ({
          bufferStats: {
            ...state.bufferStats,
            immediateEvents: state.bufferStats.immediateEvents + 1,
          },
        }) as Partial<MessageState>,
    );

    // Always process content immediately for better streaming experience
    get().appendToMessage(targetMessageId, content);
  } else {
    // Message doesn't exist yet - create a placeholder message instead of buffering
    console.debug(

      `Message not ready yet for ${targetMessageId} - creating placeholder:`,
      content,
    );

    // Just try to process it anyway - appendToMessage has defensive logic for missing messages
    get().appendToMessage(targetMessageId, content);

    // Update stats for debugging
    set(
      (state: MessageState) =>
        ({
          bufferStats: {
            ...state.bufferStats,
            immediateEvents: state.bufferStats.immediateEvents + 1,
          },
        }) as Partial<MessageState>,
    );
  }
};

export const onResponseStartEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ResponseStartEvent,
): void => {
  console.debug('Response start event received:', event);
  const { request_id, response_id, chat_id } = event;
  const state = get();
  const { pendingChatId, pendingContent, pendingParentId } = state;

  console.debug('Current pending state:', {
    pendingChatId,
    pendingContent: typeof pendingContent,
    pendingParentId,
  });

  // Handle two cases:
  // 1. Fresh generation: pendingChatId exists (user just sent a message)
  // 2. Resume: no pendingChatId (reloaded page, resuming from buffer)
  const isResume = !pendingChatId && !!response_id;

  if (!pendingChatId && !isResume) {
    console.warn(
      'Missing pending state and not a valid resume, skipping response start',
    );
    return;
  }

  // Validate that the chat_id matches pending chat (skip for resume)
  if (!isResume && chat_id !== pendingChatId) {
    console.warn('Chat ID mismatch:', {
      eventChatId: chat_id,
      pendingChatId,
    });
  }

  if (isResume) {
    console.log('Resume detected, creating response message only');

    // Resume case: user message already exists in DB, only create response message
    const responseMessage: Message = {
      message_id: response_id,
      chat_id: chat_id,
      parent_id: request_id,
      kind: 'response',
      parts: [
        {
          content: '',
          part_kind: 'text',
          timestamp: new Date().toISOString(),
        },
      ],
      timestamp: new Date().toISOString(),
      status: 'streaming',
    };

    console.debug('Creating response message for resume:', {
      responseId: response_id,
      chatId: chat_id,
      requestId: request_id,
    });

    // Update state with response message only
    set((state: MessageState) => {
      // Add response message to chat's message list if not already present
      const chatMessages = state.messagesByChat[chat_id] || [];
      const messageSet = new Set(chatMessages);
      if (!messageSet.has(response_id)) {
        messageSet.add(response_id);
      }

      // Update active path to include response message after request
      let messagePath = [...(state.activeMessagePath[chat_id] || [])];
      const requestIndex = messagePath.indexOf(request_id);

      if (requestIndex !== -1) {
        // Request is in path, add response after it
        if (!messagePath.includes(response_id)) {
          messagePath = [
            ...messagePath.slice(0, requestIndex + 1),
            response_id,
          ];
        }
      } else {
        // Request not in path, append both
        if (!messagePath.includes(request_id)) {
          messagePath.push(request_id);
        }
        if (!messagePath.includes(response_id)) {
          messagePath.push(response_id);
        }
      }

      const newState = {
        // Add response message to store
        messages: {
          ...state.messages,
          [response_id]: responseMessage,
        },
        messagesByChat: {
          ...state.messagesByChat,
          [chat_id]: Array.from(messageSet),
        },
        activeMessagePath: {
          ...state.activeMessagePath,
          [chat_id]: messagePath,
        },
        // Initialize research state
        researchProgress: {
          ...state.researchProgress,
          [response_id]: {
            isResearching: true,
            phase: 'start' as const,
            completedAt: null,
            totalPhases: 1,
          },
        },
        // Track the streaming message
        currentStreamingId: response_id,
        isStreaming: true,
        // Active generations already tracked via activeGenerations Set
      };

      console.debug('State updated for resume:', {
        responseId: response_id,
        messageCount: Object.keys(newState.messages).length,
        currentStreamingId: response_id,
        activePath: messagePath,
      });

      return newState as Partial<MessageState>;
    });

    // Skip buffered events processing for resume - events will come through normally
    return;
  }

  // Fresh generation case: create both user and response messages
  // Create user message with the server-assigned ID
  let userParts: MessagePart[];

  // Handle different types of pendingContent
  if (Array.isArray(pendingContent)) {
    // If pendingContent is already an array of parts, use it directly
    userParts = pendingContent as MessagePart[];
  } else {
    // Otherwise treat it as a string
    userParts = [
      {
        content: String(pendingContent),
        part_kind: 'text',
        timestamp: new Date().toISOString(),
      },
    ];
  }

  // Regenerate (#614) reuses the EXISTING request id: the server-assigned
  // request_id equals a message already in the store. Keep that message
  // as-is (original timestamp/parts) instead of rebuilding it, so the
  // request is never duplicated or clobbered — only the new response is new.
  const existingRequest = state.messages[request_id];
  const userMessage: Message = existingRequest ?? {
    message_id: request_id,
    chat_id: chat_id, // Use chat_id from event for consistency
    parent_id: pendingParentId,
    kind: 'request',
    parts: userParts,

    timestamp: new Date().toISOString(),
    status: 'complete',
  };

  // Create empty response message that will receive streaming content
  const responseMessage: Message = {
    message_id: response_id,
    chat_id: chat_id, // Use chat_id from event for consistency
    parent_id: request_id,
    kind: 'response',
    parts: [
      {
        content: '',
        part_kind: 'text',
        timestamp: new Date().toISOString(),
      },
    ],
    timestamp: new Date().toISOString(),
    status: 'streaming',
  };

  console.debug('Creating messages:', {
    requestId: request_id,
    responseId: response_id,
    chatId: chat_id,
    userMessage: userMessage.parts[0].content,
    responseMessage: ' ',
  });

  // Update state with both messages AND initialize research state immediately
  set((state: MessageState) => {
    // Swap out the optimistic temp message (same content, temp id) in the
    // same set() that inserts the server-assigned pair — no flicker.
    const optimisticId = state.pendingOptimisticId;
    const messages = { ...state.messages };
    if (optimisticId) delete messages[optimisticId];
    const withoutOptimistic = (ids: string[]) =>
      optimisticId ? ids.filter((id) => id !== optimisticId) : ids;

    // Add messages to chat's message list. On regenerate the request id is
    // already present — filter it first so it is never listed twice.
    const chatMessages = [
      ...withoutOptimistic(state.messagesByChat[chat_id] || []).filter(
        (id) => id !== request_id && id !== response_id,
      ),
      request_id,
      response_id,
    ];

    // Update active path to include new messages. Drop any prior occurrence

    // of the (possibly reused) request id so a regenerate never duplicates
    // it on the path.
    let messagePath = withoutOptimistic([
      ...(state.activeMessagePath[chat_id] || []),
    ]).filter((id) => id !== request_id && id !== response_id);

    // If this is a regeneration or branch (has parent), insert after parent
    if (pendingParentId) {
      const parentIndex = messagePath.indexOf(pendingParentId);
      if (parentIndex !== -1) {
        // Replace everything after parent with new request/response pair
        messagePath = [
          ...messagePath.slice(0, parentIndex + 1),
          request_id,
          response_id,
        ];
      } else {
        // Parent not in current path, append to end
        messagePath.push(request_id, response_id);
      }
    } else {
      // No parent, start a new thread
      messagePath = [request_id, response_id];
    }

    const newState = {
      // Add both messages to store
      messages: {
        ...messages,
        [request_id]: userMessage,
        [response_id]: responseMessage,
      },
      messagesByChat: {
        ...state.messagesByChat,
        [chat_id]: chatMessages,
      },
      activeMessagePath: {
        ...state.activeMessagePath,
        [chat_id]: messagePath,
      },
      // Initialize research state IMMEDIATELY for the response message
      // This ensures content filtering works from the very first content event
      researchProgress: {
        ...state.researchProgress,
        [response_id]: {
          isResearching: true,
          phase: 'start' as const,
          completedAt: null,
          totalPhases: 1,
        },
      },
      // Clear pending state and errors now that we have real messages
      pendingChatId: null,
      pendingContent: null,
      pendingParentId: null,
      pendingOptimisticId: null,
      error: null, // Clear any previous errors on successful response
      // Track the streaming message
      currentStreamingId: response_id,
      // Track active generation for resume capability
      activeGenerations: (() => {
        const newSet = new Set(Array.from(state.activeGenerations));
        newSet.add(response_id);
        // Persist to localStorage
        persistToLocalStorage('activeGenerations', newSet);
        return newSet;
      })(),
      // Track which chat this generation belongs to
      activeGenerationChats: (() => {
        const newMapping = {
          ...state.activeGenerationChats,
          [response_id]: chat_id,
        };
        // Persist to localStorage
        persistToLocalStorage('activeGenerationChats', newMapping);
        return newMapping;
      })(),
    };

    console.debug('State updated with messages:', {
      messageIds: [request_id, response_id],
      messageCount: Object.keys(newState.messages).length,
      currentStreamingId: response_id,
      activePath: messagePath,
    });

    // Verify messages were created correctly
    console.debug('Verifying created messages:', {
      userMessageExists: !!newState.messages[request_id],
      responseMessageExists: !!newState.messages[response_id],
      userMessageContent: newState.messages[request_id]?.parts[0]?.content,
      responseMessageContent: newState.messages[response_id]?.parts[0]?.content,
    });

    return newState as Partial<MessageState>;
  });

  // Process any buffered content events for the newly created response message
  const bufferedContentEvents = get().contentEventBuffer[response_id];
  if (bufferedContentEvents && bufferedContentEvents.length > 0) {
    console.debug(
      'Processing buffered content events for:',
      response_id,
      bufferedContentEvents.length,
    );

    // Process each buffered event in order
    bufferedContentEvents.forEach((bufferedEvent, index) => {
      console.debug(

        `Processing buffered content event ${index + 1}/${bufferedContentEvents.length}:`,
        bufferedEvent.content,
      );
      get().appendToMessage(response_id, bufferedEvent.content);
    });
  }

  // Process any buffered document events for the newly created response message
  const bufferedDocumentEvents = get().documentEventBuffer[response_id];
  if (bufferedDocumentEvents && bufferedDocumentEvents.length > 0) {
    console.debug(
      'Processing buffered document events for:',
      response_id,
      bufferedDocumentEvents.length,
    );

    // Process each buffered document event
    bufferedDocumentEvents.forEach((bufferedEvent, index) => {
      console.debug(

        `Processing buffered document event ${index + 1}/${bufferedDocumentEvents.length}:`,
        bufferedEvent.title,
      );
      get().addDocumentToMessage(response_id, bufferedEvent);
    });
  }

  // Clean up buffers for this message after processing
  if (
    (bufferedContentEvents && bufferedContentEvents.length > 0) ||
    (bufferedDocumentEvents && bufferedDocumentEvents.length > 0)
  ) {
    const timeoutId = get().bufferTimeouts[response_id];
    if (timeoutId) {
      clearTimeout(timeoutId);
    }

    set((cleanupState) => {
      const { [response_id]: _content, ...remainingContentBuffers } =
        cleanupState.contentEventBuffer;
      const { [response_id]: _document, ...remainingDocumentBuffers } =
        cleanupState.documentEventBuffer;
      const { [response_id]: _timeout, ...remainingTimeouts } =
        cleanupState.bufferTimeouts;

      return {
        contentEventBuffer: remainingContentBuffers,

        documentEventBuffer: remainingDocumentBuffers,
        bufferTimeouts: remainingTimeouts,
      };
    });

    console.debug('Completed processing buffered events for:', response_id);
  }

  // Research state was already initialized atomically above during message creation
  // Log verification that it was set correctly
  const currentResearchState = get().researchProgress[response_id];
  console.debug(
    'Research state initialized for response message:',
    response_id,
    currentResearchState,
  );
};

export const onResponseEndEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ResponseEndEvent,
): void => {
  console.debug('Response end event received:', event);
  const { response_id, metadata, status } = event;
  const usage = metadata?.usage;
  // chat_id might not be in the type, extract it safely
  const chat_id = (event as any).chat_id;

  if (response_id) {
    // Check if there's an error status
    if (status === 'error') {
      console.debug('Response ended with error status');

      // Only set status to error if it's not already set
      // This prevents overriding the detailed error info set by onErrorEvent
      const message = get().messages[response_id];
      if (message && message.status !== 'error') {
        get().updateMessageStatus(response_id, 'error');
      }
    } else if (status === 'cancelled') {
      // Terminal cancellation (#615): the user stopped this execution and
      // the server confirmed it. Distinct from optimistic completion — no
      // "response completed" toast, and the message is marked cancelled so
      // the UI can present it as user-stopped.
      console.debug('Response ended with cancelled status');
      get().updateMessageStatus(response_id, 'cancelled');
    } else {
      // The model stopping short (max tokens, guardrail, trailing tool call)
      // keeps the status the server stores, so a reload shows the same; it
      // still finished, so it gets the completion toast.
      get().updateMessageStatus(
        response_id,
        status === 'incomplete' ? 'incomplete' : 'complete',
      );

      // Check if user has navigated away from this chat
      const isViewingChat = isChatInFocus(response_id);

      // Only show toast notification if user is not viewing this chat
      if (!isViewingChat) {
        // Get chat title and ID for the notification
        const message = get().messages[response_id];
        const messageChatId = message?.chat_id;
        const finalChatId = messageChatId || chat_id;

        if (finalChatId) {
          // Find a good title for the chat
          let chatTitle = 'Chat';
          const chatMessages = get().messagesByChat[finalChatId] || [];
          if (chatMessages.length > 0) {
            const firstMessageId = chatMessages[0];
            const firstMessage = get().messages[firstMessageId];
            if (firstMessage?.parts?.[0]?.content) {
              // Use the first ~30 chars of the first message as title
              chatTitle = firstMessage.parts[0].content.substring(0, 30);
              if (firstMessage.parts[0].content.length > 30) {
                chatTitle += '...';
              }
            }
          }

          // Show toast notification that navigates to this chat
          // Use the notification service to show toast
          showResponseCompletedToast(finalChatId, chatTitle);
        }
      }
    }
  }

  // Store usage statistics if available
  if (usage) {
    set(
      (state: MessageState) =>
        ({
          usageStats: {
            ...state.usageStats,
            [response_id]: usage,
          },
        }) as Partial<MessageState>,
    );
  }

  // Persist the completed response as the chat's selected branch leaf so a
  // refresh restores this (possibly regenerated) branch rather than reverting
  // to an older sibling (#490).
  if (response_id) {
    const completedChatId = get().messages[response_id]?.chat_id || chat_id;
    if (completedChatId) {
      persistActiveLeaf(completedChatId, response_id);
    }
  }

  // Execution terminated: drop its UI-action promise queue (#529).
  if (response_id) {
    clearUIActionQueue(response_id);
  }

  // A turn can write workspace objects without any UI action reaching the
  // browser: the agent surfaced nothing, or only a non-spatial object the map
  // refused. Refresh the object lists now instead of leaving Explorer empty
  // until the next head poll. A replayed terminal wrote nothing.
  if (response_id && !isReplaying() && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('fangorn:refresh-datasets'));
  }

  // Terminal event observed — flip the owning stream control to terminal so
  // the stream loop's finalizer compare-and-clears it (#615). The control is
  // NOT cleared here: the loop that owns it is still unwinding.
  if (response_id) {
    markStreamControlTerminal(get, response_id, chat_id);
  }

  // Reset streaming state and remove from active generations
  set((state: MessageState) => {
    const newActiveGenerations = new Set(state.activeGenerations);
    newActiveGenerations.delete(response_id);

    // Also remove from activeGenerationChats
    const newActiveGenerationChats = { ...state.activeGenerationChats };
    delete newActiveGenerationChats[response_id];

    // Persist to localStorage
    persistToLocalStorage('activeGenerations', newActiveGenerations);
    persistToLocalStorage('activeGenerationChats', newActiveGenerationChats);

    return {
      isStreaming: false,
      currentStreamingId: null,
      activeGenerations: newActiveGenerations,
      activeGenerationChats: newActiveGenerationChats,
    } as Partial<MessageState>;
  });

  // Terminal release of the chat's queued submission (#491). ANY terminal
  // response_end (completed/failed/cancelled/error) from the followed
  // execution releases a `queued` item exactly once — the release itself is
  // guarded (status must be 'queued'; execution must match or be unbound),
  // so duplicate terminal events and replays are no-ops. Runs after the
  // streaming-state reset above so the dispatched follow-up owns fresh state.
  // Not gated on isReplaying(): replayed terminal events still satisfy the
  // guards (a queued item only exists in this live session).
  if (response_id) {
    const releaseChatId =
      get().messages[response_id]?.chat_id ||
      chat_id ||
      get().activeGenerationChats[response_id];
    if (releaseChatId && get().queuedSubmissions?.[releaseChatId]) {
      void releaseQueuedSubmission(get, set, releaseChatId, response_id);
    }
  }
};

export const onErrorEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ErrorEvent,
): void => {
  // Field mapping (including error_code, which tells an unrecoverable session
  // from a retryable turn failure — !425 follow-up) is shared with the two
  // reload paths; see lib/utils/error-fields.
  const errorFields = toErrorEventFields(
    event as unknown as Record<string, unknown>,
    'Unknown error',
  );
  const errorMessage = errorFields.message;

  // Type guard to check if it's a proper ErrorEvent type
  const isErrorEvent = (e: any): e is ErrorEvent =>
    'error_type' in e && 'message' in e && 'response_id' in e;

  // Type guard for generic object with error properties
  const hasErrorProps = (e: any): boolean =>
    e && typeof e === 'object' && ('error' in e || 'error_type' in e);

  // Only the id location differs between the two shapes — message-slice.ts may
  // hand us a real ErrorEvent or a looser object with an `error` property.
  let responseId: string | null = null;
  if (isErrorEvent(event)) {
    responseId = event.response_id;
  } else if (hasErrorProps(event)) {
    responseId = (event as Record<string, any>).response_id || null;
  }

  console.debug('Processed error data:', {
    ...errorFields,
    responseId,
  });

  // Worker sub-stream error (#609): a failed spawn worker publishes its

  // ErrorEvent through _publish_tagged carrying the LEAD's response_id (plus
  // its own source_id), and spawn deliberately does not crash the lead. So
  // this error must NOT flip the lead's control to terminal, mark the lead
  // message errored, or stop streaming — that would make Stop a no-op for the
  // rest of the turn (interruptChat bails on phase==='terminal') and cut the
  // read loop off before the lead's real response_end. The event is already
  // on the timeline (added upstream in handleStreamingEvent), so its
  // source_id-keyed worker box still renders the failure. Mirror the
  // onContentEvent guard.
  if (event.source_id) {
    console.debug(
      `Skipping lead-terminal error handling for worker error (source_id=${event.source_id})`,
    );
    return;
  }

  const targetMessageId = responseId || get().currentStreamingId;
  console.debug('Target message for error:', targetMessageId);

  // Execution terminated with error: drop its UI-action promise queue (#529).
  if (targetMessageId) {
    clearUIActionQueue(targetMessageId);
    // Error is a terminal event for the stream loop — flip the owning
    // control to terminal so its finalizer compare-and-clears it (#615).
    markStreamControlTerminal(get, targetMessageId);
  }

  if (targetMessageId) {
    console.debug('Setting error message on target:', targetMessageId);

    // Add the error event to the timeline so it gets rendered
    const errorEvent: ErrorEvent = {
      type: 'error',
      response_id: targetMessageId,
      ...errorFields,
      timestamp: new Date().toISOString(),
      sequence: 0, // Add required sequence field
    };
    addEventToTimeline(get, set, errorEvent);

    // Update message with error information
    set(
      (state: MessageState) =>
        ({
          messages: {
            ...state.messages,
            [targetMessageId]: {

              ...state.messages[targetMessageId],
              status: 'error',
              eventType: 'error',
              eventData: { ...errorFields },
            },
          },
        }) as Partial<MessageState>,
    );
  }

  // Update error state
  set({
    error: errorMessage || 'Generation interrupted or error occurred',
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
  });
};

/**
 * Record a status event's status for its response.
 *
 * Its message is a plain progress line (a sandbox progress note); the stream
 * renders it as text, so nothing here parses or stores it.
 */
export const onStatusEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StatusEvent,
): void => {
  console.debug('Status event received:', event);
  const { response_id, status } = event;

  if (response_id) {
    // Handle resume_complete status specially
    if (status === 'resume_complete') {
      const eventsData = (event as any).events_sent || 0;
      console.log(
        `Stream resume complete for ${response_id}: ${eventsData} events replayed`,
      );
      // Don't update status - just log for debugging
      // Continue normal streaming after resume
      return;
    }

    set(
      (state: MessageState) =>
        ({
          messageStatus: {
            ...state.messageStatus,
            [response_id]: status,
          },
        }) as Partial<MessageState>,
    );
  }
};

export const onMetadataEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: MetadataEvent,
): void => {
  console.debug('Metadata event received:', event);
  const { response_id, metadata } = event;

  if (response_id && metadata) {
    // Check for chat title update
    if (metadata.chat_title && typeof metadata.chat_title === 'string') {
      // Capture the narrowed string; the type guard on metadata.chat_title is
      // lost inside the async import().then() closure below.
      const chatTitle: string = metadata.chat_title;
      const state = get();
      // Get chat ID from the response message, not from currentChatId
      const responseMessage = state.messages[response_id];
      const chatId = responseMessage?.chat_id;

      if (chatId) {
        console.debug(
          'Starting chat title animation:',
          chatTitle,
          'for chat:',
          chatId,
        );
        // Import startTitleAnimation dynamically to avoid circular dependencies
        import('./chat-slice')
          .then(({ startTitleAnimation }) => {
            startTitleAnimation(get, set, chatId, chatTitle);
          })
          .catch((error) => {
            console.error('Failed to start chat title animation:', error);
          });
      } else {
        console.warn(
          'No chat ID found for response:',
          response_id,
          'Cannot update chat title',
        );
      }
    }

    set(
      (state: MessageState) =>
        ({
          messageMetadata: {
            ...state.messageMetadata,
            [response_id]: {
              ...(state.messageMetadata[response_id] || {}),
              ...metadata,
            },
          },
        }) as Partial<MessageState>,
    );
  }
};

export const onToolCallEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: ToolCallEvent,
): void => {

  console.debug('Tool call event received:', event);

  const { response_id, tool_name, tool_id, tool_args } = event;

  if (!response_id) {
    console.warn('Tool call event missing response_id:', event);
    return;
  }

  // Check if message is in research phase - skip tool call events during research
  const currentState = get();
  const isResearching = currentState.isMessageResearching(response_id);
  const researchPhase = currentState.getResearchPhase(response_id);

  if (isResearching || researchPhase !== 'complete') {
    console.debug(

      `Skipping tool call event during research phase for ${response_id}:`,
      {
        isResearching,
        researchPhase,
        toolName: tool_name,
      },
    );
    return;
  }

  // Check if message exists in store
  const message = currentState.messages[response_id];

  if (message) {
    // Message exists - update with tool call information in streaming fashion
    console.debug('Adding tool call to existing message:', response_id);

    set((state: MessageState) => {
      // Get current event data
      const currentEventData = state.messages[response_id].eventData || {};

      // Prepare the tool args - for streaming we show each delta as it comes in
      const updatedToolArgs = {
        ...tool_args,
      };

      // If this is a new tool_call for this message, set the type and initial data
      // Otherwise keep existing data and just update with new event
      const existingToolName = currentEventData.tool_name;

      // Get the content block index and sequence if available
      // Access via eventData since these properties might not be on the event type directly
      const contentBlockIndex =
        currentEventData.contentBlockIndex ||
        (event as any).contentBlockIndex ||

        (event as any).content_block_index;
      const blockSequence =
        currentEventData.blockSequence ||
        (event as any).blockSequence ||
        (event as any).block_sequence;

      // Track this event in the history for proper segmentation.
      // eventData is Record<string, unknown> on the core Message; narrow the
      // eventHistory shape we read/append to here.
      const existingEventHistory = (state.messages[response_id].eventData
        ?.eventHistory as { events: unknown[] } | undefined) || { events: [] };
      const updatedEventHistory = {
        events: [
          ...existingEventHistory.events,
          {
            type: 'tool_call',
            content: '', // Tool calls don't have direct content
            data: {
              tool_name,
              tool_id,
              tool_args: updatedToolArgs,
            },
            contentBlockIndex,
            blockSequence,
            sequence: existingEventHistory.events.length,
            timestamp: new Date().toISOString(),
          },
        ],
      };

      return {
        messages: {
          ...state.messages,
          [response_id]: {
            ...state.messages[response_id],
            eventType: 'tool_call', // Set type for correct renderer
            eventData: {
              ...(state.messages[response_id].eventData || {}),
              tool_name: tool_name || existingToolName || '',
              tool_id: tool_id || currentEventData.tool_id || '',
              tool_args: updatedToolArgs,
              contentBlockIndex,
              blockSequence,
              eventHistory: updatedEventHistory,
            },
          },
        },
      } as Partial<MessageState>;
    });
  } else {
    // Message doesn't exist yet - buffer event data for when message is created
    console.warn('Tool call received but message not found:', response_id);
  }
};

export const onCitationEvent = (
  get: () => MessageState,
  set: (state: Partial<MessageState>) => void,
  event: CitationEvent,
): void => {
  console.debug('Citation event received', { event });
  const {
    response_id,
    document_id,
    text,
    page,
    section,
    reference_number,
    document_title,
    document_pointer,
    dataset_id,
    block_id,
    bbox,
  } = event;

  if (!response_id || !document_id) {
    console.warn('Citation event missing required fields', {
      hasResponseId: !!response_id,
      hasDocumentId: !!document_id,
      event,
    });
    return;
  }

  // Get the citation store to add the citation
  const citationStore = useCitationStore.getState();
  if (!citationStore) {
    console.error('Citation store not available');
    return;
  }

  // Generate citation ID if not provided. Under replay the fallback must be
  // stable across re-runs (Date.now() would mint a new citation on every
  // chat navigation), so derive it from the event's identity instead.
  const citation_id =
    event.citation_id ||
    (isReplaying()
      ? `citation-${response_id}-${document_id}-${event.sequence ?? 0}`
      : `citation-${response_id}-${Date.now()}`);

  // Add citation to the citation store
  try {
    citationStore.addCitation({
      citation_id,
      document_id,
      response_id,
      text: text || '',
      page,
      section,
      reference_number,
      document_title,
      document_pointer,
      dataset_id,
      block_id,
      bbox,
    });

    console.debug('Citation added to store', {
      citation_id,
      document_id,
      response_id,
    });

    // If document info is included, add/update document as well
    if (document_title || document_pointer) {
      citationStore.addDocument({
        document_id,
        title: document_title || 'Unknown Document',
        pointer: document_pointer || '',
        mime_type: 'application/pdf', // Default mime type
      });

      console.debug('Document added to store', {
        document_id,
        document_title,
      });
    }

    // Force message re-render to show citation markers. Skipped on replay:
    // fetchMessages just built the message, so there is nothing to poke.
    if (!isReplaying()) {
      const message = get().messages[response_id];
      if (message) {
        // Trigger a small update to force re-render
        get().appendToMessage(response_id, '');
      }
    }
  } catch (error) {
    console.error('Error processing citation event', {
      error,
      event,
    });
  }
};

export const onDocumentEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: DocumentEvent,
): void => {
  console.debug('Document event received:', event);
  const { response_id } = event;

  if (!response_id) {
    console.warn('Document event missing response_id:', event);
    return;
  }

  // Check if message is in research phase - skip document events during research
  const currentState = get();
  const isResearching = currentState.isMessageResearching(response_id);
  const researchPhase = currentState.getResearchPhase(response_id);

  if (isResearching || researchPhase !== 'complete') {
    console.debug(

      `Skipping document event during research phase for ${response_id}:`,
      {
        isResearching,
        researchPhase,
        documentTitle: event.title,
      },
    );
    return;
  }

  // Check if message exists in store
  const message = currentState.messages[response_id];

  if (message) {
    // Message exists - add document immediately
    console.debug('Adding document to existing message:', response_id);
    get().addDocumentToMessage(response_id, event);
  } else {
    // Message doesn't exist yet - buffer the event
    console.debug('Buffering document event for:', response_id);

    set((state: MessageState) => {
      const currentBuffer = state.documentEventBuffer[response_id] || [];
      const updatedBuffer = [...currentBuffer, event];

      // Prevent buffer overflow
      const MAX_BUFFER_SIZE = 10;
      if (updatedBuffer.length > MAX_BUFFER_SIZE) {
        console.warn('Document buffer overflow for message:', response_id);
        updatedBuffer.shift(); // Remove oldest event
      }

      const newState: any = {
        documentEventBuffer: {
          ...state.documentEventBuffer,
          [response_id]: updatedBuffer,
        },
        bufferTimeouts: { ...state.bufferTimeouts },
        bufferStats: {
          ...state.bufferStats,
          bufferedEvents: state.bufferStats.bufferedEvents + 1,
        },
      };

      // Set cleanup timeout if not already set
      if (!state.bufferTimeouts[response_id]) {
        const BUFFER_TIMEOUT = 100;
        const timeoutId = setTimeout(() => {
          console.warn('Document buffer timeout for message:', response_id);
          set((cleanupState) => {
            const { [response_id]: _content, ...remainingContentBuffers } =
              cleanupState.contentEventBuffer;
            const { [response_id]: _document, ...remainingDocumentBuffers } =
              cleanupState.documentEventBuffer;
            const { [response_id]: _timeout, ...remainingTimeouts } =
              cleanupState.bufferTimeouts;

            return {
              contentEventBuffer: remainingContentBuffers,
              documentEventBuffer: remainingDocumentBuffers,
              bufferTimeouts: remainingTimeouts,
            };
          });
        }, BUFFER_TIMEOUT);

        newState.bufferTimeouts = {
          ...state.bufferTimeouts,
          [response_id]: timeoutId,
        };
      }

      return newState as Partial<MessageState>;
    });
  }
};

/**
 * Handle artifact events — model-generated standalone content
 */
export const onArtifactEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  if (event.type !== 'artifact') return;

  useChatUIStore.getState().addArtifact({
    id: event.artifact_id || generateUUID(),
    title: event.title || 'Untitled',
    content: event.content || '',
    type: (event.artifact_type || 'markdown') as 'markdown' | 'html' | 'code' | 'svg',
    language: event.language,
    version: 1,
    persisted: event.persisted ?? false,
    chatId: openChatId() ?? undefined,
    messageId: event.response_id,
  });

  // Auto-ensure artifacts viewport is visible
  handleUIAction({ action: 'ensure_viewport', params: { viewport_type: 'artifacts' } });
};

/**
 * Handle UI action events — model-emitted commands to control the workspace.
 *
 * Xylem validates dataset-bearing map actions server-side and the SDK emits
 * only the ones it accepted, so the browser applies what it receives rather
 * than re-deciding legality against a cache that lags ListWorkspaceObjects
 * (#529). An event carrying `validated: false` came from a path that bypassed
 * the UIAction tool (the executor's auto-surface net) and gets a permissive
 * spatial check first. A per-execution promise queue preserves SSE order
 * across that async lookup; the queue entry is removed when the execution
 * terminates (see onResponseEndEvent / onErrorEvent).
 */
export const onUiActionEvent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  const ev = event as UIActionEvent;
  const action = ev.action || '';
  const params = ev.params || {};
  const responseId = event.response_id || '__no_execution__';
  console.log('[UI_ACTION] Received action event:', action, params);

  // Reuse the stream's existing Fangorn client for on-demand metadata
  // lookups: per-chat control first, any active stream as fallback.
  const chatId =
    (event as any).chat_id ||
    get().messages[event.response_id]?.chat_id ||
    get().activeGenerationChats[event.response_id];
  const client =
    (chatId ? getStreamControl(chatId)?.client : null) ??
    getCurrentClient();

  // Default to validated: only an explicit `false` opts into the browser's
  // permissive re-check, so a server that omits the field is treated as having
  // validated (the SDK path always has).
  const assumeValidated = ev.validated !== false;

  enqueueUIAction(responseId, action, params, { client, assumeValidated });
};

/**
 * Handler for scheduled_execution_started events.
 * Auto-discovered by event-handler-registry via naming convention.
 */
export const onScheduledExecutionStartedEvent = (
  _get: () => MessageState,
  _set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  const ev = event as any;
  useViewportStore.getState().setViewportStateByType('scheduled-tasks', {
    lastActivity: {
      type: 'scheduled_execution_started',
      executionId: ev.response_id,
      sourceId: ev.source_id,
      executionType: ev.execution_type,
      workspaceId: ev.workspace_id,
      timestamp: ev.timestamp,
    },
  });
};

/**
 * Handler for scheduled_execution_progress events.
 * Auto-discovered by event-handler-registry via naming convention.
 */
export const onScheduledExecutionProgressEvent = (
  _get: () => MessageState,
  _set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  const ev = event as any;
  useViewportStore.getState().setViewportStateByType('scheduled-tasks', {
    lastProgress: {
      executionId: ev.response_id,
      sourceId: ev.source_id,
      stepId: ev.step_id,
      status: ev.status,
      timestamp: ev.timestamp,
    },
  });
};

/**
 * Handler for scheduled_execution_completed events.
 * Auto-discovered by event-handler-registry via naming convention.
 */
export const onScheduledExecutionCompletedEvent = (
  _get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  const ev = event as any;
  useViewportStore.getState().setViewportStateByType('scheduled-tasks', {
    lastActivity: {
      type: 'scheduled_execution_completed',
      executionId: ev.response_id,
      sourceId: ev.source_id,
      status: ev.status,
      durationMs: ev.duration_ms,
      timestamp: ev.timestamp,
    },
  });

  if (ev.status === 'failed' || ev.status === 'timed_out') {
    const message =
      ev.status === 'timed_out'
        ? `Plan execution timed out (${ev.source_id || 'unknown'})`
        : `Plan execution failed (${ev.source_id || 'unknown'})`;
    set((state: MessageState) => ({
      notifications: [
        ...(state.notifications || []),
        {
          id: `exec-failed-${ev.response_id}-${Date.now()}`,
          eventType: 'scheduled_execution_completed',
          message,
          timestamp: new Date().toISOString(),
          read: false,
        },
      ],
    }) as Partial<MessageState>);
  }
};

/**
 * Handler for worker_start events — a spawned chat worker's sub-stream
 * opened (#609). No store side-effects: the event lives in the timeline,
 * where EventStream's source partitioning uses it to label the worker's
 * section. Registering a handler keeps the lifecycle bracket out of the
 * unknown-event metadata path.
 */
export const onWorkerStartEvent = (
  _get: () => MessageState,
  _set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  console.debug('Worker start event processed', event);
};

/**
 * Handler for worker_end events — a spawned chat worker's sub-stream closed
 * (#609). Timeline-only, like onWorkerStartEvent.
 */
export const onWorkerEndEvent = (
  _get: () => MessageState,
  _set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  console.debug('Worker end event processed', event);
};

/**
 * Handler for note events — notes are recorded server-side on the
 * conversation's research board and have no UI surface yet. Registering a
 * handler keeps them out of the unknown-event metadata path.
 */
export const onNoteEvent = (
  _get: () => MessageState,
  _set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
): void => {
  console.debug('Note event processed', event);
};
