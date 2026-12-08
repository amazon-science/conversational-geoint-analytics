// lib/store/message-core.ts
import { MessageState } from '@/lib/store/message/message-types';
import { MessageStatus, MessagePart } from '@/lib/types';
import { DocumentEvent } from '@/lib/services/streaming-types';
import {
  handleStreamingEvent,
  requestExecutionCancel,
} from '@/lib/store/message/message-handlers';
import {
  setCurrentAbortController,
  setCurrentExecutionId,
  setCurrentClient,
  setStreamControl,
  updateStreamControl,
  clearStreamControl,
} from '@/lib/store/message/sse-abort';
import { consumeExecutionStream } from '@/lib/store/message/execution-stream';
import type {
  FangornClient,
  ExecutionSubmission,
  UIStateSnapshot,
} from '@fangorn/core';
import { generateUUID } from '@fangorn/core';
import { useSettingsStore } from '@/lib/store/settings-slice';
import { persistActiveLeaf } from '@/lib/utils/storage';
import { toErrorEventFields } from '@/lib/utils/error-fields';
import { buildMapStateSnapshot } from '@/lib/map/map-state-snapshot';

/**
 * The map state sent with a turn. A failure to describe the map must never
 * stop the message being sent, so it degrades to "not sent".
 */
function currentMapState(): UIStateSnapshot | undefined {
  try {
    return buildMapStateSnapshot();
  } catch (err) {
    console.warn('[map-state] Could not describe the map for this turn:', err);
    return undefined;
  }
}

// Update message content
export const updateMessageContent = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  messageId: string,
  content: string,
) => {
  set((state) => {
    const message = state.messages[messageId];
    if (!message) return state;

    const updatedMessage = {
      ...message,
      parts: [
        {
          ...message.parts[0],
          content,
        },
        ...message.parts.slice(1),
      ],
    };

    return {
      messages: {
        ...state.messages,
        [messageId]: updatedMessage,
      },
    };
  });
};

// Update message status
export const updateMessageStatus = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  messageId: string,
  status: MessageStatus,
) => {
  set((state) => {
    const message = state.messages[messageId];
    if (!message) return state;

    // When transitioning to error, ensure eventData is populated
    if (status === 'error' && !message.eventData) {
      const errorPart = message.parts?.find(
        (part: MessagePart) => part.part_kind === 'error',
      );
      const messageMetadata = (
        message as { metadata?: Record<string, string> }
      ).metadata;

      return {
        messages: {
          ...state.messages,
          [messageId]: {
            ...message,
            status,
            eventType: 'error',
            eventData: {
              ...toErrorEventFields(
                (errorPart ?? messageMetadata) as
                  | Record<string, unknown>
                  | undefined,
                'An error occurred during message generation',
              ),
              response_id: message.message_id,
            },
          },
        },
      };
    }

    return {
      messages: {
        ...state.messages,
        [messageId]: {
          ...message,
          status,
        },
      },
    };
  });
};

