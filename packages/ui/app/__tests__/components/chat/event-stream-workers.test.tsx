/**
 * #609 — EventStream must partition the timeline by source_id BEFORE content
 * merging / tool-call pairing:
 * - interleaved workers render as separate labelled sections;
 * - lead output contains no worker content;
 * - same-role workers stay distinct across spawn rounds;
 * - worker content never merges into the lead's content blocks.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { EventStream } from '@/components/chat/event-stream';
import { useMessageStore } from '@/lib/store/message/message-slice';
import type { StreamingEvent } from '@/lib/services/streaming-types';

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

jest.mock('@/lib/store/core-registry', () => {
  const originalModule = jest.requireActual('@/lib/store/core-registry');
  return {
    ...originalModule,
    renderEvent: jest.fn().mockImplementation((event) => (
      <div data-testid={`rendered-event-${event.type}`}>
        {event.type === 'content' ? event.content : `Rendered ${event.type}`}
      </div>
    )),
  };
});

const messageId = 'msg-609';

function ev(overrides: Record<string, unknown>): StreamingEvent {
  return {
    response_id: messageId,
    timestamp: `2026-07-14T00:00:${String(
      (overrides.sequence as number) ?? 0,
    ).padStart(2, '0')}Z`,
    ...overrides,
  } as unknown as StreamingEvent;
}

function mockTimeline(events: StreamingEvent[]) {
  const eventsByType: Record<string, StreamingEvent[]> = {};
  const latestEventByType: Record<string, StreamingEvent> = {};
  events.forEach((event) => {
    (eventsByType[event.type] ??= []).push(event);
    latestEventByType[event.type] = event;
  });
  const timeline = { events, eventsByType, latestEventByType };

  (useMessageStore as unknown as jest.Mock).mockImplementation((selector) => {
    const mockState = {
      eventTimeline: { [messageId]: timeline },
      messages: {
        [messageId]: {
          message_id: messageId,
          kind: 'response',
          parts: [{ part_kind: 'text', content: 'irrelevant' }],
        },
      },
    };
    return typeof selector === 'function' ? selector(mockState) : mockState;
  });
}

afterEach(() => {
  jest.clearAllMocks();
});

describe('EventStream worker partitioning (#609)', () => {
  it('renders interleaved same-role workers as distinct labelled sections', () => {
    mockTimeline([
      ev({ type: 'content', sequence: 1, content: 'LEAD-BEFORE ' }),
      ev({ type: 'worker_start', sequence: 2, source: 'analyst', source_id: 'analyst#1', role: 'analyst', goal: 'A' }),
      ev({ type: 'worker_start', sequence: 3, source: 'analyst', source_id: 'analyst#2', role: 'analyst', goal: 'B' }),
      ev({ type: 'content', sequence: 4, source: 'analyst', source_id: 'analyst#1', content: 'WORKER-ONE' }),
      ev({ type: 'content', sequence: 5, source: 'analyst', source_id: 'analyst#2', content: 'WORKER-TWO' }),
      ev({ type: 'worker_end', sequence: 6, source: 'analyst', source_id: 'analyst#1', role: 'analyst', status: 'completed' }),
      ev({ type: 'worker_end', sequence: 7, source: 'analyst', source_id: 'analyst#2', role: 'analyst', status: 'completed' }),
      ev({ type: 'content', sequence: 8, content: 'LEAD-AFTER' }),
    ]);

    const { container } = render(
      <EventStream messageId={messageId} hide={[]} />,
    );

    // Two distinct worker sections, keyed by source_id.
    expect(screen.getByText('analyst#1')).toBeInTheDocument();
    expect(screen.getByText('analyst#2')).toBeInTheDocument();
    expect(
      container.querySelectorAll('[data-worker-source-id]'),
    ).toHaveLength(2);

    // Lead output contains no worker content: worker sections are collapsed
    // by default, and the lead's merged content excludes worker deltas.
    const contentBlocks = screen.getAllByTestId('rendered-event-content');
    const leadText = contentBlocks.map((el) => el.textContent).join('|');
    expect(leadText).toContain('LEAD-BEFORE');
    expect(leadText).toContain('LEAD-AFTER');
    expect(leadText).not.toContain('WORKER-ONE');
    expect(leadText).not.toContain('WORKER-TWO');
  });

  it('shows a worker sub-stream inside its own section when expanded', () => {
    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'geo', source_id: 'geo#1', role: 'geo', goal: 'map it' }),
      ev({ type: 'content', sequence: 2, source: 'geo', source_id: 'geo#1', content: 'WORKER-BODY' }),
      ev({ type: 'worker_end', sequence: 3, source: 'geo', source_id: 'geo#1', role: 'geo', status: 'completed' }),
    ]);

    render(<EventStream messageId={messageId} hide={[]} />);

    // Collapsed by default — expand.
    expect(screen.queryByText('WORKER-BODY')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('geo#1'));
    expect(screen.getByText('WORKER-BODY')).toBeInTheDocument();
  });

  it('does not merge or pair tool calls across workers', () => {
    // Same tool name, interleaved between workers. If pairing ran before
    // partitioning, w2's return could pair against w1's call.
    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'w', source_id: 'w#1', role: 'w' }),
      ev({ type: 'worker_start', sequence: 2, source: 'w', source_id: 'w#2', role: 'w' }),
      ev({ type: 'tool_call', sequence: 3, source: 'w', source_id: 'w#1', tool_id: 'call-1', tool_name: 'query', tool_args: {} }),
      ev({ type: 'tool_call', sequence: 4, source: 'w', source_id: 'w#2', tool_id: 'call-2', tool_name: 'query', tool_args: {} }),
      ev({ type: 'tool_return', sequence: 5, source: 'w', source_id: 'w#2', tool_id: 'call-2', tool_name: 'query', result: 'r2' }),
      ev({ type: 'tool_return', sequence: 6, source: 'w', source_id: 'w#1', tool_id: 'call-1', tool_name: 'query', result: 'r1' }),
      ev({ type: 'worker_end', sequence: 7, source: 'w', source_id: 'w#1', role: 'w', status: 'completed' }),
      ev({ type: 'worker_end', sequence: 8, source: 'w', source_id: 'w#2', role: 'w', status: 'completed' }),
    ]);

    const { container } = render(
      <EventStream messageId={messageId} hide={[]} />,
    );

    const sections = container.querySelectorAll('[data-worker-source-id]');
    expect(sections).toHaveLength(2);
    // Each header counts exactly its OWN one tool call. If pairing had run
    // before partitioning — or a sibling's call leaked into this group — the
    // count would read "2 tools".
    sections.forEach((section) => {
      expect(section.textContent).toContain('1 tool');
      expect(section.textContent).not.toContain('2 tools');
    });
  });

  it('reloaded history (no brackets) still renders worker sections', () => {
    // Reload path: identity restored from part metadata, no lifecycle events.
    mockTimeline([
      ev({ type: 'content', sequence: 1, content: 'LEAD' }),
      ev({ type: 'content', sequence: 2, source: 'researcher', source_id: 'researcher#1', content: 'WORKER' }),
    ]);

    const { container } = render(
      <EventStream messageId={messageId} hide={[]} />,
    );

    expect(screen.getByText('researcher#1')).toBeInTheDocument();
    expect(
      container.querySelectorAll('[data-worker-source-id]'),
    ).toHaveLength(1);
    const leadText = screen
      .getAllByTestId('rendered-event-content')
      .map((el) => el.textContent)
      .join('|');
    expect(leadText).toContain('LEAD');
    expect(leadText).not.toContain('WORKER');
  });
});

/**
 * #566 — a subagent's tools and skill loads must present exactly as the lead's.
 *
 * The lead timeline and each worker sub-stream are processed by the same
 * `buildProcessedGroups` and rendered by the same `ToolActivityGroupRenderer`,
 * so this pins the property that matters: identical event shapes produce
 * identical presentation whichever stream they arrived on.
 */
