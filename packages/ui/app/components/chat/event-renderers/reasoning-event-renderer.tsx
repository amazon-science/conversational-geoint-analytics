'use client';

import React, { useState } from 'react';
import {
  ReasoningEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { ChevronRight } from 'lucide-react';

export const ReasoningEventRenderer: React.FC<
  Omit<EventRendererProps<ReasoningEvent>, 'isInline'>
> = ({
  event,
  events,
  isLatest: _isLatest = false,
  className = '',
  isGrouped = false,
}) => {
  const [isExpanded, setIsExpanded] = useState(false);

  const allEvents = isGrouped && events && events.length > 1 ? events : [event];
  const texts = allEvents
    .map((e) => (e as ReasoningEvent).text || '')
    .filter(Boolean);

  const previewText = texts.length > 0
    ? texts[0].length > 80
      ? `${texts[0].substring(0, 80).replace(/\n/g, ' ')}...`
      : texts[0].replace(/\n/g, ' ')
    : 'Thinking...';

  return (
    <div className={cn('text-xs', className)}>
      <button
        type="button"
        onClick={() => setIsExpanded(!isExpanded)}
        className="flex items-center gap-1 text-content-tertiary hover:text-content-secondary transition-colors cursor-pointer select-none"
      >
        <ChevronRight
          className={cn(
            'h-3 w-3 transition-transform',
            isExpanded && 'rotate-90',
          )}
        />
        <span className="italic">Thinking</span>
        {!isExpanded && texts.length === 1 && (
          <span className="text-content-tertiary truncate max-w-[400px]">
            &mdash; {previewText}
          </span>
        )}
        {!isExpanded && texts.length > 1 && (
          <span className="text-content-tertiary">
            ({texts.length} steps)
          </span>
        )}
      </button>

      {isExpanded && (
        <div className="mt-1.5 ml-4 space-y-2">
          {texts.map((text, i) => (
            <p
              key={i}
              className="text-xs text-content-tertiary italic whitespace-pre-wrap leading-relaxed"
            >
              {text}
            </p>
          ))}
        </div>
      )}
    </div>
  );
};

export default ReasoningEventRenderer;
