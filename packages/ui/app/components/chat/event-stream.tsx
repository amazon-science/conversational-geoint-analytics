'use client';

import React, { memo, useCallback } from 'react';
import {
  StreamingEvent,
  StreamingEventType,
  ContentEvent,
  ToolCallEvent,
  ToolReturnEvent,
  ToolActivityEvent,
  StatusEvent,
} from '@/lib/services/streaming-types';
import { renderEvent } from '@/lib/store/core-registry';
import { cn } from '@/lib/utils';
import { useRenderingPreferences } from '@/components/rendering/rendering-context';
import { ToolActivityGroupRenderer } from '@/components/chat/event-renderers/tool-activity-event-renderer';
import {
  useMessageEvents,
  useMessageContent,
} from '@/lib/store/message/selectors';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { convertPartsToEvents } from '@/lib/utils/part-to-event';
import { partitionEventsBySource } from '@/lib/utils/worker-partition';
import type { WorkerEventGroup } from '@/lib/utils/worker-partition';
import { WorkerSection } from '@/components/chat/worker-section';
import { ContentSegmentingEventType } from '@fangorn/core';

interface EventStreamProps {
  messageId: string;
  isStreaming?: boolean;
  className?: string;
  /**
   * Event types to hide from the timeline.
   * Default: ['metadata', 'response_end', 'response_start']
   * Use empty array to show all events.
   */
  hide?: StreamingEventType[];
}

interface EventItemProps {
  group: {
    event: StreamingEvent;
    uniqueId: string;
    isLatest: boolean;
    isLastInGroup: boolean;
  };
  index: number;
  showEventTimestamps: boolean;
  getEventKey: (event: StreamingEvent) => string;
  isEventExpanded: (event: StreamingEvent) => boolean;
  toggleEventExpansion: (key: string) => void;
}

const EventItem = memo(
  function EventItem(props: EventItemProps) {
    const {
      group,
      showEventTimestamps,
      getEventKey,
      isEventExpanded,
      toggleEventExpansion,
    } = props;

    const { event, isLatest, isLastInGroup } = group;
    const eventKey = getEventKey(event);
    const expanded = isEventExpanded(event);
    const eventTypeClass = `event-type-${event.type}`;

    const needsSeparation = event.type === 'content';

    const renderEventWithStyling = () => {
      if (event.type === 'document' || event.type === 'citation') {
        return (
          <div className="event-document pl-2 my-8 rounded-r transition-all duration-300">
            {renderEvent(event, {
              isLatest,
              className: 'document-event',
            })}
          </div>
        );
      }

      if (event.type === 'status') {
        return (
          <div className="event-status text-sm text-muted-foreground my-6 transition-all duration-300">
            {renderEvent(event, {
              isLatest,
              className: 'status-event',
            })}
          </div>
        );
      }

      if (event.type === 'error') {
        return (
          <div className="event-error my-6 transition-all duration-300">
            {renderEvent(event, {
              isLatest,
              className: 'error-event',
            })}
          </div>
        );
      }

      return (
        <div
          className={cn(
            'relative rounded transition-all duration-300',
            'after:transform after:-translate-x-1/2',
          )}
        >
          {renderEvent(event, {
            isLatest,
            className: 'content-event',
          })}
        </div>
      );
    };

    const itemClassName = cn(
      'transition-all duration-300',
      eventTypeClass,
      needsSeparation && 'content-block-item',
      isLastInGroup && 'mb-2',
      expanded && 'event-expanded',
      (event.type === 'document' ||
        event.type === 'citation' ||
        event.type === 'status' ||
        event.type === 'error') &&
        'my-4',
    );

    const handleClick = useCallback(
      () => toggleEventExpansion(eventKey),
      [toggleEventExpansion, eventKey],
    );

    return (
      <>
        <div className={itemClassName} onClick={handleClick}>
          {renderEventWithStyling()}
          {showEventTimestamps && event.timestamp && (
            <div className="event-timestamp text-xs text-content-muted mt-1">
              {new Date(event.timestamp).toLocaleTimeString()}
            </div>
          )}
        </div>
      </>
    );
  },
  (prevProps, nextProps) => {
    const prevEvent = prevProps.group.event;
    const nextEvent = nextProps.group.event;

    if (prevEvent.type === 'content' && nextEvent.type === 'content') {
      const prevContent = (prevEvent as ContentEvent).content;
      const nextContent = (nextEvent as ContentEvent).content;
      if (prevContent !== nextContent) {
        // Content changed, should re-render
        return false;
      }
    }

    return (
      prevProps.group.isLatest === nextProps.group.isLatest &&
      prevProps.group.isLastInGroup === nextProps.group.isLastInGroup &&
      prevEvent.type === nextEvent.type &&
      prevEvent.sequence === nextEvent.sequence &&
      prevProps.showEventTimestamps === nextProps.showEventTimestamps
    );
  },
);