// Append content to a streaming message (with defensive buffering)
export const appendToMessage = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  messageId: string,
  contentDelta: string,
) => {
  console.debug('appendToMessage called:', {
    messageId,
    contentDelta,
  });

  // First check if message exists before calling set()
  const currentState = get();
  const message = currentState.messages[messageId];

  // Check if message is in research phase - skip content updates during research
  // This allows content events to reach StatusProgressPanel but not update message content
  const isResearching = currentState.isMessageResearching(messageId);

  const researchPhase = currentState.getResearchPhase(messageId);

  // Enhanced debug logging for research state tracking

  console.debug(`Research state check for ${messageId}:`, {
    isResearching,
    researchPhase,
    researchProgressExists: !!currentState.researchProgress[messageId],
    researchProgressData: currentState.researchProgress[messageId],
    contentPreview:
      contentDelta.substring(0, 100) + (contentDelta.length > 100 ? '...' : ''),
  });

  if (!message) {
    console.warn(
      'Message not found in appendToMessage - using defensive buffering:',
      {
        targetId: messageId,
        availableIds: Object.keys(currentState.messages),
        storeSize: Object.keys(currentState.messages).length,
        currentStreamingId: currentState.currentStreamingId,
      },
    );

    // Create a synthetic content event for defensive buffering
    const syntheticEvent = {
      type: 'content',
      response_id: messageId,
      content: contentDelta,
      timestamp: new Date().toISOString(),
      sequence: 0,
      emit: true,
      persist: true,
    };

    // Use the same buffering logic as onContentEvent
    set((state) => {
      const currentBuffer = state.contentEventBuffer[messageId] || [];
      const updatedBuffer = [...currentBuffer, syntheticEvent];

      // Update defensive buffering stats
      const newBufferStats = {
        ...state.bufferStats,
        bufferedEvents: state.bufferStats.bufferedEvents + 1,
      };

      // Prevent buffer overflow
      const MAX_BUFFER_SIZE = 15; // Slightly higher for defensive buffering
      if (updatedBuffer.length > MAX_BUFFER_SIZE) {
        console.warn('Defensive buffer overflow for message:', messageId);
        // Drop oldest event to prevent memory issues
        updatedBuffer.shift();
      }

      const newState: any = {
        contentEventBuffer: {
          ...state.contentEventBuffer,
          [messageId]: updatedBuffer,
        },
        bufferTimeouts: { ...state.bufferTimeouts },
        bufferStats: newBufferStats,
      };

      // Set cleanup timeout if not already set
      if (!state.bufferTimeouts[messageId]) {
        const DEFENSIVE_BUFFER_TIMEOUT = 200; // Slightly longer timeout
        const timeoutId = setTimeout(() => {
          set((cleanupState) => {
            const { [messageId]: _, ...remainingBuffers } =
              cleanupState.contentEventBuffer;
            const { [messageId]: __, ...remainingTimeouts } =
              cleanupState.bufferTimeouts;

            return {
              contentEventBuffer: remainingBuffers,
              bufferTimeouts: remainingTimeouts,
            };
          });
        }, DEFENSIVE_BUFFER_TIMEOUT);

        newState.bufferTimeouts = {
          ...state.bufferTimeouts,
          [messageId]: timeoutId,
        };
      }

      console.debug('Content defensively buffered:', {
        messageId,
        bufferSize: updatedBuffer.length,
        totalBufferedEvents: newBufferStats.bufferedEvents,
      });

      return newState;
    });
    return; // Exit early - content is now buffered
  }

  // Message exists - proceed with normal processing
  set((state) => {
    console.debug('Found message, appending content:', {
      messageId,
      currentContent: message.parts[0]?.content || '',
      contentDelta,
      messageKind: message.kind,
      chatId: message.chat_id,
    });

    // create new message object to trigger re-render
    // Track all events that occur sequentially in the message
    // This allows us to properly segment different event types
    const existingEventHistory =
      (message.eventData?.eventHistory as { events: unknown[] } | undefined) || {
        events: [],
      };

    // Extract content block index and sequence if available
    const contentBlockIndex = message.eventData?.contentBlockIndex;
    const blockSequence = message.eventData?.blockSequence;

    // Add this content event to the history
    const updatedEventHistory = {
      events: [
        ...existingEventHistory.events,
        {
          type: 'content',
          content: contentDelta,
          contentBlockIndex: contentBlockIndex,
          blockSequence: blockSequence,
          sequence: existingEventHistory.events.length,
          timestamp: new Date().toISOString(),
          emit: true,
          persist: true,
        },
      ],
    };

    // Update message with new content and updated event history
    const updatedMessage = {
      ...message,
      parts: [
        {
          ...message.parts[0],
          content: (message.parts[0].content || '') + contentDelta,
        },
        ...message.parts.slice(1),
      ],
      // Keep track of all events for proper segmentation
      eventData: {
        ...(message.eventData || {}),
        eventHistory: updatedEventHistory,
      },
    };

    console.debug('Created updated message:', {
      messageId,
      newContent: updatedMessage.parts[0].content,
      contentLength: updatedMessage.parts[0].content.length,
    });

    // Get the chat ID for this message
    const chatId = message.chat_id;

    // Ensure message is in the active path for new chats
    const currentPath = state.activeMessagePath[chatId] || [];
    let updatedPath = [...currentPath];

    // If this is a new chat or message not in path, ensure both request and response are in the path
    if (currentPath.length === 0 || !currentPath.includes(messageId)) {
      if (message.kind === 'response' && message.parent_id) {
        // Make sure both the parent (user message) and this message are in the path
        updatedPath = [message.parent_id, messageId];
        console.debug('Ensuring message in active path:', updatedPath);
      }
    }

    const newState = {
      messages: {
        ...state.messages,
        [messageId]: updatedMessage,
      },
      currentStreamingId: messageId,
      // Ensure active message path is updated for new chats
      activeMessagePath: {
        ...state.activeMessagePath,
        [chatId]: updatedPath,
      },
    };

    console.debug('appendToMessage completed successfully:', {
      messageId,
      finalContentLength: newState.messages[messageId].parts[0].content.length,
      activePath: newState.activeMessagePath[chatId],
    });

    return newState;
  });
};

