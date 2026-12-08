'use client';

import React from 'react';
import {
  UIActionEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Sparkles } from 'lucide-react';

export const UIActionEventRenderer: React.FC<
  Omit<EventRendererProps<UIActionEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  const paramsStr = React.useMemo(() => {
    try {
      const entries = Object.entries(event.params || {});
      if (entries.length === 0) return '';
      if (entries.length <= 3) {
        return (
          '{ ' +
          entries.map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(', ') +
          ' }'
        );
      }
      return JSON.stringify(event.params, null, 2);
    } catch {
      return String(event.params);
    }
  }, [event.params]);

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Sparkles className="h-3.5 w-3.5 text-[#EC4899] flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          UI Action
        </span>
      </div>

      <div className="px-3 pb-2.5">
        <div className="rounded-md bg-[#FDF2F8] border border-[#FCE7F3] px-3 py-2">
          <p className="text-xs font-mono text-[#DB2777]">
            {event.action}
            {paramsStr && (
              <>
                {' \u2192 '}
                <span className="text-[#EC4899]">{paramsStr}</span>
              </>
            )}
          </p>
        </div>
      </div>
    </div>
  );
};

export default UIActionEventRenderer;
