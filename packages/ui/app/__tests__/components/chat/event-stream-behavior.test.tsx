/**
 * Contract of EventStream (components/chat/event-stream.tsx):
 *
 * Given a messageId, EventStream reads the message's event timeline from the
 * store and renders a chronological view of the response:
 *
 * - Lifecycle/metadata events (metadata, response_start, response_end) are
 *   hidden by default; `hide` overrides which types are suppressed.
 * - Rendering preferences (context): document events are excluded when
 *   inlineDocuments is off; citation events when inlineCitations is off;
 *   per-event timestamps appear when showEventTimestamps is on; clicking an
 *   event toggles its expansion state in the preferences provider.
 * - Consecutive content tokens are merged into a single content block.
 *   Only CONTENT-SEGMENTING events (ContentSegmentingEventType from the
 *   OpenAPI contract: tool_call/tool_return, artifact, error)
 *   split a content block. Everything else — citations, documents, status,
 *   reasoning, metadata, ui_action, and unknown/future types — is ambient
 *   and must NOT split a streaming markdown document.
 * - tool_call/tool_return pairs are fused into tool activities rendered by
 *   ToolActivityGroupRenderer (a card with a humanised tool label), never by
 *   the legacy per-event renderer:
 *   - duplicate tool_call events with the same tool_id yield ONE activity;
 *   - an orphaned tool_return (no matching call) still yields a card;
 *   - calls whose `source` points at an execute_python step nest under that
 *     step (the step header reports "N tool call(s)");
 *   - consecutive tool activities group into one "Used N tools" card, but a
 *     content event between them splits them into separate cards.
 * - All reasoning events collapse into one group; sequential same-type events
 *   (e.g. two statuses) render as one grouped call with all events.
 * - Groups are ordered by the timestamp of their first event; events without
 *   sequence numbers are ordered by timestamp.
 * - Fallbacks when the timeline is empty: convert message parts to events; or
 *   synthesize a single content event from the message text; otherwise render
 *   nothing (unless streaming, when the container + indicator still render).
 * - Rendering is silent on the console: the derivation above re-runs for every
 *   streamed token, so no path may log.
 */

import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { EventStream } from '@/components/chat/event-stream';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useMessageContent } from '@/lib/store/message/selectors';
import { RenderingProvider } from '@/components/rendering/rendering-context';
import {
  createContentEvent,
  createStatusEvent,
  createReasoningEvent,
  createErrorEvent,
  createDocumentEvent,
  createCitationEvent,
  createMetadataEvent,
  createToolCallEvent,
  createToolReturnEvent,
  createResponseStartEvent,
  createResponseEndEvent,
} from '@/__tests__/helpers/eventHelpers';
import type { StreamingEvent } from '@/lib/services/streaming-types';

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

// Partial-mock the selectors so individual tests can force fallback paths
// (e.g. message text present while the timeline/parts are empty).
jest.mock('@/lib/store/message/selectors', () => {
  const actual = jest.requireActual('@/lib/store/message/selectors');
  return {
    ...actual,
    useMessageContent: jest.fn(actual.useMessageContent),
  };
});

// The registry dispatches to per-type renderer components; stub it so tests
// observe WHICH events reach it, with what grouping, and content text.
jest.mock('@/lib/store/core-registry', () => ({
  ...jest.requireActual('@/lib/store/core-registry'),
  renderEvent: jest.fn((event: any, options: any = {}) => (
    <div
      data-testid={`rendered-event-${event.type}`}
      data-is-latest={options.isLatest ? 'true' : 'false'}
      data-grouped-count={
        options.isGrouped ? String(options.events?.length ?? 0) : undefined
      }
      className={options.className || ''}
    >
      {event.type === 'content' ? event.content : `Rendered ${event.type}`}
    </div>
  )),
}));

const messageId = 'resp-1';