describe('subagent tool and skill presentation matches the lead (#566)', () => {
  const PLAYBOOK = '# Spatial analytics\n\nUse segment_tracks first.';

  /** A paired skills activation, optionally tagged onto a worker sub-stream. */
  const skillPair = (startSeq: number, worker?: string) => {
    const tag = worker ? { source: 'scout', source_id: worker } : {};
    return [
      ev({
        type: 'tool_call',
        sequence: startSeq,
        tool_id: `skills-${startSeq}`,
        tool_name: 'skills',
        tool_args: { skill_name: 'spatial-analytics' },
        ...tag,
      }),
      ev({
        type: 'tool_return',
        sequence: startSeq + 1,
        tool_id: `skills-${startSeq}`,
        tool_name: 'skills',
        result: PLAYBOOK,
        ...tag,
      }),
    ];
  };

  it('renders a worker skill load as the same one-line statement as the lead', () => {
    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'scout', source_id: 'scout#1', role: 'scout', goal: 'survey' }),
      ...skillPair(2, 'scout#1'),
      ev({ type: 'worker_end', sequence: 4, source: 'scout', source_id: 'scout#1', role: 'scout', status: 'completed' }),
      ...skillPair(5),
    ]);

    const { container } = render(<EventStream messageId={messageId} hide={[]} />);

    // The lead's activation is on screen; the worker's is inside its section.
    const section = container.querySelector('[data-worker-source-id="scout#1"]')!;
    expect(screen.getByText('Loaded spatial-analytics skill')).toBeInTheDocument();

    fireEvent.click(screen.getByText('scout#1'));
    const statements = screen.getAllByText('Loaded spatial-analytics skill');
    expect(statements).toHaveLength(2);
    // One of them lives in the worker's own section, one does not.
    expect(statements.filter((el) => section.contains(el))).toHaveLength(1);

    // Neither dumps the playbook until asked — in either stream.
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();
  });

  it('renders a persisted worker skill activation after a reload', () => {
    // Reload is a distinct path: no timeline, so EventStream converts persisted
    // parts via convertPartsToEvents. The statement's NAME comes from the
    // tool-call part's tool_args and its PLACEMENT from {source, source_id}
    // metadata, so this pins that both survive storage.
    (useMessageStore as unknown as jest.Mock).mockImplementation((selector) => {
      const meta = { source: 'scout', source_id: 'scout#1' };
      const mockState = {
        eventTimeline: {},
        messages: {
          [messageId]: {
            message_id: messageId,
            kind: 'response',
            parts: [
              { part_kind: 'text', content: 'LEAD' },
              {
                part_kind: 'tool-call',
                tool_name: 'skills',
                tool_id: 'w-skill',
                tool_args: { skill_name: 'spatial-analytics' },
                metadata: meta,
              },
              {
                part_kind: 'tool-return',
                tool_name: 'skills',
                tool_id: 'w-skill',
                result: PLAYBOOK,
                metadata: meta,
              },
            ],
          },
        },
      };
      return typeof selector === 'function' ? selector(mockState) : mockState;
    });

    const { container } = render(<EventStream messageId={messageId} hide={[]} />);

    const section = container.querySelector('[data-worker-source-id="scout#1"]');
    expect(section).not.toBeNull();
    // Collapsed, so nothing of the activation shows until opened.
    expect(screen.queryByText(/Loaded/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('scout#1'));
    // Named from the persisted args, inside the worker's own section.
    const statement = screen.getByText('Loaded spatial-analytics skill');
    expect(section!.contains(statement)).toBe(true);
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();
  });

  describe('goal recovery on reload', () => {
    /** A persisted spawn call with the given task list. */
    const spawnCall = (
      seq: number,
      toolId: string,
      tasks: Array<{ role: string; goal: string }>,
    ) =>
      ev({
        type: 'tool_call',
        sequence: seq,
        tool_id: toolId,
        tool_name: 'spawn',
        tool_args: { tasks },
      });

    it('recovers each worker goal from the spawn call that created it', () => {
      // A reloaded transcript has no worker_start bracket, so without this the
      // sections read as a bare "alpha#1" / "beta#2" with no hint of purpose.
      mockTimeline([
        spawnCall(1, 'spawn-1', [
          { role: 'alpha', goal: 'GOAL-ALPHA' },
          { role: 'beta', goal: 'GOAL-BETA' },
        ]),
        ev({ type: 'content', sequence: 2, source: 'alpha', source_id: 'alpha#1', content: 'a' }),
        ev({ type: 'content', sequence: 3, source: 'beta', source_id: 'beta#2', content: 'b' }),
      ]);

      render(<EventStream messageId={messageId} hide={[]} />);

      expect(screen.getByText('GOAL-ALPHA')).toBeInTheDocument();
      expect(screen.getByText('GOAL-BETA')).toBeInTheDocument();
    });

    it('keeps ordinals aligned across two spawn rounds', () => {
      // Ordinals continue across rounds, so round 2's first worker is #2 — the
      // flattened task list has to line up with that, not restart per call.
      mockTimeline([
        spawnCall(1, 'spawn-1', [{ role: 'alpha', goal: 'ROUND-ONE' }]),
        ev({ type: 'content', sequence: 2, source: 'alpha', source_id: 'alpha#1', content: 'a' }),
        spawnCall(3, 'spawn-2', [{ role: 'beta', goal: 'ROUND-TWO' }]),
        ev({ type: 'content', sequence: 4, source: 'beta', source_id: 'beta#2', content: 'b' }),
      ]);

      render(<EventStream messageId={messageId} hide={[]} />);

      expect(screen.getByText('ROUND-ONE')).toBeInTheDocument();
      expect(screen.getByText('ROUND-TWO')).toBeInTheDocument();
    });

    it('shows no goal rather than a wrong one when the roles disagree', () => {
      // Misalignment (a dropped spawn call, a hand-built transcript) must not
      // caption a worker with another worker's goal.
      mockTimeline([
        spawnCall(1, 'spawn-1', [{ role: 'gamma', goal: 'GOAL-GAMMA' }]),
        ev({ type: 'content', sequence: 2, source: 'alpha', source_id: 'alpha#1', content: 'a' }),
      ]);

      render(<EventStream messageId={messageId} hide={[]} />);

      expect(screen.getByText('alpha#1')).toBeInTheDocument();
      expect(screen.queryByText('GOAL-GAMMA')).not.toBeInTheDocument();
    });

    it('prefers the live goal over the recovered one', () => {
      mockTimeline([
        spawnCall(1, 'spawn-1', [{ role: 'alpha', goal: 'FROM-SPAWN-ARGS' }]),
        ev({ type: 'worker_start', sequence: 2, source: 'alpha', source_id: 'alpha#1', role: 'alpha', goal: 'FROM-BRACKET' }),
        ev({ type: 'content', sequence: 3, source: 'alpha', source_id: 'alpha#1', content: 'a' }),
      ]);

      render(<EventStream messageId={messageId} hide={[]} />);

      expect(screen.getByText('FROM-BRACKET')).toBeInTheDocument();
      expect(screen.queryByText('FROM-SPAWN-ARGS')).not.toBeInTheDocument();
    });

    it('does not let a replayed spawn call shift the ordinals', () => {
      // A resumed stream can deliver the same call twice; counting it would put
      // every later worker on the wrong goal.
      mockTimeline([
        spawnCall(1, 'spawn-1', [
          { role: 'alpha', goal: 'GOAL-ALPHA' },
          { role: 'beta', goal: 'GOAL-BETA' },
        ]),
        spawnCall(2, 'spawn-1', [
          { role: 'alpha', goal: 'GOAL-ALPHA' },
          { role: 'beta', goal: 'GOAL-BETA' },
        ]),
        ev({ type: 'content', sequence: 3, source: 'beta', source_id: 'beta#2', content: 'b' }),
      ]);

      render(<EventStream messageId={messageId} hide={[]} />);

      expect(screen.getByText('GOAL-BETA')).toBeInTheDocument();
    });
  });

  it('does not inflate the header count with nested SDK calls', () => {
    // The code-native agent's real MCP calls happen INSIDE execute_python and
    // are published as tool_call events carrying the worker's source_id, with
    // `source` set to the enclosing step's tool id. Counting raw events would
    // advertise "4 tools" over a body that renders a single step card.
    const step = 'step-1';
    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'w', source_id: 'w#1', role: 'w' }),
      ev({ type: 'tool_call', sequence: 2, source: 'w', source_id: 'w#1', tool_id: step, tool_name: 'execute_python', tool_args: { code: 'x=1', description: 'Do work' } }),
      ev({ type: 'tool_call', sequence: 3, source: step, source_id: 'w#1', tool_id: 'cedar-1', tool_name: 'query', tool_args: {} }),
      ev({ type: 'tool_return', sequence: 4, source: step, source_id: 'w#1', tool_id: 'cedar-1', tool_name: 'query', result: 'r1' }),
      ev({ type: 'tool_call', sequence: 5, source: step, source_id: 'w#1', tool_id: 'cedar-2', tool_name: 'query', tool_args: {} }),
      ev({ type: 'tool_return', sequence: 6, source: step, source_id: 'w#1', tool_id: 'cedar-2', tool_name: 'query', result: 'r2' }),
      ev({ type: 'tool_return', sequence: 7, source: 'w', source_id: 'w#1', tool_id: step, tool_name: 'execute_python', result: 'done' }),
      ev({ type: 'worker_end', sequence: 8, source: 'w', source_id: 'w#1', role: 'w', status: 'completed' }),
    ]);

    render(<EventStream messageId={messageId} hide={[]} />);

    // One top-level step, so one tool — matching the single card the body shows.
    expect(screen.getByText('1 tool')).toBeInTheDocument();
    expect(screen.queryByText('3 tools')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('w#1'));
    // The nested calls are still there, reported by the step itself.
    expect(screen.getByText(/2 tool calls/)).toBeInTheDocument();
  });

  it('counts every top-level call when consecutive ones merge into one group', () => {
    // buildProcessedGroups merges CONSECUTIVE top-level activities into a single
    // tool_activity group (only intervening content splits them), so counting
    // groups instead of the activities within them would report "1 tool" over a
    // body card reading "Used 3 tools".
    const call = (seq: number, id: string) =>
      ev({ type: 'tool_call', sequence: seq, source: 'w', source_id: 'w#1', tool_id: id, tool_name: 'query', tool_args: {} });
    const ret = (seq: number, id: string) =>
      ev({ type: 'tool_return', sequence: seq, source: 'w', source_id: 'w#1', tool_id: id, tool_name: 'query', result: 'ok' });

    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'w', source_id: 'w#1', role: 'w' }),
      call(2, 'a'), ret(3, 'a'),
      call(4, 'b'), ret(5, 'b'),
      call(6, 'c'), ret(7, 'c'),
      ev({ type: 'worker_end', sequence: 8, source: 'w', source_id: 'w#1', role: 'w', status: 'completed' }),
    ]);

    render(<EventStream messageId={messageId} hide={[]} />);

    expect(screen.getByText('3 tools')).toBeInTheDocument();
    expect(screen.queryByText('1 tool')).not.toBeInTheDocument();

    // And the body agrees with the header.
    fireEvent.click(screen.getByText('w#1'));
    expect(screen.getByText('Used 3 tools')).toBeInTheDocument();
  });

  it('counts a worker tool call in the collapsed header so progress shows', () => {
    mockTimeline([
      ev({ type: 'worker_start', sequence: 1, source: 'scout', source_id: 'scout#1', role: 'scout' }),
      ...skillPair(2, 'scout#1'),
    ]);

    render(<EventStream messageId={messageId} hide={[]} isStreaming />);

    // Collapsed: the playbook is not on screen, but the header reports work.
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();
    expect(screen.getByText('1 tool')).toBeInTheDocument();
  });
});
