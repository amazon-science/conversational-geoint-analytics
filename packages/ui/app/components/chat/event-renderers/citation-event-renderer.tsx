'use client';

import React from 'react';
import {
  CitationEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Quote } from 'lucide-react';

export const CitationEventRenderer: React.FC<
  Omit<EventRendererProps<CitationEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  const refNum = event.reference_number ?? event.citation_id ?? '?';

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Quote className="h-3.5 w-3.5 text-info-text flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Citation
        </span>
      </div>

      <div className="px-3 pb-2.5">
        <div className="rounded-md bg-[#F0F9FF] border border-[#DBEAFE] px-3 py-2 flex items-start gap-2.5">
          <span className="flex-shrink-0 flex items-center justify-center h-5 w-5 rounded-full bg-info text-white text-xs font-medium mt-0.5">
            {refNum}
          </span>
          <p className="text-xs text-content-secondary italic min-w-0">
            &ldquo;{event.text}&rdquo;
            {event.page && (
              <span className="text-content-tertiary not-italic">
                {' '}
                (p. {event.page})
              </span>
            )}
          </p>
        </div>
      </div>
    </div>
  );
};

export default CitationEventRenderer;
