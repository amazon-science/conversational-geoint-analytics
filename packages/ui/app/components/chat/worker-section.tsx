'use client';

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { WorkerEventGroup } from '@/lib/utils/worker-partition';

interface WorkerSectionProps {
  worker: WorkerEventGroup;
  /**
   * Top-level tool calls the worker has made so far — the progress signal.
   * Counted off the same processed groups the body renders, so the header
   * cannot disagree with what expanding shows.
   */
  toolCount: number;
  /** Whether the parent response is still streaming (affects status dot). */
  isStreaming?: boolean;
  /** The worker's already-processed event groups, rendered when expanded. */
  children: React.ReactNode;
}

/**
 * One spawned chat worker's sub-stream, as a labelled collapsible section.
 * Keyed by source_id so two same-role workers (in one spawn round or
 * across rounds) stay distinct. Not a chat message: it renders inline within
 * the lead response's event stream.
 *
 * The header is the only thing on screen while a subagent works, so it carries
 * the whole signal: status, goal, and a tool count. It shows nothing at all for
 * a prose-only worker — the tempting fallback, a raw event count, counts
 * streamed content deltas, so one paragraph would advertise "312 events" over a
 * body rendering a single block.
 *
 * The goal label is clamped rather than truncated. Both give a one-line
 * ellipsis, but `truncate` sets `white-space: nowrap`, whose min-content width
 * is the entire string; a flex ancestor missing `min-w-0` then cannot shrink
 * below it, and one long goal stretches the whole conversation column past the
 * viewport, clipping every message. Clamping leaves white-space normal, so this
 * label can never dictate the layout.
 */
export function WorkerSection({
  worker,
  toolCount,
  isStreaming = false,
  children,
}: WorkerSectionProps) {
  // Collapsed by default so a multi-worker fan-out stays a scannable list of
  // boxes the user opens on demand.
  const [expanded, setExpanded] = useState(false);

  // Reloaded histories carry no worker_end bracket, so a "running" group on a
  // non-streaming response is finished work — never show it as live.
  const status: WorkerEventGroup['status'] =
    worker.status === 'running' && !isStreaming ? 'completed' : worker.status;

  const progress =
    toolCount > 0 ? `${toolCount} tool${toolCount === 1 ? '' : 's'}` : null;

  return (
    <div
      className={cn(
        'rounded-lg border bg-card overflow-hidden min-w-0 transition-colors',
        status === 'failed' ? 'border-error/40' : 'border-subtle',
      )}
      data-worker-source-id={worker.sourceId}
    >
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center gap-2 px-3 py-2 text-xs text-left hover:bg-surface-tertiary/50 transition-colors rounded-lg select-none"
      >
        <WorkerStatusDot status={status} />
        <span className="font-medium text-content-secondary shrink-0">
          {worker.sourceId}
        </span>
        {/* Rendered even when empty so the meta stays right-aligned. */}
        <span
          className="flex-1 min-w-0 line-clamp-1 break-all text-content-tertiary"
          title={worker.goal || undefined}
        >
          {worker.goal}
        </span>
        {progress && (
          <span className="text-[10px] text-content-tertiary tabular-nums shrink-0">
            {progress}
          </span>
        )}
        {expanded ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-content-tertiary" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-content-tertiary" />
        )}
      </button>
      {expanded && (
        <div className="px-3 pb-2.5 pt-0.5 space-y-2 border-t border-subtle/60">
          {children}
        </div>
      )}
    </div>
  );
}

/**
 * Live/terminal status, drawn with the same tokens and ping animation as a
 * running tool card's status icon so a streaming subagent and a streaming tool
 * read as the same kind of thing.
 */
function WorkerStatusDot({ status }: { status: WorkerEventGroup['status'] }) {
  if (status === 'running') {
    return (
      <span className="relative flex h-3.5 w-3.5 items-center justify-center shrink-0">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-40" />
        <span className="relative inline-flex h-2 w-2 rounded-full bg-accent" />
      </span>
    );
  }
  return (
    <span className="flex h-3.5 w-3.5 items-center justify-center shrink-0">
      <span
        className={cn(
          'h-2 w-2 rounded-full',
          status === 'failed' ? 'bg-error' : 'bg-success',
        )}
      />
    </span>
  );
}
