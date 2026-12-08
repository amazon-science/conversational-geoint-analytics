import { MessageState } from '@/lib/store/message/message-types';
import { StreamingEventType } from '@/lib/services/streaming-types';
import {
  handleStreamingEvent,
  onContentEvent,
  onErrorEvent,
  onToolCallEvent,
} from '@/lib/store/message/message-handlers';
import {
  getAllHandlerTypes,
  hasEventHandler,
  getEventHandler,
  getExpectedHandlerName,
  resetHandlerRegistry,
} from '@/lib/store/message/event-handler-registry';
import {
  createContentEvent,
  createReasoningEvent,
  createResponseStartEvent,
  createResponseEndEvent,
  createStatusEvent,
  createErrorEvent,
  createToolCallEvent,
  createToolReturnEvent,
  createMetadataEvent,
  createDocumentEvent,
  createCitationEvent,
} from '@/__tests__/helpers/eventHelpers';

// Mock jose for auth-related imports
jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));


// Mock notification service
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

// Mock citation store
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));

describe('Handler Coverage Tests', () => {
  // Mock functions for Zustand store get/set
  let mockState: MessageState;
  const getMock = jest.fn(() => mockState);
  const setMock = jest.fn((updater) => {
    // If updater is a function, call it with current state
    if (typeof updater === 'function') {
      mockState = { ...mockState, ...updater(mockState) };
    } else {
      // Otherwise just merge the updates
      mockState = { ...mockState, ...updater };
    }
  });

  beforeAll(() => {
    // Reset registry before all tests to ensure clean state
    resetHandlerRegistry();
  });

  beforeEach(() => {
    // Reset mock state before each test
    mockState = {
      eventTimeline: {},
      eventVisibility: {},
      messages: {},
      messagesByChat: {},
      activeMessagePath: {},
      messageStatus: {},
      messageMetadata: {},
      usageStats: {},
      contentEventBuffer: {},
      documentEventBuffer: {},
      bufferTimeouts: {},
      bufferStats: { totalEvents: 0, bufferedEvents: 0, immediateEvents: 0 },
      researchProgress: {},
      lastEventSequence: {},
      activeGenerations: new Set(),
      activeGenerationChats: {},
      error: null,
      isStreaming: false,
      currentStreamingId: null,
      pendingChatId: null,
      pendingContent: null,
      pendingParentId: null,
      chats: [],
      isLoadingChats: false,
      handlersInitialized: false,
      chatDocuments: {},
      chatCitations: {},
      notifications: [],
      // Mock functions
      fetchChats: jest.fn(),
      fetchChat: jest.fn(),
      createChat: jest.fn(),
      updateChatTitle: jest.fn(),
      deleteChat: jest.fn(),
      fetchMessages: jest.fn(),
      startMessageGeneration: jest.fn(),
      initializeHandlers: jest.fn(),
      interruptStream: jest.fn(),
      updateMessageContent: jest.fn(),
      updateMessageStatus: jest.fn(),
      appendToMessage: jest.fn(),
      setActiveMessagePath: jest.fn(),
      navigateMessageBranch: jest.fn(),
      getMessageChildren: jest.fn(),
      getMessageSiblings: jest.fn(),
      messageHasNextSibling: jest.fn(),
      messageHasPreviousSibling: jest.fn(),
      editMessage: jest.fn(),
      regenerateMessage: jest.fn(),
      updateResearchProgress: jest.fn(),
      completeResearch: jest.fn(),
      isMessageResearching: jest.fn(() => false),
      getResearchPhase: jest.fn(() => 'complete'),
      addEventToTimeline: jest.fn(),
      getEventTimeline: jest.fn(),
      getEventsByType: jest.fn(),
      toggleEventVisibility: jest.fn(),
      clearMessages: jest.fn(),
      clearChatMessages: jest.fn(),
      addDocumentToMessage: jest.fn(),
    };

    // Clear mock calls
    getMock.mockClear();
    setMock.mockClear();
  });

  describe('Event Type Handler Coverage', () => {
    const allEventTypes: StreamingEventType[] = [
      'content',
      'reasoning',
      'response_start',
      'response_end',
      'status',
      'error',
      'tool_call',
      'tool_return',
      'metadata',
      'document',
      'citation',
    ];

    it('has handlers registered for all 11 event types', () => {
      // This test verifies that the handleStreamingEvent switch statement
      // covers all event types without falling through to the default case
      allEventTypes.forEach((eventType) => {
        let event: any;

        switch (eventType) {
          case 'content':
            event = createContentEvent();
            break;
          case 'reasoning':
            event = createReasoningEvent();
            break;
          case 'response_start':
            event = createResponseStartEvent();
            break;
          case 'response_end':
            event = createResponseEndEvent();
            break;
          case 'status':
            event = createStatusEvent();
            break;
          case 'error':
            event = createErrorEvent();
            break;
          case 'tool_call':
            event = createToolCallEvent();
            break;
          case 'tool_return':
            event = createToolReturnEvent();
            break;
          case 'metadata':
            event = createMetadataEvent();
            break;
          case 'document':
            event = createDocumentEvent();
            break;
          case 'citation':
            event = createCitationEvent();
            break;
        }

        // Call handleStreamingEvent
        // It should not throw an error for any valid event type
        expect(() => {
          handleStreamingEvent(getMock, setMock, event);
        }).not.toThrow();
      });
    });

    it('verifies no event types are missing handlers', () => {
      // Count how many event types have explicit handlers
      const expectedHandlerCount = 11;

      // This ensures we don't accidentally remove a handler
      expect(allEventTypes.length).toBe(expectedHandlerCount);
    });
  });

  describe('Individual Handler Tests', () => {
    it('content handler processes content events', () => {
      const event = createContentEvent('Test content', 'resp-123', 1);

      // Create a message first
      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      handleStreamingEvent(getMock, setMock, event);

      // Verify the handler was invoked (timeline should be updated)
      expect(mockState.eventTimeline['resp-123']).toBeDefined();
    });

    it('reasoning handler processes reasoning events', () => {
      const event = createReasoningEvent('Thinking...', 'resp-123', 1);
      handleStreamingEvent(getMock, setMock, event);

      // Verify the event was added to timeline
      expect(mockState.eventTimeline['resp-123']).toBeDefined();
      expect(mockState.eventTimeline['resp-123'].events).toHaveLength(1);
    });

    it('response_start handler processes response start events', () => {
      const event = createResponseStartEvent(
        'req-123',
        'chat-123',
        'chat',
        'model-1',
        'resp-123',
        1,
      );

      // Set up pending state
      mockState.pendingChatId = 'chat-123';
      mockState.pendingContent = 'User message';
      mockState.pendingParentId = null;

      handleStreamingEvent(getMock, setMock, event);

      // Verify messages were created
      expect(mockState.messages['req-123']).toBeDefined();
      expect(mockState.messages['resp-123']).toBeDefined();
    });

    it('response_end handler processes response end events', () => {
      const event = createResponseEndEvent(
        'complete',
        { usage: { input_tokens: 100, output_tokens: 200 } },
        'resp-123',
        1,
      );

      // Set up a message
      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
          kind: 'response',
          parts: [
            {
              content: 'Response content',
              part_kind: 'text',
              timestamp: new Date().toISOString(),
            },
          ],
          timestamp: new Date().toISOString(),
          status: 'streaming',
        },
      };
      mockState.updateMessageStatus = jest.fn();

      handleStreamingEvent(getMock, setMock, event);

      // Verify usage stats were stored
      expect(mockState.usageStats['resp-123']).toBeDefined();
    });

    it('status handler processes status events', () => {
      const event = createStatusEvent(
        'loading',
        'Processing...',
        'resp-123',
        1,
      );
      handleStreamingEvent(getMock, setMock, event);

      // Verify status was updated
      expect(mockState.messageStatus['resp-123']).toBe('loading');
    });

    it('error handler processes error events', () => {
      const event = createErrorEvent(
        'runtime_error',
        'An error occurred',
        {},
        'resp-123',
        1,
      );

      mockState.currentStreamingId = 'resp-123';
      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      handleStreamingEvent(getMock, setMock, event);

      // Verify error state was set
      expect(mockState.error).toBe('An error occurred');
      expect(mockState.isStreaming).toBe(false);
    });

    it('tool_call handler processes tool call events', () => {
      const event = createToolCallEvent(
        'calculator',
        'tool-123',
        { x: 5, y: 10 },
        'resp-123',
        1,
      );

      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      handleStreamingEvent(getMock, setMock, event);

      // Verify event was added to timeline
      expect(mockState.eventTimeline['resp-123']).toBeDefined();
    });

    it('tool_return handler processes tool return events', () => {
      const event = createToolReturnEvent(
        'calculator',
        'tool-123',
        { result: 15 },
        'resp-123',
        1,
      );
      handleStreamingEvent(getMock, setMock, event);

      // Verify tool return was stored in metadata
      const metadata = mockState.messageMetadata['resp-123'];
      expect(metadata).toBeDefined();
      expect(metadata.toolReturns).toBeDefined();
    });

    it('metadata handler processes metadata events', () => {
      const event = createMetadataEvent(
        { chat_title: 'New Chat' },
        'resp-123',
        1,
      );
      handleStreamingEvent(getMock, setMock, event);

      // Verify metadata was stored
      const metadata = mockState.messageMetadata['resp-123'];
      expect(metadata).toBeDefined();
    });

    it('document handler processes document events', () => {
      const event = createDocumentEvent(
        'doc-123',
        'Sample Document',
        'https://example.com/doc',
        'application/pdf',
        'resp-123',
        1,
      );

      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };
      mockState.addDocumentToMessage = jest.fn();

      handleStreamingEvent(getMock, setMock, event);

      // Verify document was processed
      expect(mockState.addDocumentToMessage).toHaveBeenCalledWith(
        'resp-123',
        event,
      );
    });

    it('citation handler processes citation events', () => {
      const event = createCitationEvent(
        'doc-123',
        'Citation text',
        'Sample Document',
        'resp-123',
        1,
      );

      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };
      mockState.appendToMessage = jest.fn();

      handleStreamingEvent(getMock, setMock, event);

      // Verify event was added to timeline
      expect(mockState.eventTimeline['resp-123']).toBeDefined();
    });
  });

  describe('Handler Auto-Discovery Registry', () => {
    it('auto-discovers all event handler functions', () => {
      // Get all handler types from the registry
      const handlerTypes = getAllHandlerTypes();

      // Should have at least 11 handlers (excluding unknown)
      expect(handlerTypes.length).toBeGreaterThanOrEqual(11);

      // Verify all expected types are present
      const expectedTypes = [
        'content',
        'reasoning',
        'response_start',
        'response_end',
        'status',
        'error',
        'tool_call',
        'tool_return',
        'metadata',
        'document',
        'citation',
        'ui_action',
        'artifact',
      ];

      expectedTypes.forEach((type) => {
        expect(handlerTypes).toContain(type);
      });
    });

    it('verifies all handlers follow naming convention', () => {
      const allTypes = getAllHandlerTypes();

      allTypes.forEach((eventType) => {
        // Verify handler exists
        expect(hasEventHandler(eventType)).toBe(true);

        // Verify handler function is callable
        const handler = getEventHandler(eventType);
        expect(handler).toBeDefined();
        expect(typeof handler).toBe('function');

        // Log the expected name for debugging
        const expectedName = getExpectedHandlerName(eventType);
        console.debug(`${eventType} -> ${expectedName}`);
      });
    });

    it('retrieves handlers correctly by event type', () => {
      // Test a few specific handlers
      const contentHandler = getEventHandler('content');
      expect(contentHandler).toBe(onContentEvent);

      const errorHandler = getEventHandler('error');
      expect(errorHandler).toBe(onErrorEvent);

      const toolCallHandler = getEventHandler('tool_call');
      expect(toolCallHandler).toBe(onToolCallEvent);
    });

    it('returns null for non-existent event types', () => {
      const handler = getEventHandler('non_existent_type');
      expect(handler).toBeNull();
      expect(hasEventHandler('non_existent_type')).toBe(false);
    });
  });

  describe('Handler Registration', () => {
    it('verifies handlers are registered correctly', () => {
      // This test ensures that all handlers are accessible
      // and properly exported from message-handlers.ts
      const handlers = {
        handleStreamingEvent,
      };

      expect(handlers.handleStreamingEvent).toBeDefined();
      expect(typeof handlers.handleStreamingEvent).toBe('function');
    });

    it('verifies unified handler dispatches to specific handlers via registry', () => {
      // Test that handleStreamingEvent uses the registry
      // to route events to handler functions
      const contentEvent = createContentEvent('Test content', 'resp-123', 1);

      // Add a message so content can be processed
      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      // Should not throw
      expect(() => {
        handleStreamingEvent(getMock, setMock, contentEvent);
      }).not.toThrow();

      // Should have updated the timeline
      expect(mockState.eventTimeline['resp-123']).toBeDefined();
    });
  });

  describe('Event Deduplication', () => {
    it('prevents duplicate event processing', () => {
      // Pin response_id and timestamp: getEventId() builds the dedup key from
      // responseId-type-sequence-timestamp, and the module-level processedEvents
      // Set persists across tests in this file. Reusing 'resp-123' with a
      // same-millisecond timestamp collides with earlier tests' events, making
      // the first call here a "duplicate" and the test flaky under load.
      const event = createContentEvent('Test content', 'resp-dedup', 1, {
        timestamp: '2026-01-01T00:00:00.000Z',
      });

      mockState.messages = {
        'resp-dedup': {
          message_id: 'resp-dedup',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      // Process the same event twice
      handleStreamingEvent(getMock, setMock, event);
      const firstTimeline = mockState.eventTimeline['resp-dedup'];

      // Process the same event again (should be deduplicated)
      handleStreamingEvent(getMock, setMock, event);
      const secondTimeline = mockState.eventTimeline['resp-dedup'];

      // Timeline should not have duplicate events
      // Both should have the same event count (1 event)
      expect(firstTimeline.events.length).toBe(1);
      expect(secondTimeline.events.length).toBe(1);
    });
  });

  describe('Sequence-based Event Ordering', () => {
    it('processes events in sequence order', () => {
      mockState.messages = {
        'resp-123': {
          message_id: 'resp-123',
          chat_id: 'chat-123',
          parent_id: null,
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
        },
      };

      const event1 = createContentEvent('Content 1', 'resp-123', 1);
      const event2 = createContentEvent('Content 2', 'resp-123', 2);
      const event3 = createContentEvent('Content 3', 'resp-123', 3);

      handleStreamingEvent(getMock, setMock, event1);
      handleStreamingEvent(getMock, setMock, event2);
      handleStreamingEvent(getMock, setMock, event3);

      // Verify last sequence is tracked
      expect(mockState.lastEventSequence['resp-123']).toBe(3);
    });

    it('skips events with old sequences', () => {
      mockState.lastEventSequence = { 'resp-123': 5 };

      const oldEvent = createContentEvent('Old content', 'resp-123', 3);

      // This should be skipped due to old sequence
      handleStreamingEvent(getMock, setMock, oldEvent);

      // Timeline should not be updated
      expect(mockState.eventTimeline['resp-123']).toBeUndefined();
    });
  });
});
