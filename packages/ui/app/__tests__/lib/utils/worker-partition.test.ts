/**
 * Contract under test (lib/utils/worker-partition.ts) — #609:
 *
 * partitionEventsBySource(events) -> { lead, workers }
 * - Events without source_id go to `lead`, in stream order.
 * - Events sharing a source_id form one WorkerEventGroup even when
 *   interleaved with the lead or other workers. Duplicate roles stay
 *   distinct because source_id carries an execution-unique ordinal.
 * - worker_start labels the group (role/goal) and worker_end sets terminal
 *   status; neither appears in the group's renderable events.
 * - Groups order by first sequence. Nested SDK `source` is untouched.
 * - A reload (no brackets, identity from part metadata) produces the same
 *   grouping as the live stream.
 */

import { partitionEventsBySource } from '@/lib/utils/worker-partition';
import type { StreamingEvent } from '@/lib/services/streaming-types';

function ev(overrides: Record<string, unknown>): StreamingEvent {
  return {
    response_id: 'resp-1',
    timestamp: '2026-07-14T00:00:00Z',
    ...overrides,
  } as unknown as StreamingEvent;
}

describe('partitionEventsBySource', () => {
  it('routes source_id-less events to the lead in order', () => {
    const events = [
      ev({ type: 'content', sequence: 1, content: 'a' }),
      ev({ type: 'tool_call', sequence: 2, tool_id: 't1', tool_name: 'spawn', tool_args: {} }),
      ev({ type: 'content', sequence: 3, content: 'b' }),
    ];
    const { lead, workers } = partitionEventsBySource(events);
    expect(lead.map((e) => e.sequence)).toEqual([1, 2, 3]);
    expect(workers).toEqual([]);
  });

  it('keeps deliberately interleaved workers in distinct groups', () => {
    const events = [
      ev({ type: 'content', sequence: 1, content: 'lead' }),
      ev({ type: 'worker_start', sequence: 2, source: 'analyst', source_id: 'analyst#1', role: 'analyst', goal: 'path A' }),
      ev({ type: 'worker_start', sequence: 3, source: 'analyst', source_id: 'analyst#2', role: 'analyst', goal: 'path B' }),
      ev({ type: 'content', sequence: 4, source: 'analyst', source_id: 'analyst#2', content: 'B1' }),
      ev({ type: 'content', sequence: 5, source: 'analyst', source_id: 'analyst#1', content: 'A1' }),
      ev({ type: 'content', sequence: 6, source: 'analyst', source_id: 'analyst#2', content: 'B2' }),
      ev({ type: 'worker_end', sequence: 7, source: 'analyst', source_id: 'analyst#1', role: 'analyst', status: 'completed' }),
      ev({ type: 'worker_end', sequence: 8, source: 'analyst', source_id: 'analyst#2', role: 'analyst', status: 'failed' }),
      ev({ type: 'content', sequence: 9, content: 'lead end' }),
    ];
    const { lead, workers } = partitionEventsBySource(events);

    expect(lead.map((e) => e.sequence)).toEqual([1, 9]);
    expect(workers.map((w) => w.sourceId)).toEqual(['analyst#1', 'analyst#2']);

    const [a1, a2] = workers;
    expect(a1.role).toBe('analyst');
    expect(a1.goal).toBe('path A');
    expect(a1.status).toBe('completed');
    expect(a1.events.map((e) => (e as { content?: string }).content)).toEqual(['A1']);

    expect(a2.goal).toBe('path B');
    expect(a2.status).toBe('failed');
    expect(a2.events.map((e) => (e as { content?: string }).content)).toEqual(['B1', 'B2']);
  });

  it('excludes lifecycle brackets from renderable events', () => {
    const events = [
      ev({ type: 'worker_start', sequence: 1, source_id: 'geo#1', role: 'geo' }),
      ev({ type: 'content', sequence: 2, source_id: 'geo#1', content: 'x' }),
      ev({ type: 'worker_end', sequence: 3, source_id: 'geo#1', role: 'geo', status: 'completed' }),
    ];
    const { workers } = partitionEventsBySource(events);
    expect(workers[0].events.map((e) => e.type)).toEqual(['content']);
  });

  it('orders groups by first sequence, not source_id', () => {
    const events = [
      ev({ type: 'content', sequence: 5, source_id: 'zeta#2', source: 'zeta' }),
      ev({ type: 'content', sequence: 9, source_id: 'alpha#1', source: 'alpha' }),
    ];
    const { workers } = partitionEventsBySource(events);
    expect(workers.map((w) => w.sourceId)).toEqual(['zeta#2', 'alpha#1']);
  });

  it('preserves nested SDK lineage (tool-id source) inside a worker group', () => {
    const events = [
      ev({
        type: 'tool_call',
        sequence: 1,
        source: 'geo',
        source_id: 'geo#1',
        tool_id: 'tooluse_STEP',
        tool_name: 'execute_python',
        tool_args: {},
      }),
      ev({
        type: 'tool_call',
        sequence: 2,
        source: 'tooluse_STEP', // nested SDK call — NOT the role
        source_id: 'geo#1',
        tool_id: 'cedar-1',
        tool_name: 'xylem_Query',
        tool_args: {},
      }),
    ];
    const { workers } = partitionEventsBySource(events);
    expect(workers).toHaveLength(1);
    const [group] = workers;
    // Both events stay in the same worker group ...
    expect(group.events).toHaveLength(2);
    // ... and the nested call still carries its parent tool id as source.
    expect((group.events[1] as { source?: string }).source).toBe('tooluse_STEP');
    // The group role came from the role-like source, not the tool id.
    expect(group.role).toBe('geo');
  });

  it('produces the same grouping on reload (no brackets, metadata identity)', () => {
    // Live: brackets + stamped events.
    const live = [
      ev({ type: 'worker_start', sequence: 1, source: 'researcher', source_id: 'researcher#1', role: 'researcher', goal: 'g' }),
      ev({ type: 'content', sequence: 2, source: 'researcher', source_id: 'researcher#1', content: 'findings' }),
      ev({ type: 'worker_end', sequence: 3, source: 'researcher', source_id: 'researcher#1', role: 'researcher', status: 'completed' }),
      ev({ type: 'content', sequence: 4, content: 'lead summary' }),
    ];
    // Reload: parts restored via part-to-event — no lifecycle brackets.
    const reloaded = [
      ev({ type: 'content', sequence: 1, source: 'researcher', source_id: 'researcher#1', content: 'findings' }),
      ev({ type: 'content', sequence: 2, source: null, source_id: null, content: 'lead summary' }),
    ];

    const liveResult = partitionEventsBySource(live);
    const reloadResult = partitionEventsBySource(reloaded);

    const project = (r: ReturnType<typeof partitionEventsBySource>) => ({
      lead: r.lead.map((e) => (e as { content?: string }).content),
      workers: r.workers.map((w) => ({
        sourceId: w.sourceId,
        role: w.role,
        events: w.events.map((e) => (e as { content?: string }).content),
      })),
    });

    expect(project(reloadResult)).toEqual(project(liveResult));
    // Reload has no worker_end, so status stays "running" (renderers treat a
    // non-streaming running group as finished).
    expect(reloadResult.workers[0].status).toBe('running');
  });

  it('falls back to the source_id prefix for the role when no label exists', () => {
    const events = [
      ev({
        type: 'tool_call',
        sequence: 1,
        source: 'tooluse_ONLY_NESTED',
        source_id: 'worker-0#3',
        tool_id: 'cedar-9',
        tool_name: 'x',
        tool_args: {},
      }),
    ];
    const { workers } = partitionEventsBySource(events);
    expect(workers[0].role).toBe('worker-0');
  });
});
