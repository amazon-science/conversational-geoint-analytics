import {
  addEventToTimeline,
  getEventTimeline,
  getEventsByType,
} from '@/lib/store/message/message-handlers';
import { MessageState } from '@/lib/store/message/message-types';
import {
  createContentEvent,
  createStatusEvent,
} from '@/__tests__/helpers/eventHelpers';

// Mock problematic ESM modules
jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

describe('message-handlers timeline functions', () => {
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

  beforeEach(() => {
    // Reset mock state before each test
    mockState = {
      eventTimeline: {},
      // Add other required MessageState properties with empty defaults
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
      error: null,
      isStreaming: false,
      currentStreamingId: null,
      pendingChatId: null,
      pendingContent: null,
      pendingParentId: null,
      chats: [],
      isLoadingChats: false,
      handlersInitialized: false,
      // Mock functions - not used in our tests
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
      isMessageResearching: jest.fn(),
      getResearchPhase: jest.fn(),
      addEventToTimeline: jest.fn(),
      getEventTimeline: jest.fn(),
      getEventsByType: jest.fn(),
      clearMessages: jest.fn(),
      clearChatMessages: jest.fn(),
      addDocumentToMessage: jest.fn(),
    };

    // Clear mock calls
    getMock.mockClear();
    setMock.mockClear();
  });

  describe('addEventToTimeline', () => {
    it('adds a new event to an empty timeline', () => {
      const responseId = 'resp-123';
      const event = createContentEvent('Hello, world!', responseId);

      addEventToTimeline(getMock, setMock, event);

      // Check that the set function was called
      expect(setMock).toHaveBeenCalled();

      // Verify the updated state
      expect(mockState.eventTimeline[responseId]).toBeDefined();
      expect(mockState.eventTimeline[responseId].events).toHaveLength(1);
      expect(mockState.eventTimeline[responseId].events[0]).toEqual(event);
      expect(
        mockState.eventTimeline[responseId].eventsByType.content,
      ).toHaveLength(1);
      expect(
        mockState.eventTimeline[responseId].latestEventByType.content,
      ).toEqual(event);
    });

    it('adds events to existing timeline preserving order', () => {
      const responseId = 'resp-123';
      const event1 = createContentEvent('First message', responseId, 1);
      const event2 = createStatusEvent('info', 'Status update', responseId, 2);
      const event3 = createContentEvent('Second message', responseId, 3);

      // Add events sequentially
      addEventToTimeline(getMock, setMock, event1);
      addEventToTimeline(getMock, setMock, event2);
      addEventToTimeline(getMock, setMock, event3);

      // Verify the updated state
      const timeline = mockState.eventTimeline[responseId];
      expect(timeline.events).toHaveLength(3);
      expect(timeline.events[0]).toEqual(event1);
      expect(timeline.events[1]).toEqual(event2);
      expect(timeline.events[2]).toEqual(event3);

      // Check type-specific collections
      expect(timeline.eventsByType.content).toHaveLength(2);
      expect(timeline.eventsByType.status).toHaveLength(1);

      // Check latest events
      expect(timeline.latestEventByType.content).toEqual(event3); // Latest content event
      expect(timeline.latestEventByType.status).toEqual(event2); // Latest status event
    });
  });

  describe('getEventTimeline', () => {
    it('returns null for non-existent timeline', () => {
      const result = getEventTimeline(getMock, 'non-existent-id');
      expect(result).toBeNull();
    });

    it('returns the timeline for an existing response ID', () => {
      const responseId = 'resp-123';
      const event = createContentEvent('Test message', responseId);

      // Add an event to create a timeline
      addEventToTimeline(getMock, setMock, event);

      // Get the timeline
      const result = getEventTimeline(getMock, responseId);

      // Verify result
      expect(result).not.toBeNull();
      expect(result?.events).toHaveLength(1);
      expect(result?.events[0]).toEqual(event);
    });
  });

  describe('getEventsByType', () => {
    it('returns empty array for non-existent timeline', () => {
      const result = getEventsByType(getMock, 'non-existent-id', 'content');
      expect(result).toEqual([]);
    });

    it('returns empty array for non-existent event type', () => {
      const responseId = 'resp-123';
      // Add a content event
      addEventToTimeline(
        getMock,
        setMock,
        createContentEvent('Test', responseId),
      );

      // Try to get events of a type that doesn't exist
      const result = getEventsByType(getMock, responseId, 'tool_call');
      expect(result).toEqual([]);
    });

    it('returns events of specified type', () => {
      const responseId = 'resp-123';
      const contentEvent1 = createContentEvent('Content 1', responseId, 1);
      const contentEvent2 = createContentEvent('Content 2', responseId, 3);
      const statusEvent = createStatusEvent('info', 'Status', responseId, 2);

      // Add mixed events
      addEventToTimeline(getMock, setMock, contentEvent1);
      addEventToTimeline(getMock, setMock, statusEvent);
      addEventToTimeline(getMock, setMock, contentEvent2);

      // Get only content events
      const contentEvents = getEventsByType(getMock, responseId, 'content');
      expect(contentEvents).toHaveLength(2);
      expect(contentEvents[0]).toEqual(contentEvent1);
      expect(contentEvents[1]).toEqual(contentEvent2);

      // Get only status events
      const statusEvents = getEventsByType(getMock, responseId, 'status');
      expect(statusEvents).toHaveLength(1);
      expect(statusEvents[0]).toEqual(statusEvent);
    });
  });
});