// Set the active path of messages for a chat
export const setActiveMessagePath = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
  messageIds: string[],
) => {
  // Deduplicate message IDs to prevent React key conflicts
  const uniqueMessageIds = messageIds.filter((id, index) => {
    return messageIds.indexOf(id) === index;
  });

  // Persist the selected branch leaf so it survives reload (#490). The leaf
  // is the tip of the path; on reload fetchMessages walks parents from it to
  // rebuild this exact branch.
  if (uniqueMessageIds.length > 0) {
    persistActiveLeaf(chatId, uniqueMessageIds[uniqueMessageIds.length - 1]);
  }

  set((state) => ({
    activeMessagePath: {
      ...state.activeMessagePath,
      [chatId]: uniqueMessageIds,
    },
  }));
};

// Get all children of a message
export const getMessageChildren = (
  get: () => MessageState,
  messageId: string,
) => {
  const { messages } = get();

  return Object.values(messages)
    .filter((m) => m.parent_id === messageId)
    .map((m) => m.message_id);
};

// Get all siblings of a message (same parent)
export const getMessageSiblings = (
  get: () => MessageState,
  messageId: string,
) => {
  const { messages } = get();
  const message = messages[messageId];
  if (!message || !message.parent_id) return [];

  const siblings = Object.values(messages)
    .filter((m) => m.parent_id === message.parent_id)
    .sort((a, b) => {
      // Sort by timestamp (oldest first)
      return new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime();
    })
    .map((m) => m.message_id);

  return siblings;
};

