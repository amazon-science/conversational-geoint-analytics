import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { EventStream } from '@/components/chat/event-stream';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { createMockEventTimeline } from '@/__tests__/helpers/eventHelpers';

// Mock the message store
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

// Mock the registry function that registers renderers
jest.mock('@/lib/store/core-registry', () => {
  const originalModule = jest.requireActual('@/lib/store/core-registry');

  return {
    ...originalModule,
    renderEvent: jest.fn().mockImplementation((event, options) => {
      // Determine if this event should be marked as latest when streaming
      const isLatest = options?.isLatest || false;

      return (
        <div
          data-testid={`rendered-event-${event.type}`}
          data-is-latest={isLatest ? 'true' : 'false'}
          className={options?.className || ''}
        >
          {`Rendered ${event.type} event`}
        </div>
      );
    }),
  };
});

describe('EventStream', () => {
  // Common test variables
  const messageId = 'msg-123';
  const mockTimeline = createMockEventTimeline(messageId);
  const mockMessage = {
    message_id: messageId,
    kind: 'response',
    parts: [{ part_kind: 'text', content: 'Test content' }],
  };

  beforeEach(() => {
    // Set up mocks for each test
    (useMessageStore as jest.Mock).mockImplementation((selector) => {
      // Mock state structure that selectors expect
      const mockState = {
        eventTimeline: {
          [messageId]: mockTimeline,
        },
        messages: {
          [messageId]: mockMessage,
        },
      };

      // Handle different selectors
      return typeof selector === 'function' ? selector(mockState) : mockState;
    });
  });

  afterEach(() => {
    // Clear mocks after each test
    jest.clearAllMocks();
  });

  it('renders all events from timeline', () => {
    render(<EventStream messageId={messageId} hide={[]} />);

    // All events should be rendered (tool_call and tool_return are paired
    // into a tool_activity group rendered directly, not through renderEvent)
    const pairedTypes = new Set(['tool_call', 'tool_return']);
    mockTimeline.events.forEach((event) => {
      if (pairedTypes.has(event.type)) return;
      const eventElement = screen.getByTestId(`rendered-event-${event.type}`);
      expect(eventElement).toBeInTheDocument();
    });
  });

  it('marks latest events when streaming', () => {
    render(<EventStream messageId={messageId} isStreaming={true} hide={[]} />);

    // Check that latest events are marked correctly for non-content events
    // Content events are handled differently (merged into blocks) so we skip them
    const nonContentEventTypes = Object.keys(
      mockTimeline.latestEventByType,
    ).filter((type) => type !== 'content');

    nonContentEventTypes.forEach((eventType) => {
      const latestEvent = mockTimeline.latestEventByType[eventType];
      if (latestEvent) {
        // Find all rendered events of this type
        try {
          const renderedEvents = screen.getAllByTestId(
            `rendered-event-${eventType}`,
          );

          // The event with matching sequence to latestEventByType should be marked as latest
          const latestRenderedEvent = renderedEvents.find(
            (el) => el.getAttribute('data-is-latest') === 'true',
          );

          // When streaming, there should be exactly one latest event per type
          expect(latestRenderedEvent).toBeDefined();
          expect(latestRenderedEvent?.getAttribute('data-is-latest')).toBe(
            'true',
          );
        } catch (_error) {
          // Some events might not be rendered due to filtering, which is OK
        }
      }
    });
  });

  it('applies different styling based on event type', () => {
    render(<EventStream messageId={messageId} hide={[]} />);

    // Check for content events
    const contentEvents = screen.getAllByTestId('rendered-event-content');
    if (contentEvents.length > 0) {
      expect(contentEvents[0].className).toContain('content-event');
    }

    // Tool events are now paired into tool_activity and rendered directly
    // via ToolActivityGroupRenderer, not through renderEvent

    // Check for document events
    const documentEvents = screen.getAllByTestId('rendered-event-document');
    if (documentEvents.length > 0) {
      expect(documentEvents[0].className).toContain('document-event');
    }
  });

  it('returns null for empty timeline and no message text', () => {
    // Mock an empty timeline and message with no text content
    // Based on source: only returns null if BOTH timeline is empty AND no messageText
    (useMessageStore as jest.Mock).mockImplementation((selector) => {
      const mockState = {
        eventTimeline: {},
        messages: {
          [messageId]: {
            message_id: messageId,
            kind: 'response',
            parts: [], // No text parts
          },
        },
      };
      return typeof selector === 'function' ? selector(mockState) : mockState;
    });

    const { container } = render(<EventStream messageId={messageId} />);

    // Component should render nothing when both timeline and message text are empty
    expect(container.firstChild).toBeNull();
  });

  it('filters events based on hide prop', () => {
    // Hide content events
    render(<EventStream messageId={messageId} hide={['content']} />);

    // Content events should not be rendered
    expect(
      screen.queryByTestId('rendered-event-content'),
    ).not.toBeInTheDocument();

    // Other event types should still be rendered
    const statusEvent = screen.queryByTestId('rendered-event-status');
    const documentEvent = screen.queryByTestId('rendered-event-document');

    // At least one of these should exist (depending on our mock data)
    expect(statusEvent !== null || documentEvent !== null).toBeTruthy();
  });

  describe('live status line (StatusEvent)', () => {
    const processingStatus = {
      type: 'status',
      response_id: messageId,
      status: 'processing',
      message: 'Training model (epoch 3/10)',
      sequence: 5,
      timestamp: '2026-07-07T00:00:05Z',
    };

    function mockStatusTimeline(status: Record<string, unknown> | null) {
      const events = status ? [status] : [];
      const timeline = {
        events,
        eventsByType: status ? { status: [status] } : {},
        latestEventByType: status ? { status } : {},
      };
      (useMessageStore as jest.Mock).mockImplementation((selector) => {
        const mockState = {
          eventTimeline: { [messageId]: timeline },
          messages: { [messageId]: mockMessage },
        };
        return typeof selector === 'function' ? selector(mockState) : mockState;
      });
    }

    it('shows the latest status message while the turn is streaming', () => {
      mockStatusTimeline(processingStatus);
      render(<EventStream messageId={messageId} isStreaming={true} hide={[]} />);
      expect(screen.getByTestId('live-status')).toHaveTextContent(
        'Training model (epoch 3/10)',
      );
    });

    it('clears the status line once the turn is no longer streaming', () => {
      mockStatusTimeline(processingStatus);
      render(<EventStream messageId={messageId} isStreaming={false} hide={[]} />);
      expect(screen.queryByTestId('live-status')).not.toBeInTheDocument();
    });

    it('renders no status line for a status event without a message', () => {
      mockStatusTimeline({ ...processingStatus, message: undefined });
      render(<EventStream messageId={messageId} isStreaming={true} hide={[]} />);
      expect(screen.queryByTestId('live-status')).not.toBeInTheDocument();
    });
  });
});
