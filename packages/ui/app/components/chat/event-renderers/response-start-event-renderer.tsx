'use client';

import React from 'react';
import {
  ResponseStartEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Play } from 'lucide-react';

/**
 * ResponseStartEvent marks the beginning of a response stream.
 * Hidden from chat view by default (in EventStream hide list).
 * Renders a minimal card when explicitly shown (e.g. debug mode).
 */
export const ResponseStartEventRenderer: React.FC<
  Omit<EventRendererProps<ResponseStartEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Play className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Response Start
        </span>
      </div>
      <div className="px-3 pb-2.5">
        <p className="text-xs text-content-tertiary font-mono">
          model: {event.model_id} &middot; task: {event.task}
        </p>
      </div>
    </div>
  );
};

export default ResponseStartEventRenderer;
