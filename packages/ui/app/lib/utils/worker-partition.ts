/**
 * Partition a response's sequence-ordered event timeline into the lead
 * agent's stream and per-worker sub-streams.
 *
 * Spawned chat workers stream their events interleaved with the lead's on one
 * SSE channel, tagged with a unique `source_id` ("role#ordinal"). Partitioning
 * MUST happen before content merging or tool-call pairing so content and tool
 * calls from different workers never merge or pair. `worker_start` /
 * `worker_end` bracket events are consumed here (they label the group and set
 * its terminal status) and are not returned as renderable events.
 *
 * Works identically for the live stream and for a database reload: persisted
 * part metadata carries `source`/`source_id`, restored by part-to-event.ts.
 * Reloads have no lifecycle brackets, so a group's status stays "running" —
 * renderers should treat a non-streaming "running" group as finished.
 */

import { StreamingEvent } from '@/lib/services/streaming-types';

export interface WorkerEventGroup {
  /** Unique worker instance id, e.g. "researcher#1". */
  sourceId: string;
  /** Worker role label, e.g. "researcher". */
  role: string;
  /** Goal preview from worker_start (empty on reload). */
  goal: string;
  /** Terminal status from worker_end; "running" until it arrives. */
  status: 'running' | 'completed' | 'failed';
  /** Sequence of the group's first event — orders groups deterministically. */
  firstSequence: number;
  /** Timestamp of the group's first event (bracket included), for interleave. */
  firstTimestamp: string | undefined;
  /** The worker's renderable events, in stream order (brackets excluded). */
  events: StreamingEvent[];
}

export interface PartitionedTimeline {
  /** Lead-agent events (source_id unset), in stream order. */
  lead: StreamingEvent[];
  /** Worker sub-streams keyed by source_id, ordered by first sequence. */
  workers: WorkerEventGroup[];
}

/**
 * Split a sequence-ordered timeline into the lead stream and worker groups.
 *
 * Events without `source_id` belong to the lead. Events sharing a `source_id`
 * form one group even when interleaved with other workers or the lead —
 * duplicate roles across spawn rounds stay distinct because `source_id`
 * carries an execution-unique ordinal. Nested SDK events keep their `source`
 * (parent tool id) untouched for per-group nesting.
 */
export function partitionEventsBySource(
  events: StreamingEvent[],
): PartitionedTimeline {
  const lead: StreamingEvent[] = [];
  const byId = new Map<string, WorkerEventGroup>();

  for (const event of events) {
    const sourceId = event.source_id;
    if (!sourceId) {
      lead.push(event);
      continue;
    }

    let group = byId.get(sourceId);
    if (!group) {
      group = {
        sourceId,
        role: '',
        goal: '',
        status: 'running',
        firstSequence: event.sequence ?? Number.MAX_SAFE_INTEGER,
        firstTimestamp: event.timestamp,
        events: [],
      };
      byId.set(sourceId, group);
    }
    if (event.sequence !== undefined && event.sequence < group.firstSequence) {
      group.firstSequence = event.sequence;
    }

    if (event.type === 'worker_start') {
      const start = event as StreamingEvent & { role?: string; goal?: string };
      if (start.role) group.role = start.role;
      if (start.goal) group.goal = start.goal;
      continue; // Bracket — labels the group, never rendered.
    }
    if (event.type === 'worker_end') {
      const end = event as StreamingEvent & { status?: string };
      group.status = end.status === 'failed' ? 'failed' : 'completed';
      continue; // Bracket — closes the group, never rendered.
    }

    // Fall back to `source` for the label when it matches the source_id's
    // role prefix (reloads have no worker_start; nested SDK events carry a
    // parent tool id in `source`, which never matches, so they're skipped).
    if (
      !group.role &&
      event.source &&
      sourceId.startsWith(`${event.source}#`)
    ) {
      group.role = event.source;
    }
    group.events.push(event);
  }

  const workers = Array.from(byId.values())
    .map((group) => ({
      ...group,
      role: group.role || group.sourceId.split('#')[0] || 'worker',
    }))
    .sort((a, b) => a.firstSequence - b.firstSequence);

  return { lead, workers };
}