// One renderable group in a processed stream — either a merged content
// block, a tool_activity batch, or a run of same-type events.
interface ProcessedGroup {
  type: StreamingEventType | 'tool_activity';
  events: (StreamingEvent | ToolActivityEvent)[];
  uniqueId: string;
  isLatest: boolean;
  isGrouped: boolean;
}

/**
 * Merge content deltas, pair tool_call/tool_return into activities (with
 * nested SDK lineage), and group sequential same-type events — for ONE
 * agent's sub-stream. Partitioning by `source_id` happens BEFORE this runs,
 * so content and tool calls from different workers never merge or pair.
 * `keyPrefix` keeps React keys unique across partitions.
 */
function buildProcessedGroups(
  visibleEvents: StreamingEvent[],
  latestEventByType: Record<string, StreamingEvent>,
  isStreaming: boolean,
  keyPrefix: string,
): ProcessedGroup[] {
  if (!visibleEvents.length) return [];

  // --- Merge content deltas into blocks ---------------------------------
  const contentBlocks: Record<string, ContentEvent> = (() => {
    const contentEvents = visibleEvents.filter(
      (event: StreamingEvent) => event.type === 'content',
    );
    if (!contentEvents.length) return {};

    // This approach splits content blocks when they're interrupted by other event types
    const contentGroups: Record<string, ContentEvent[]> = {};
    const allEvents = [...visibleEvents]; // Use all events to preserve chronology

    allEvents.sort((a, b) => {
      if (a.sequence !== undefined && b.sequence !== undefined) {
        return a.sequence - b.sequence;
      }
      return (
        new Date(a.timestamp || 0).getTime() -
        new Date(b.timestamp || 0).getTime()
      );
    });

    // Track whether a segmenting event has landed since the last content
    // delta. Only CONTENT-SEGMENTING types (the OpenAPI-bound contract from
    // heartwood's taxonomy — tool activity, artifacts, errors …) close a
    // content block: they render as their own visible block, so the text
    // around them is intentionally separate markdown. Everything else —
    // citations and documents that land mid-sentence, status/reasoning
    // chatter, and any FUTURE event type — must not split a streaming
    // markdown document: a bold span, fence, or list opened before the
    // boundary and closed after it would render as literal ** / ``` text.
    const segmentingTypes = new Set<string>(
      Object.values(ContentSegmentingEventType),
    );
    let currentGroupKey = '';
    let interruptedSinceLastContent = false;

    allEvents.forEach((event: StreamingEvent, index: number) => {
      if (event.type === 'content') {
        const contentEvent = event as ContentEvent;
        const blockIndex = (contentEvent as any).content_block_index ?? 0;

        if (interruptedSinceLastContent || currentGroupKey === '') {
          currentGroupKey = `content-block-${blockIndex}-${index}`;
          contentGroups[currentGroupKey] = [];
        }
        interruptedSinceLastContent = false;

        contentGroups[currentGroupKey].push(contentEvent);
      } else if (segmentingTypes.has(event.type)) {
        interruptedSinceLastContent = true;
      }
    });

    const blocks: Record<string, ContentEvent> = {};
    Object.entries(contentGroups).forEach(([groupKey, events]) => {
      if (events.length > 0) {
        blocks[groupKey] = {
          ...events[0],
          content: events.map((e) => e.content || '').join(''),
        };
      }
    });

    return blocks;
  })();

  const mergedContentEvents: ProcessedGroup[] = Object.entries(
    contentBlocks,
  ).map(([groupKey, event], index) => {
    return {
      type: 'content' as StreamingEventType | 'tool_activity',
      events: [event] as (StreamingEvent | ToolActivityEvent)[],
      uniqueId: `${keyPrefix}${groupKey}-${index}`,
      isLatest: latestEventByType.content?.type === 'content' && isStreaming,
      isGrouped: false,
    };
  });

  // --- Pair tool_call + tool_return into ToolActivityEvent objects ---
  const toolCallEvents = (visibleEvents as StreamingEvent[]).filter(
    (e: StreamingEvent): e is ToolCallEvent => e.type === 'tool_call',
  );
  const toolReturnEvents = (visibleEvents as StreamingEvent[]).filter(
    (e: StreamingEvent): e is ToolReturnEvent => e.type === 'tool_return',
  );
  const returnByToolId = new Map<string, ToolReturnEvent>();
  toolReturnEvents.forEach((e: ToolReturnEvent) => returnByToolId.set(e.tool_id, e));

  // One activity per tool_id. The timeline can hold the same call twice
  // (stream resume replays buffered events; argument-delta streaming can
  // also emit repeats) — without this dedupe, duplicate activities render
  // duplicate React keys. Keep the richest call event: later ones carry
  // the fully-accumulated args.
  const callByToolId = new Map<string, ToolCallEvent>();
  toolCallEvents.forEach((call: ToolCallEvent) => {
    const existing = callByToolId.get(call.tool_id);
    if (!existing || (call.sequence ?? 0) >= (existing.sequence ?? 0)) {
      callByToolId.set(call.tool_id, call);
    }
  });

  const allActivities: ToolActivityEvent[] = Array.from(callByToolId.values()).map(
    (call: ToolCallEvent) => ({
      type: 'tool_activity' as const,
      response_id: call.response_id,
      sequence: call.sequence,
      timestamp: call.timestamp,
      tool_id: call.tool_id,
      tool_name: call.tool_name,
      call,
      result: returnByToolId.get(call.tool_id) ?? null,
    }),
  );

  // --- Nest SDK calls under their execute_python step -------------------
  // The code-native agent's real MCP calls happen INSIDE execute_python;
  // the SDK invoker emits them with `source` = the enclosing step's
  // tool_use_id. Rendering them as siblings triplicates the same action
  // (the step's code announces the call, the nested events report it, the
  // step's stdout re-quotes the result). Attach children to their parent
  // and surface only top-level activities in the stream. This runs per
  // source partition, so a worker's nested SDK calls stay under that
  // worker's sandbox step.
  //
  // Fallback for events from before lineage stamping (old Valkey buffers,
  // persisted history): a `cedar-`-prefixed tool_id whose call sequence
  // falls inside an execute_python step's call→return sequence range
  // belongs to that step.
  const activityByToolId = new Map<string, ToolActivityEvent>();
  allActivities.forEach((a) => activityByToolId.set(a.tool_id, a));

  const isSandboxStep = (a: ToolActivityEvent) =>
    a.tool_name?.endsWith('execute_python');

  const stepRanges = allActivities
    .filter(isSandboxStep)
    .map((a) => ({
      activity: a,
      start: a.call.sequence ?? -1,
      end: a.result?.sequence ?? Number.MAX_SAFE_INTEGER,
    }))
    .filter((r) => r.start >= 0);

  const findParent = (a: ToolActivityEvent): ToolActivityEvent | null => {
    // Explicit lineage wins.
    const source = a.call.source;
    if (source) return activityByToolId.get(source) ?? null;
    // Legacy fallback: nested SDK ids are cedar-*; contain by sequence.
    if (!a.tool_id?.startsWith('cedar-')) return null;
    const seq = a.call.sequence;
    if (seq === undefined) return null;
    const range = stepRanges.find((r) => r.start < seq && seq < r.end);
    return range?.activity ?? null;
  };

  const toolActivities: ToolActivityEvent[] = [];
  for (const activity of allActivities) {
    const parent = findParent(activity);
    if (parent && parent !== activity) {
      (parent.children ??= []).push(activity);
    } else {
      toolActivities.push(activity);
    }
  }

  // Orphaned tool_returns (no matching tool_call in the timeline — the
  // call event was dropped or fell outside a resume window) must render
  // through the SAME activity path as everything else, not fall through to
  // the legacy per-event renderer. Synthesize an activity from the return.
  for (const ret of toolReturnEvents) {
    if (callByToolId.has(ret.tool_id)) continue;
    const synthetic: ToolActivityEvent = {
      type: 'tool_activity' as const,
      response_id: ret.response_id,
      sequence: ret.sequence,
      timestamp: ret.timestamp,
      tool_id: ret.tool_id,
      tool_name: ret.tool_name,
      call: {
        type: 'tool_call' as const,
        response_id: ret.response_id,
        sequence: ret.sequence,
        timestamp: ret.timestamp,
        tool_name: ret.tool_name,
        tool_id: ret.tool_id,
        tool_args: {},
        source: ret.source,
      },
      result: ret,
    };
    const parent = findParent(synthetic);
    if (parent) {
      (parent.children ??= []).push(synthetic);
    } else {
      toolActivities.push(synthetic);
    }
  }

  // Collect all reasoning events into a single group (they're scattered between tool events)
  const reasoningEvents = (visibleEvents as StreamingEvent[]).filter(
    (e: StreamingEvent) => e.type === 'reasoning',
  );

  // Process non-content, non-tool, non-reasoning events with sequential
  // grouping. ALL tool events are excluded: paired ones became activities,
  // and orphaned returns got synthetic activities above — nothing may fall
  // through to the legacy per-event tool renderers.
  const nonContentEvents = visibleEvents.filter(
    (event: StreamingEvent) => {
      if (event.type === 'content') return false;
      if (event.type === 'reasoning') return false;
      if (event.type === 'tool_call') return false;
      if (event.type === 'tool_return') return false;
      return true;
    },
  );

  const sequentialGroups: ProcessedGroup[] = [];

  let currentGroup: StreamingEvent[] = [];
  let currentType: StreamingEventType | null = null;

  nonContentEvents.forEach((event: StreamingEvent) => {
    if (currentType === null || currentType !== event.type) {
      if (currentGroup.length > 0) {
        const groupId = `${keyPrefix}group-${currentType}-${sequentialGroups.length}`;
        const hasLatestEvent = currentGroup.some(
          (e) => latestEventByType[e.type]?.sequence === e.sequence,
        );
        sequentialGroups.push({
          type: currentType as StreamingEventType,
          events: [...currentGroup],
          uniqueId: groupId,
          isLatest: hasLatestEvent && isStreaming,
          isGrouped: currentGroup.length > 1,
        });
      }
      currentGroup = [event];
      currentType = event.type as StreamingEventType;
    } else {
      currentGroup.push(event);
    }
  });

  if (currentGroup.length > 0 && currentType !== null) {
    const groupId = `${keyPrefix}group-${currentType}-${sequentialGroups.length}`;
    const hasLatestEvent = currentGroup.some(
      (e) => latestEventByType[e.type]?.sequence === e.sequence,
    );
    sequentialGroups.push({
      type: currentType,
      events: [...currentGroup],
      uniqueId: groupId,
      isLatest: hasLatestEvent && isStreaming,
      isGrouped: currentGroup.length > 1,
    });
  }

  // Interleave tool_activity groups chronologically: group consecutive
  // tool calls together, but split when content appears between them.
  if (toolActivities.length > 0) {
    const sorted = [...toolActivities].sort((a, b) => {
      if (a.sequence !== undefined && b.sequence !== undefined) return a.sequence - b.sequence;
      return new Date(a.timestamp || 0).getTime() - new Date(b.timestamp || 0).getTime();
    });

    const contentSequences = new Set(
      (visibleEvents as StreamingEvent[])
        .filter((e: StreamingEvent) => e.type === 'content')
        .map((e: StreamingEvent) => e.sequence)
        .filter((s): s is number => s !== undefined),
    );

    let currentToolGroup: ToolActivityEvent[] = [sorted[0]];
    for (let i = 1; i < sorted.length; i++) {
      const prevSeq = sorted[i - 1].sequence ?? 0;
      const currSeq = sorted[i].sequence ?? 0;
      let hasContentBetween = false;
      for (const cs of contentSequences) {
        if (cs > prevSeq && cs < currSeq) {
          hasContentBetween = true;
          break;
        }
      }
      if (hasContentBetween) {
        const anyRunning = currentToolGroup.some((a) => a.result === null);
        sequentialGroups.push({
          type: 'tool_activity',
          events: currentToolGroup,
          uniqueId: `${keyPrefix}group-tool-activity-${sequentialGroups.length}`,
          isLatest: anyRunning && isStreaming,
          isGrouped: currentToolGroup.length > 1,
        });
        currentToolGroup = [sorted[i]];
      } else {
        currentToolGroup.push(sorted[i]);
      }
    }
    const anyRunning = currentToolGroup.some((a) => a.result === null);
    sequentialGroups.push({
      type: 'tool_activity',
      events: currentToolGroup,
      uniqueId: `${keyPrefix}group-tool-activity-${sequentialGroups.length}`,
      isLatest: anyRunning && isStreaming,
      isGrouped: currentToolGroup.length > 1,
    });
  }

  if (reasoningEvents.length > 0) {
    sequentialGroups.push({
      type: 'reasoning' as StreamingEventType,
      events: reasoningEvents,
      uniqueId: `${keyPrefix}group-reasoning-0`,
      isLatest: false,
      isGrouped: reasoningEvents.length > 1,
    });
  }

  const allGroups = [...mergedContentEvents, ...sequentialGroups];

  const groupsWithTimestamps = allGroups.map((group) => {
    const firstEvent = group.events[0];
    const timestamp = firstEvent?.timestamp
      ? new Date(firstEvent.timestamp).getTime()
      : 0;
    return { ...group, timestampValue: timestamp };
  });

  groupsWithTimestamps.sort((a, b) => a.timestampValue - b.timestampValue);

  return groupsWithTimestamps.map(
    ({ timestampValue: _timestampValue, ...group }) => group,
  );
}

