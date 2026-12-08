'use client';

import React from 'react';
import {
  ResponseEndEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Square } from 'lucide-react';

/**
 * ResponseEndEvent marks response completion.
 * Hidden from chat view by default (in EventStream hide list).
 * Renders a minimal card when explicitly shown (e.g. debug mode).
 */
export const ResponseEndEventRenderer: React.FC<
  Omit<EventRendererProps<ResponseEndEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Square className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Response End
        </span>
      </div>
      <div className="px-3 pb-2.5">
        <p className="text-xs text-content-tertiary font-mono">
          status: {event.status}
        </p>
      </div>
    </div>
  );
};

export default ResponseEndEventRenderer;