function makeTimeline(events: StreamingEvent[]) {
  const eventsByType: Record<string, StreamingEvent[]> = {};
  const latestEventByType: Record<string, StreamingEvent> = {};
  events.forEach((e) => {
    (eventsByType[e.type] ??= []).push(e);
    latestEventByType[e.type] = e;
  });
  return { events, eventsByType, latestEventByType };
}

function mockStore(
  events: StreamingEvent[],
  message: any = { message_id: messageId, kind: 'response', parts: [] },
) {
  const state = {
    eventTimeline:
      events.length > 0 ? { [messageId]: makeTimeline(events) } : {},
    messages: { [messageId]: message },
  };
  (useMessageStore as unknown as jest.Mock).mockImplementation(
    (selector?: (s: any) => any) =>
      typeof selector === 'function' ? selector(state) : state,
  );
}

const iso = (sec: number) => new Date(2026, 6, 5, 12, 0, sec).toISOString();

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  jest.spyOn(console, 'log').mockImplementation(() => {});
});

afterEach(() => {
  (console.log as jest.Mock).mockRestore?.();
});

describe('EventStream default filtering', () => {
  it('hides lifecycle and metadata events by default but shows the rest', () => {
    mockStore([
      createResponseStartEvent('req', 'chat', 'chat', 'm', messageId, 1),
      createStatusEvent('loading', 'working', messageId, 2),
      createMetadataEvent({ k: 'v' }, messageId, 3),
      createResponseEndEvent('complete', {}, messageId, 4),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByTestId('rendered-event-status')).toBeInTheDocument();
    expect(screen.queryByTestId('rendered-event-metadata')).toBeNull();
    expect(screen.queryByTestId('rendered-event-response_start')).toBeNull();
    expect(screen.queryByTestId('rendered-event-response_end')).toBeNull();
  });

  it('renders status and error events with their dedicated styling wrappers', () => {
    mockStore([
      createStatusEvent('loading', 'working', messageId, 1),
      createErrorEvent('runtime_error', 'boom', undefined, messageId, 2),
    ]);
    render(<EventStream messageId={messageId} hide={[]} />);

    expect(screen.getByTestId('rendered-event-status').className).toContain(
      'status-event',
    );
    expect(screen.getByTestId('rendered-event-error').className).toContain(
      'error-event',
    );
  });
});

describe('EventStream rendering preferences', () => {
  it('excludes document and citation events when inline display is disabled', () => {
    localStorage.setItem(
      'rendering-preferences',
      JSON.stringify({ inlineDocuments: false, inlineCitations: false }),
    );
    mockStore([
      createContentEvent('hello', messageId, 1),
      createDocumentEvent('d1', 'Doc', 'https://x.test/a', 'pdf', messageId, 2),
      createCitationEvent('d1', 'cite', 'Doc', messageId, 3),
    ]);
    render(
      <RenderingProvider>
        <EventStream messageId={messageId} hide={[]} />
      </RenderingProvider>,
    );

    expect(screen.getByText('hello')).toBeInTheDocument();
    expect(screen.queryByTestId('rendered-event-document')).toBeNull();
    expect(screen.queryByTestId('rendered-event-citation')).toBeNull();
  });

  it('shows inline documents and citations when enabled', () => {
    localStorage.setItem(
      'rendering-preferences',
      JSON.stringify({ inlineDocuments: true, inlineCitations: true }),
    );
    mockStore([
      createDocumentEvent('d1', 'Doc', 'https://x.test/a', 'pdf', messageId, 1),
      createCitationEvent('d1', 'cite', 'Doc', messageId, 2),
    ]);
    render(
      <RenderingProvider>
        <EventStream messageId={messageId} hide={[]} />
      </RenderingProvider>,
    );

    expect(screen.getByTestId('rendered-event-document')).toBeInTheDocument();
    expect(screen.getByTestId('rendered-event-citation')).toBeInTheDocument();
  });

  it('shows per-event timestamps when showEventTimestamps is enabled', () => {
    localStorage.setItem(
      'rendering-preferences',
      JSON.stringify({ showEventTimestamps: true }),
    );
    const ts = iso(7);
    mockStore([
      createStatusEvent('loading', 'working', messageId, 1, { timestamp: ts }),
    ]);
    render(
      <RenderingProvider>
        <EventStream messageId={messageId} hide={[]} />
      </RenderingProvider>,
    );

    expect(
      screen.getByText(new Date(ts).toLocaleTimeString()),
    ).toBeInTheDocument();
  });

  it('clicking an event toggles its expansion state in the preferences provider', () => {
    jest.useFakeTimers();
    try {
      mockStore([createStatusEvent('loading', 'working', messageId, 5)]);
      render(
        <RenderingProvider>
          <EventStream messageId={messageId} hide={[]} />
        </RenderingProvider>,
      );

      fireEvent.click(screen.getByTestId('rendered-event-status'));
      // The provider persists preferences (debounced 500ms) to localStorage
      act(() => {
        jest.advanceTimersByTime(600);
      });
      const saved = JSON.parse(
        localStorage.getItem('rendering-preferences') || '{}',
      );
      const expandedKeys = Object.keys(saved.expandedEvents || {}).filter(
        (k) => saved.expandedEvents[k],
      );
      expect(expandedKeys).toEqual([`status-${messageId}-5`]);
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('EventStream content block merging', () => {
  it('merges consecutive content tokens into one block', () => {
    mockStore([
      createContentEvent('Hello ', messageId, 1),
      createContentEvent('world', messageId, 2),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('Hello world')).toBeInTheDocument();
    expect(screen.getAllByTestId('rendered-event-content')).toHaveLength(1);
  });

  it('does not split content across invisible events (reasoning)', () => {
    mockStore([
      createContentEvent('Alpha', messageId, 1),
      createReasoningEvent('thinking...', messageId, 2),
      createContentEvent('Beta', messageId, 3),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('AlphaBeta')).toBeInTheDocument();
  });

  it('splits content blocks around visible interruptions (tool activity)', () => {
    mockStore([
      createContentEvent('Before.', messageId, 1),
      createToolCallEvent('alpha_tool', 't1', {}, messageId, 2),
      createToolReturnEvent('alpha_tool', 't1', 'done', messageId, 3),
      createContentEvent('After.', messageId, 4),
    ]);
    render(<EventStream messageId={messageId} />);

    // Two separate content blocks, not one merged "Before.After."
    expect(screen.getByText('Before.')).toBeInTheDocument();
    expect(screen.getByText('After.')).toBeInTheDocument();
    expect(screen.queryByText('Before.After.')).toBeNull();
  });

  it('does not split content across a mid-text citation', () => {
    // A citation lands mid-sentence; splitting there breaks markdown
    // constructs (bold, fences, lists) that span the boundary.
    mockStore([
      createContentEvent('This is **bold', messageId, 1),
      createCitationEvent('d1', 'cite', 'Doc', messageId, 2),
      createContentEvent(' text** continued.', messageId, 3),
    ]);
    render(
      <RenderingProvider>
        <EventStream messageId={messageId} />
      </RenderingProvider>,
    );

    expect(
      screen.getByText('This is **bold text** continued.'),
    ).toBeInTheDocument();
    expect(screen.getAllByTestId('rendered-event-content')).toHaveLength(1);
  });

  it('does not split content across a mid-text document event', () => {
    mockStore([
      createContentEvent('See `code', messageId, 1),
      createDocumentEvent('d1', 'Doc', 'https://x.test/a', 'pdf', messageId, 2),
      createContentEvent(' span` here.', messageId, 3),
    ]);
    render(
      <RenderingProvider>
        <EventStream messageId={messageId} />
      </RenderingProvider>,
    );

    expect(screen.getByText('See `code span` here.')).toBeInTheDocument();
    expect(screen.getAllByTestId('rendered-event-content')).toHaveLength(1);
  });

  it('does not split content on unknown/future event types', () => {
    // The contract (ContentSegmentingEventType) is a closed allowlist:
    // anything not in it — including types added later — is ambient.
    const futureEvent = {
      type: 'telemetry_ping',
      response_id: messageId,
      sequence: 2,
      timestamp: iso(2),
    } as unknown as StreamingEvent;
    mockStore([
      createContentEvent('One half', messageId, 1),
      futureEvent,
      createContentEvent(' and the other.', messageId, 3),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('One half and the other.')).toBeInTheDocument();
  });
});

describe('EventStream tool activity pairing', () => {
  it('renders a paired tool_call/tool_return as a single activity card', () => {
    mockStore([
      createToolCallEvent('query_features', 't1', { q: 1 }, messageId, 1),
      createToolReturnEvent('query_features', 't1', 'ok', messageId, 2),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('QueryFeatures')).toBeInTheDocument();
    // The legacy per-event renderer must not receive tool events
    expect(screen.queryByTestId('rendered-event-tool_call')).toBeNull();
    expect(screen.queryByTestId('rendered-event-tool_return')).toBeNull();
  });

  it('deduplicates repeated tool_call events with the same tool_id', () => {
    mockStore([
      createToolCallEvent('query_features', 't1', {}, messageId, 1),
      createToolCallEvent('query_features', 't1', { full: true }, messageId, 2),
      createToolReturnEvent('query_features', 't1', 'ok', messageId, 3),
    ]);
    render(<EventStream messageId={messageId} />);

    // One activity, not a "Used 2 tools" group
    expect(screen.getByText('QueryFeatures')).toBeInTheDocument();
    expect(screen.queryByText(/Used \d+ tools/)).toBeNull();
  });

  it('renders an orphaned tool_return (call never arrived) as an activity card', () => {
    mockStore([
      createToolReturnEvent('fetch_data', 't-orphan', 'partial', messageId, 4),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('FetchData')).toBeInTheDocument();
    expect(screen.queryByTestId('rendered-event-tool_return')).toBeNull();
  });

  it('nests child calls (explicit source lineage) under their execute_python step', () => {
    mockStore([
      createToolCallEvent(
        'execute_python',
        'step-1',
        { description: 'Search the catalog', code: 'x = 1' },
        messageId,
        1,
      ),
      createToolCallEvent('search_catalog', 'cedar-1', {}, messageId, 2, {
        source: 'step-1',
      } as any),
      createToolReturnEvent('search_catalog', 'cedar-1', 'found', messageId, 3, {
        source: 'step-1',
      } as any),
      createToolReturnEvent('execute_python', 'step-1', 'done', messageId, 4),
    ]);
    render(<EventStream messageId={messageId} />);

    // Step card labeled by its description, reporting the nested call count
    expect(screen.getByText('Search the catalog')).toBeInTheDocument();
    expect(screen.getByText(/1 tool call/)).toBeInTheDocument();
    // Child is not a sibling top-level card
    expect(screen.queryByText(/Used \d+ tools/)).toBeNull();
  });

  it('nests an orphaned return with a source under its parent step', () => {
    mockStore([
      createToolCallEvent(
        'execute_python',
        'step-1',
        { description: 'Run analysis', code: 'y = 2' },
        messageId,
        1,
      ),
      // Return whose call event was dropped, but lineage says it belongs to step-1
      createToolReturnEvent('spatial_join', 'cedar-9', 'joined', messageId, 2, {
        source: 'step-1',
      } as any),
      createToolReturnEvent('execute_python', 'step-1', 'done', messageId, 3),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('Run analysis')).toBeInTheDocument();
    expect(screen.getByText(/1 tool call/)).toBeInTheDocument();
    // Not surfaced as its own top-level card
    expect(screen.queryByText('SpatialJoin')).toBeNull();
  });

  it('groups consecutive tool activities into a single "Used N tools" card', () => {
    mockStore([
      createToolCallEvent('alpha_tool', 'a1', {}, messageId, 1),
      createToolReturnEvent('alpha_tool', 'a1', 'ok', messageId, 2),
      createToolCallEvent('beta_tool', 'b1', {}, messageId, 3),
      createToolReturnEvent('beta_tool', 'b1', 'ok', messageId, 4),
    ]);
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('Used 2 tools')).toBeInTheDocument();
  });

  it('splits tool activity groups when content appears between calls', () => {
    mockStore([
      createToolCallEvent('alpha_tool', 'a1', {}, messageId, 1),
      createToolReturnEvent('alpha_tool', 'a1', 'ok', messageId, 2),
      createContentEvent('Between text', messageId, 3),
      createToolCallEvent('beta_tool', 'b1', {}, messageId, 4),
      createToolReturnEvent('beta_tool', 'b1', 'ok', messageId, 5),
    ]);
    render(<EventStream messageId={messageId} />);

    // Two separate single-tool cards, no combined group
    expect(screen.getByText('AlphaTool')).toBeInTheDocument();
    expect(screen.getByText('BetaTool')).toBeInTheDocument();
    expect(screen.getByText('Between text')).toBeInTheDocument();
    expect(screen.queryByText(/Used \d+ tools/)).toBeNull();
  });

  it('orders sequence-less tool activities by timestamp', () => {
    mockStore([
      createToolCallEvent('late_tool', 'l1', {}, messageId, 1, {
        sequence: undefined,
        timestamp: iso(30),
      } as any),
      createToolReturnEvent('late_tool', 'l1', 'ok', messageId, 1, {
        sequence: undefined,
        timestamp: iso(31),
      } as any),
      createToolCallEvent('early_tool', 'e1', {}, messageId, 1, {
        sequence: undefined,
        timestamp: iso(10),
      } as any),
      createToolReturnEvent('early_tool', 'e1', 'ok', messageId, 1, {
        sequence: undefined,
        timestamp: iso(11),
      } as any),
    ]);
    const { container } = render(<EventStream messageId={messageId} />);

    // Both landed in one collapsed "Used 2 tools" card; expand it to see order
    fireEvent.click(screen.getByText('Used 2 tools'));

    const text = container.textContent || '';
    expect(text.indexOf('EarlyTool')).toBeGreaterThanOrEqual(0);
    expect(text.indexOf('EarlyTool')).toBeLessThan(text.indexOf('LateTool'));
  });
});

describe('EventStream grouping and ordering', () => {
  it('renders consecutive same-type events as one grouped render call', () => {
    mockStore([
      createStatusEvent('loading', 'step one', messageId, 1),
      createStatusEvent('loading', 'step two', messageId, 2),
    ]);
    render(<EventStream messageId={messageId} hide={[]} />);

    const grouped = screen.getByTestId('rendered-event-status');
    expect(grouped).toHaveAttribute('data-grouped-count', '2');
  });

  it('collapses scattered reasoning events into a single group', () => {
    mockStore([
      createReasoningEvent('think 1', messageId, 1),
      createStatusEvent('loading', 'working', messageId, 2),
      createReasoningEvent('think 2', messageId, 3),
    ]);
    render(<EventStream messageId={messageId} hide={[]} />);

    const reasoning = screen.getByTestId('rendered-event-reasoning');
    expect(reasoning).toHaveAttribute('data-grouped-count', '2');
  });

  it('orders groups by the timestamp of their first event', () => {
    mockStore([
      // Content arrives later in time despite appearing first in the array
      createContentEvent('Later content', messageId, 1, {
        sequence: undefined,
        timestamp: iso(50),
      } as any),
      createStatusEvent('loading', 'first', messageId, 1, {
        sequence: undefined,
        timestamp: iso(5),
      } as any),
    ]);
    const { container } = render(
      <EventStream messageId={messageId} hide={[]} />,
    );

    const text = container.textContent || '';
    expect(text.indexOf('Rendered status')).toBeGreaterThanOrEqual(0);
    expect(text.indexOf('Rendered status')).toBeLessThan(
      text.indexOf('Later content'),
    );
  });

  it('still renders events that have no timestamp at all', () => {
    mockStore([
      createErrorEvent('runtime_error', 'oops', undefined, messageId, 1, {
        timestamp: undefined,
      } as any),
    ]);
    render(<EventStream messageId={messageId} hide={[]} />);

    expect(screen.getByTestId('rendered-event-error')).toBeInTheDocument();
  });
});

describe('EventStream streaming updates', () => {
  it('re-renders merged content when tokens accumulate in the store', () => {
    mockStore([createContentEvent('Hello', messageId, 1)]);
    const { rerender } = render(
      <EventStream messageId={messageId} isStreaming={true} />,
    );
    expect(screen.getByText('Hello')).toBeInTheDocument();

    mockStore([
      createContentEvent('Hello', messageId, 1),
      createContentEvent(' world', messageId, 2),
    ]);
    rerender(<EventStream messageId={messageId} isStreaming={true} />);

    expect(screen.getByText('Hello world')).toBeInTheDocument();
    expect(screen.queryByText(/^Hello$/)).toBeNull();
  });

  it('shows the container (streaming indicator) while streaming with no events yet', () => {
    mockStore([]);
    const { container } = render(
      <EventStream messageId={messageId} isStreaming={true} />,
    );
    expect(container.firstChild).not.toBeNull();
  });

  it('renders nothing when idle with no events and no message text', () => {
    mockStore([]);
    const { container } = render(<EventStream messageId={messageId} />);
    expect(container.firstChild).toBeNull();
  });
});

describe('EventStream fallbacks without a timeline', () => {
  it('converts message parts to events when the timeline is empty', () => {
    mockStore([], {
      message_id: messageId,
      kind: 'response',
      parts: [{ part_kind: 'text', content: 'From parts' }],
    });
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('From parts')).toBeInTheDocument();
  });

  it('synthesizes a content event from message text when there are no parts', () => {
    mockStore([], { message_id: messageId, kind: 'response', parts: [] });
    (useMessageContent as unknown as jest.Mock).mockReturnValue(
      'Synthesized text',
    );
    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('Synthesized text')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Console silence — the event derivation runs once per streamed token, so a
// log line there costs a full timeline serialization per token.
// ---------------------------------------------------------------------------

describe('EventStream console silence', () => {
  const logSpy = () => console.log as unknown as jest.Mock;

  it('logs nothing while deriving, filtering and streaming a timeline', () => {
    localStorage.setItem(
      'rendering-preferences',
      JSON.stringify({ inlineDocuments: false, inlineCitations: false }),
    );
    // Hidden lifecycle events plus preference-excluded ones: every filter
    // branch is exercised.
    const events = [
      createResponseStartEvent('req', 'chat', 'chat', 'm', messageId, 1),
      createContentEvent('Hello', messageId, 2),
      createDocumentEvent('d1', 'Doc', 'https://x.test/a', 'pdf', messageId, 3),
      createCitationEvent('d1', 'cite', 'Doc', messageId, 4),
    ];
    mockStore(events);
    const { rerender } = render(
      <RenderingProvider>
        <EventStream messageId={messageId} isStreaming={true} />
      </RenderingProvider>,
    );

    mockStore([...events, createContentEvent(' world', messageId, 5)]);
    rerender(
      <RenderingProvider>
        <EventStream messageId={messageId} isStreaming={true} />
      </RenderingProvider>,
    );

    expect(screen.getByText('Hello world')).toBeInTheDocument();
    expect(logSpy()).not.toHaveBeenCalled();
  });

  it('logs nothing on the empty-timeline fallback paths', () => {
    mockStore([], {
      message_id: messageId,
      kind: 'response',
      parts: [{ part_kind: 'text', content: 'From parts' }],
    });
    const { unmount } = render(<EventStream messageId={messageId} />);
    unmount();

    mockStore([], { message_id: messageId, kind: 'response', parts: [] });
    (useMessageContent as unknown as jest.Mock).mockReturnValue('Text only');
    render(<EventStream messageId={messageId} />).unmount();

    (useMessageContent as unknown as jest.Mock).mockReturnValue('');
    render(<EventStream messageId={messageId} />);

    expect(logSpy()).not.toHaveBeenCalled();
  });
});