/**
 * The goals a turn's `spawn` calls handed out, indexed by worker ordinal.
 *
 * A worker's goal arrives on its `worker_start` bracket, which is a lifecycle
 * event and never persisted — so a reloaded transcript would show a bare
 * "researcher#2" with no hint of its purpose. The spawn call's `tasks` argument
 * IS persisted, and this recovers the goal from it.
 *
 * The alignment is exact rather than a guess: a `source_id` is
 * `<role>#<ordinal>` where the ordinal counts every worker spawned so far in the
 * turn (1-based, continuing across rounds), so flattening each call's `tasks` in
 * call order puts the worker with ordinal N at index N-1.
 */
function resolveSpawnedTasks(
  leadEvents: StreamingEvent[],
): Array<{ role: string; goal: string }> {
  const calls = (leadEvents as StreamingEvent[])
    .filter(
      (e): e is ToolCallEvent => e.type === 'tool_call' && e.tool_name === 'spawn',
    )
    .sort((a, b) => (a.sequence ?? 0) - (b.sequence ?? 0));

  const tasks: Array<{ role: string; goal: string }> = [];
  const seen = new Set<string>();
  for (const call of calls) {
    // A replayed call would shift every later worker onto the wrong goal.
    if (call.tool_id) {
      if (seen.has(call.tool_id)) continue;
      seen.add(call.tool_id);
    }
    const list = (call.tool_args as Record<string, unknown> | undefined)?.tasks;
    if (!Array.isArray(list)) continue;
    for (const entry of list) {
      const task = (entry ?? {}) as Record<string, unknown>;
      tasks.push({
        role: typeof task.role === 'string' ? task.role : '',
        goal: typeof task.goal === 'string' ? task.goal : '',
      });
    }
  }
  return tasks;
}