// Navigate between sibling messages (branches)
export const navigateMessageBranch = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
  messageId: string,
  direction: 'next' | 'previous',
) => {
  const { messages, activeMessagePath } = get();
  const currentPath = activeMessagePath[chatId] || [];
  if (currentPath.length === 0) return;

  const message = messages[messageId];
  if (!message) return;

  // Get siblings sorted by timestamp
  const siblings = getMessageSiblings(get, messageId);
  if (siblings.length === 0) return;

  // Find current index
  const currentIndex = siblings.indexOf(messageId);
  if (currentIndex === -1) return;

  let nextIndex;
  if (direction === 'next') {
    nextIndex = (currentIndex + 1) % siblings.length;
  } else {
    nextIndex = (currentIndex - 1 + siblings.length) % siblings.length;
  }

  // Find the sibling's messageId
  const siblingId = siblings[nextIndex];

  // Get current message index in path
  const pathIndex = currentPath.indexOf(messageId);
  if (pathIndex === -1) return;

  // Start new path with everything up to the navigation point
  const newPath = [...currentPath.slice(0, pathIndex), siblingId];

  // Track IDs that have already been included in the path to avoid duplicates
  const includedIds = new Set(newPath);

  // Helper function to get full descendant tree for a message
  const getDescendantTree = (parentId: string): string[] => {
    const children = Object.values(messages)
      .filter((m) => m.parent_id === parentId)
      .sort(
        (a, b) =>
          new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime(),
      );

    const result: string[] = [];
    for (const child of children) {
      // Only add if not already in the path
      if (!includedIds.has(child.message_id)) {
        result.push(child.message_id);
        includedIds.add(child.message_id);
        // Get descendants, but only ones not already included
        result.push(...getDescendantTree(child.message_id));
      }
    }
    return result;
  };

  // Get deduplicated descendant tree of the selected sibling
  const descendants = getDescendantTree(siblingId);

  // Add all descendants to the path
  newPath.push(...descendants);

  // Update the active path
  setActiveMessagePath(get, set, chatId, newPath);
};

// Edit message and regenerate a response
export const editMessage = async (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  startMessageGeneration: (
    chatId: string,
    content: string | MessagePart[],
    parentId?: string | null,
  ) => Promise<void>,
  messageId: string,
  newContent: string,
) => {
  const { messages } = get();
  const message = messages[messageId];
  if (!message) return;

  // Update the message content
  updateMessageContent(get, set, messageId, newContent);

  // We'll create a new branch rather than removing old messages
  try {
    // Generate new response for the edited message
    await startMessageGeneration(
      message.chat_id,
      newContent,
      message.parent_id,
    );

    // The new response becomes part of the active path automatically
  } catch (error) {
    console.error('Failed to generate new response:', error);
    set({ error: 'Failed to generate new response' });
  }
};

// Regenerate a response message from its EXISTING request (#614).
// The existing request's id is resubmitted as regenerate_request_id: the
// server validates ownership and reuses the id for the final user message,
// so no duplicate request row is created and the new response lands as a
// sibling under the original request.
export const regenerateMessage = async (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  startMessageGeneration: (
    chatId: string,
    content: string | MessagePart[],
    parentId?: string | null,
    options?: { regenerateRequestId?: string },
  ) => Promise<void>,
  messageId: string,
) => {
  const { messages, pendingRegenerateRequestId } = get();
  const message = messages[messageId];
  if (!message) return;

  // Only responses can be regenerated
  if (message.kind !== 'response') return;

  // Find the parent message (request)
  const parentId = message.parent_id;
  if (!parentId) return;

  const parentMessage = messages[parentId];
  if (!parentMessage) return;

  // Local click guard: one in-flight regenerate at a time. Cleared when the
  // submission resolves (success or failure) inside startMessageGeneration.
  if (pendingRegenerateRequestId) {
    console.debug(
      'Regenerate already pending, ignoring repeated click:',
      pendingRegenerateRequestId,
    );
    return;
  }

  // Get the original request content. Join all text parts (not parts[0]):
  // buildSubmissionParts pushes image/document parts BEFORE the text one, so
  // parts[0] is a file part for any message sent with an attachment and its
  // .content is undefined — regenerate would then submit empty text and the
  // server's stripped-text comparison 422s. Mirror the server, which joins
  // all text parts (same as buildMessagesFromTree above).
  const requestContent =
    parentMessage.parts
      ?.filter((p) => p.part_kind === 'text')
      .map((p) => p.content)
      .join('\n') || '';

  // Get the chat ID
  const chatId = message.chat_id;

  try {
    // Don't remove existing children - just create a new branch. The
    // regenerateRequestId makes the server reuse the existing request
    // instead of persisting a duplicate.
    await startMessageGeneration(
      chatId,
      requestContent,
      parentMessage.parent_id,
      { regenerateRequestId: parentId },
    );

    // After generation completes, update the active path to show the new branch
    // This happens automatically in startMessageGeneration's completion handler

    // Optionally update UI to indicate there are alternative branches
    console.debug('Created alternative branch via regeneration');
  } catch (error) {
    console.error('Failed to regenerate response:', error);
    set({ error: 'Failed to regenerate response' });
  }
};

