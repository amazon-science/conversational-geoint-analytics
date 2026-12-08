'use client';

import React from 'react';
import {
  StatusEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Activity } from 'lucide-react';

export const StatusEventRenderer: React.FC<
  Omit<EventRendererProps<StatusEvent>, 'isInline' | 'isCollapsible'>
> = ({
  event,
  events,
  isLatest = false,
  className = '',
  isGrouped = false,
}) => {
  if (isGrouped && events && events.length > 1) {
    return (
      <GroupedStatusRenderer
        events={events}
        isLatest={isLatest}
        className={className}
      />
    );
  }

  return (
    <SingleStatusRenderer
      event={event}
      isLatest={isLatest}
      className={className}
    />
  );
};

/** A status event's line: its message, or its status when it has none. */
function statusText(event: StatusEvent): string {
  return event.message || event.status || '';
}

const SingleStatusRenderer: React.FC<{
  event: StatusEvent;
  isLatest?: boolean;
  className?: string;
}> = ({ event, isLatest = false, className = '' }) => {
  const text = statusText(event);

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        isLatest && 'border-medium',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Activity className="h-3.5 w-3.5 text-warning-text flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Status Update
        </span>
      </div>

      {text && (
        <div className="px-3 pb-2.5">
          <div className="rounded-md bg-surface-elevated border border-subtle px-3 py-2">
            <div className="flex items-center gap-2">
              <span className="h-1.5 w-1.5 rounded-full bg-accent flex-shrink-0" />
              <p className="text-sm text-content-secondary">{text}</p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

const GroupedStatusRenderer: React.FC<{
  events: StatusEvent[];
  isLatest?: boolean;
  className?: string;
}> = ({ events, isLatest = false, className = '' }) => {
  const sorted = [...events].sort(
    (a, b) =>
      new Date(a.timestamp || '').getTime() -
      new Date(b.timestamp || '').getTime(),
  );

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        isLatest && 'border-medium',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Activity className="h-3.5 w-3.5 text-warning-text flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Status Updates
        </span>
        <span className="text-xs text-content-tertiary">
          {sorted.length} updates
        </span>
      </div>

      <div className="px-3 pb-2.5 space-y-1">
        {sorted.map((event, index) => {
          return (
            <div
              key={`status-${event.sequence || index}`}
              className="flex items-center gap-2 text-sm py-0.5"
            >
              <span
                className={cn(
                  'h-1.5 w-1.5 rounded-full flex-shrink-0',
                  index === sorted.length - 1
                    ? 'bg-accent'
                    : 'bg-content-tertiary',
                )}
              />
              <span className="text-content-secondary truncate">
                {statusText(event)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
};

SingleStatusRenderer.displayName = 'SingleStatusRenderer';
GroupedStatusRenderer.displayName = 'GroupedStatusRenderer';

export default StatusEventRenderer;