/**
 * The goal to show for a worker: the one its `worker_start` carried when the
 * stream is live, else the one its spawn task recorded.
 *
 * The recovered task is only trusted when its role matches the `source_id`'s
 * role — a mismatch means the ordinal↔task alignment does not hold (a dropped
 * spawn call, a hand-built transcript), and a confidently wrong goal is worse
 * than none.
 */
function workerGoal(
  worker: WorkerEventGroup,
  spawnedTasks: Array<{ role: string; goal: string }>,
): string {
  if (worker.goal) return worker.goal;
  const ordinal = Number(worker.sourceId.split('#')[1]);
  if (!Number.isInteger(ordinal) || ordinal < 1) return '';
  const task = spawnedTasks[ordinal - 1];
  if (!task || task.role !== worker.role) return '';
  return task.goal;
}

function EventStreamBase({
  messageId,
  isStreaming = false,
  className = '',
  hide = ['metadata', 'response_end', 'response_start'],
}: EventStreamProps) {
  const timeline = useMessageEvents(messageId);
  const messageText = useMessageContent(messageId);

  const {
    inlineDocuments,
    inlineCitations,
    isEventExpanded,
    toggleEventExpansion,
    showEventTimestamps,
    getEventKey,
  } = useRenderingPreferences();

  const { messages } = useMessageStore();
  const message = messages[messageId];

  // Deliberately NOT memoized: streaming updates must re-derive every render.
  // Keep this body free of logging — it runs once per streamed token, so even
  // a level-gated log pays for serializing the whole timeline on every token.
  const visibleEvents = (() => {
    if (!timeline || !timeline.events.length) {
      if (message?.parts && message.parts.length > 0) {
        return convertPartsToEvents(message.parts, messageId);
      }

      if (messageText) {
        return [
          {
            type: 'content',
            response_id: messageId,
            content: messageText,
            timestamp: new Date().toISOString(),
            sequence: 0,
          } as ContentEvent,
        ];
      }
      return [];
    }

    return timeline.events.filter((event: StreamingEvent) => {
      if (hide.includes(event.type as StreamingEventType)) return false;
      if (event.type === 'document' && !inlineDocuments) return false;
      if (event.type === 'citation' && !inlineCitations) return false;
      return true;
    });
  })();

  // Partition the sequence-ordered timeline BEFORE any content merging or
  // tool-call pairing: the lead (source_id unset) and one group per worker
  // source_id. Interleaved same-role workers stay distinct because source_id
  // carries an execution-unique ordinal.
  const { lead: leadEvents, workers: workerGroups } =
    partitionEventsBySource(visibleEvents);

  const spawnedTasks = resolveSpawnedTasks(leadEvents);

  const latestEventByType = timeline?.latestEventByType ?? {};

  // Lead output processes normally — it can never contain worker content.
  const processedEvents = buildProcessedGroups(
    leadEvents,
    latestEventByType,
    isStreaming,
    '',
  );

  // Each worker group processes independently, so content/tool pairing (and
  // nested SDK lineage via `source`) stays inside its own sub-stream.
  const processedWorkers = workerGroups.map((worker) => ({
    worker,
    groups: buildProcessedGroups(
      worker.events,
      {},
      isStreaming && worker.status === 'running',
      `${worker.sourceId}-`,
    ),
  }));

  if (!processedEvents.length && !processedWorkers.length && !isStreaming) {
    return null;
  }

  // Shared group renderer — used for the lead timeline and inside each
  // worker section, so both present through the same event renderers.
  const renderProcessedGroup = (
    group: ProcessedGroup,
    index: number,
    streaming: boolean,
  ) => {
    if (group.type === 'tool_activity') {
      return (
        <div key={group.uniqueId || `group-${index}`}>
          <ToolActivityGroupRenderer
            activities={group.events as ToolActivityEvent[]}
            isLatest={group.isLatest}
            isStreaming={streaming}
          />
        </div>
      );
    }

    if (group.isGrouped) {
      const firstEvent = group.events[0] as StreamingEvent;

      return (
        <div
          key={group.uniqueId || `group-${index}`}
          className={`grouped-events grouped-${group.type}`}
        >
          {renderEvent(firstEvent, {
            events: group.events as StreamingEvent[],
            isLatest: group.isLatest,
            className: `grouped-${group.type}-events`,
            isGrouped: true,
          })}
        </div>
      );
    }

    return group.events.map((event, eventIndex: number) => {
      const streamingEvent = event as StreamingEvent;
      const isLatest =
        timeline?.latestEventByType[streamingEvent.type]?.sequence ===
          streamingEvent.sequence && streaming;

      return (
        <div
          key={`${group.uniqueId}-${eventIndex}`}
          className={cn(
            streamingEvent.type === 'content' && 'content-event-container',
          )}
        >
          <EventItem
            group={{
              event: streamingEvent,
              uniqueId: `${group.uniqueId}-${eventIndex}`,
              isLatest,
              isLastInGroup: eventIndex === group.events.length - 1,
            }}
            index={eventIndex}
            showEventTimestamps={showEventTimestamps}
            getEventKey={getEventKey}
            isEventExpanded={isEventExpanded}
            toggleEventExpansion={toggleEventExpansion}
          />
        </div>
      );
    });
  };

  // Interleave lead groups and worker sections by stream position: each
  // lead group anchors at its first event's sequence; each worker section
  // at the worker's first-seen sequence. Worker sections render as labelled
  // collapsible boxes, never as fake chat messages.
  const minSequence = (group: ProcessedGroup): number => {
    let min = Number.MAX_SAFE_INTEGER;
    for (const e of group.events) {
      const seq = (e as StreamingEvent).sequence;
      if (seq !== undefined && seq < min) min = seq;
    }
    return min;
  };

  const renderItems: Array<{ sortKey: number; node: React.ReactNode }> =
    processedEvents.map((group, index) => ({
      sortKey: minSequence(group),
      node: renderProcessedGroup(group, index, isStreaming),
    }));

  processedWorkers.forEach(({ worker, groups }) => {
    // Off the rendered groups, not raw tool_call events: those include the SDK
    // calls nested inside a step, which the body shows as one card.
    const toolCount = groups.reduce(
      (n, g) => (g.type === 'tool_activity' ? n + g.events.length : n),
      0,
    );
    renderItems.push({
      sortKey: worker.firstSequence,
      node: (
        <WorkerSection
          key={`worker-${worker.sourceId}`}
          worker={{ ...worker, goal: workerGoal(worker, spawnedTasks) }}
          toolCount={toolCount}
          isStreaming={isStreaming}
        >
          {groups.map((group, index) =>
            renderProcessedGroup(
              group,
              index,
              isStreaming && worker.status === 'running',
            ),
          )}
        </WorkerSection>
      ),
    });
  });

  // Stable sort: equal keys keep lead-before-worker insertion order.
  renderItems.sort((a, b) => a.sortKey - b.sortKey);

  // Latest mid-turn progress line (StatusEvent). The backend emits these
  // during long tool calls (model training / endpoint deploy). Rendered only
  // while streaming and inside the streaming block, so it clears automatically
  // when the turn's response_end flips isStreaming off.
  const latestStatus = latestEventByType.status as StatusEvent | undefined;
  const statusMessage =
    latestStatus &&
    typeof latestStatus.message === 'string' &&
    latestStatus.message.trim()
      ? latestStatus.message.trim()
      : null;

  return (
    <div className={cn('space-y-3 w-full break-words', className)}>
      {renderItems.map((item) => item.node)}

      {isStreaming && (
        <div className="mt-2 space-y-1">
          <div className="flex items-center gap-1 pl-1">
            <div
              className="w-1 h-1 rounded-full bg-content-tertiary/50 animate-pulse"
              style={{ animationDelay: '0ms' }}
            />
            <div
              className="w-1 h-1 rounded-full bg-content-tertiary/50 animate-pulse"
              style={{ animationDelay: '150ms' }}
            />
            <div
              className="w-1 h-1 rounded-full bg-content-tertiary/50 animate-pulse"
              style={{ animationDelay: '300ms' }}
            />
          </div>
          {statusMessage && (
            <div
              className="pl-1 text-[11px] text-content-tertiary italic break-words"
              data-testid="live-status"
            >
              {statusMessage}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Export the component without memoization for better streaming
export const EventStream = EventStreamBase;