// Check if a message has a next sibling
export const messageHasNextSibling = (
  get: () => MessageState,
  messageId: string,
) => {
  const { messages } = get();
  const message = messages[messageId];
  if (!message || !message.parent_id) return false;

  const siblings = getMessageSiblings(get, messageId);
  if (siblings.length <= 1) return false;

  // Sort siblings by timestamp
  siblings.sort((a, b) => {
    return new Date(messages[a].timestamp) > new Date(messages[b].timestamp)
      ? 1
      : -1;
  });

  const currentIndex = siblings.indexOf(messageId);
  return currentIndex < siblings.length - 1;
};

// Check if a message has a previous sibling
export const messageHasPreviousSibling = (
  get: () => MessageState,
  messageId: string,
) => {
  const { messages } = get();
  const message = messages[messageId];
  if (!message || !message.parent_id) return false;

  const siblings = getMessageSiblings(get, messageId);
  if (siblings.length <= 1) return false;

  // Sort siblings by timestamp
  siblings.sort((a, b) => {
    return new Date(messages[a].timestamp) > new Date(messages[b].timestamp)
      ? 1
      : -1;
  });

  const currentIndex = siblings.indexOf(messageId);
  return currentIndex > 0;
};

// Add document to message parts
export const addDocumentToMessage = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  messageId: string,
  documentEvent: DocumentEvent,
) => {
  set((state) => {
    const message = state.messages[messageId];
    if (!message) {
      console.warn('Message not found for document:', messageId);
      return state;
    }

    const { title, pointer, mime_type, page_count, word_count } = documentEvent;

    // Create document part that conforms to MessagePart interface
    const documentPart: MessagePart = {
      part_kind: 'document',
      content: title || 'Document', // Use title as content, fallback to 'Document'
      metadata: {
        pointer,
        mime_type,
        title,
        page_count,
        word_count,
      },
      timestamp: new Date().toISOString(),
    };

    // Add document part to message
    const updatedMessage = {
      ...message,
      parts: [...message.parts, documentPart],
    };

    console.debug('Added document part to message:', {
      messageId,
      title,
      pointer,
      mime_type,
    });

    return {
      messages: {
        ...state.messages,
        [messageId]: updatedMessage,
      },
    };
  });
};

export const startMessageGeneration = async (
  client: FangornClient,
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  chatId: string,
  content: string | MessagePart[] | any[],
  parentId: string | null = null,
  options: {
    regenerateRequestId?: string;
    /**
     * Acceptance point (#491): fires as soon as submitExecution returns a
     * real execution id — before the SSE stream is consumed. Queued-release
     * uses this to clear the queued item once the next submission is
     * accepted, instead of waiting for the next response to finish.
     */
    onAccepted?: (executionId: string) => void;
  } = {},
) => {
  const regenerateRequestId = options.regenerateRequestId ?? null;
  const textContent = Array.isArray(content)
    ? (content as Array<Record<string, unknown>>)
        .filter((p) => p.part_kind === 'text')
        .map((p) => String(p.content))
        .join('\n')
    : String(content);

  // Mirror backend: persisting a message bumps sessions.updated_at, so
  // reflect that locally to keep the sidebar order consistent without a
  // refetch.
  const nowIso = new Date().toISOString();
  set((state) => ({
    chats: state.chats.map((c) =>
      c.chat_id === chatId ? { ...c, updated_at: nowIso } : c,
    ),
  }));

  const agentId = useSettingsStore.getState().selectedAgentId;

  // Render the user's message optimistically at send time. The
  // server assigns real message ids, so this is a temp `pending-*` message
  // that onResponseStartEvent swaps for the server-assigned request message.
  // Without it the typed message is invisible until response_start arrives —
  // and silently lost if the stream never starts.
  //
  // Regeneration (#614) reuses the EXISTING persisted request: no optimistic
  // request is created (the original is already rendered), and the in-flight
  // regenerate is tracked separately so repeated clicks are ignored until
  // the submission resolves.
  const optimisticId = regenerateRequestId ? null : `pending-${generateUUID()}`;
  const optimisticNow = new Date().toISOString();
  const optimisticParts: MessagePart[] = Array.isArray(content)
    ? (content as MessagePart[])
    : [{ content: textContent, part_kind: 'text', timestamp: optimisticNow }];

  set((state) => {
    const base = {
      isStreaming: true,
      pendingChatId: chatId,
      pendingContent: content,
      pendingParentId: parentId,
      pendingOptimisticId: optimisticId,
      pendingRegenerateRequestId: regenerateRequestId,
      error: null,
    };

    if (!optimisticId) {
      // Regenerate: the request message already exists — no optimistic copy.
      return base;
    }

    const chatMessages = state.messagesByChat[chatId] || [];
    const messagePath = [...(state.activeMessagePath[chatId] || [])];
    messagePath.push(optimisticId);

    return {
      ...base,
      messages: {
        ...state.messages,
        [optimisticId]: {
          message_id: optimisticId,
          chat_id: chatId,
          parent_id: parentId,
          kind: 'request',
          parts: optimisticParts,
          timestamp: optimisticNow,
          status: 'sending' as MessageStatus,
        },
      },
      messagesByChat: {
        ...state.messagesByChat,
        [chatId]: [...chatMessages, optimisticId],
      },
      activeMessagePath: {
        ...state.activeMessagePath,
        [chatId]: messagePath,
      },
    };
  });

  // Send ONLY the new user message. The server is the source of truth for the
  // conversation: it rebuilds prior-turn history — including the tool-call /
  // tool-return state a text-only client cannot faithfully round-trip — from
  // its own message store, walking the branch selected by parent_message_id
  // (#704). The client no longer assembles messages[]; that redundant tree-walk
  // (buildMessagesFromTree) dropped tool state and is gone.
  const submission: ExecutionSubmission = {
    params: {
      type: 'agent',
      agent_id: agentId,
      messages: [{ role: 'user', content: textContent }],
      session_id: chatId,
      parent_message_id: parentId ?? undefined,
      regenerate_request_id: regenerateRequestId ?? undefined,
      // What this browser can answer during the turn. The workbench can always
      // capture a map for ui.snapshot() (the agent's own map actions open one
      // when the layout has none, and a capture with no map open replies
      // "No map is open"), and it always reports its maps for ui.state().
      client_capabilities: ['map_snapshot', 'map_state'],
      // What the user's maps show right now, so the agent can see them.
      ui_state: currentMapState(),
    },
  };

  const abortController = new AbortController();
  // Register per-chat stream control. The execution id is unknown until
  // submitExecution returns — a Stop during this window sets cancelRequested
  // on THIS control object instead of cancelling with an empty id (#615).
  setStreamControl(chatId, {
    abortController,
    executionId: null,
    phase: 'submitting',
    cancelRequested: false,
    client,
  });
  // Legacy compat
  setCurrentAbortController(abortController);
  setCurrentClient(client);

  try {
    const { execution_id } = await client.entmoot.submitExecution(
      submission,
    );
    // Submission accepted — release the regenerate click guard so a later
    // regenerate (for another response) isn't blocked by this one.
    if (regenerateRequestId) {
      set({ pendingRegenerateRequestId: null });
    }
    setCurrentExecutionId(execution_id);
    // UPDATE the existing control (same object identity) with the real
    // execution id — never replace it, so a Stop that captured the control
    // mid-submission stays attached (#615).
    const control = updateStreamControl(chatId, {
      executionId: execution_id,
      phase: 'streaming',
    });
    // Acceptance point (#491): the submission owns a real execution id.
    options.onAccepted?.(execution_id);
    // Bind an unbound queued submission (queued during the submit race) to
    // the real execution so its terminal event — and only its — releases it.
    const raceQueued = get().queuedSubmissions?.[chatId];
    if (
      raceQueued &&
      raceQueued.status === 'queued' &&
      raceQueued.followsExecutionId === null
    ) {
      set((state) => ({
        queuedSubmissions: {
          ...state.queuedSubmissions,
          [chatId]: { ...raceQueued, followsExecutionId: execution_id },
        },
      }));
    }

    // Stop was pressed while the submission was in flight: cancel the REAL

    // execution now that its id exists. The SSE loop below still runs so
    // response_end(status="cancelled") remains the authoritative terminal.
    if (control?.cancelRequested) {
      void requestExecutionCancel(chatId, control);
    }

    // Consume the stream with mid-generation reconnect (idle watchdog plus
    // liveness check) until the lead's terminal event — see
    // consumeExecutionStream.
    await consumeExecutionStream({
      client,
      executionId: execution_id,
      signal: abortController.signal,
      onEvent: (event) => {
        if (event?.type === 'ui_action' || event?.type === 'artifact') {
          console.debug(`[SSE] ${event.type} event:`, event);
        }
        handleStreamingEvent(get, set, event);
      },
    });

    if (get().isStreaming) {
      set({ isStreaming: false, currentStreamingId: null });
    }
  } catch (error: unknown) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      console.debug('SSE stream aborted by user');
      // An abort mid-submission must still release the regenerate guard.
      if (regenerateRequestId && get().pendingRegenerateRequestId) {
        set({ pendingRegenerateRequestId: null });
      }
      return;
    }

    const message =
      error instanceof Error
        ? error.message
        : 'Stream generation failed';
    console.error('startMessageGeneration error:', message);

    set((state) => ({
      error: message,
      isStreaming: false,
      currentStreamingId: null,
      pendingChatId: null,
      pendingContent: null,
      pendingParentId: null,
      pendingOptimisticId: null,
      // Failed regenerate submission releases the click guard so the
      // analyst can retry.
      pendingRegenerateRequestId: null,
      // Keep the optimistic message visible in an error state so the
      // analyst sees the send failed (instead of the message vanishing)
      // and can copy/retry it. (Regenerate has no optimistic message.)
      messages: optimisticId && state.messages[optimisticId]
        ? {
            ...state.messages,
            [optimisticId]: {
              ...state.messages[optimisticId],
              status: 'error' as MessageStatus,
            },
          }
        : state.messages,
    }));
  } finally {
    // Compare-and-clear the per-chat stream control: only remove the entry
    // if it still belongs to THIS stream (same AbortController). An old
    // stream's finalizer must never delete a replacement stream's control
    // (#615). This retained control also carries the execution/client
    // association needed by queued-submission release (#491).
    clearStreamControl(chatId, { abortController });
    // Release the legacy '__legacy__' mirror only when it is still THIS
    // stream's controller — never clear the whole registry, which would
    // delete other chats' live controls (#615).
    clearStreamControl('__legacy__', { abortController });
  }
};

// Clear all messages
export const clearMessages = (
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
) => {
  set((state) => ({
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
    pendingRegenerateRequestId: null,
    queuedSubmissions: {},
    missingChatIds: {},
    error: null,
    chats: state.chats, // Keep existing chats instead of clearing them
    isLoadingChats: false,
    handlersInitialized: false, // Reset handler initialization flag
    messageStatus: {},
    messageMetadata: {},
    usageStats: {},
  }));
};
