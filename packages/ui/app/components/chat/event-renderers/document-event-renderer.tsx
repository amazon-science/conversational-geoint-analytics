'use client';

import React from 'react';
import {
  DocumentEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { FileText } from 'lucide-react';

export const DocumentEventRenderer: React.FC<
  Omit<EventRendererProps<DocumentEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  const meta: string[] = [];
  if (event.mime_type) meta.push(event.mime_type);
  if (event.word_count) meta.push(`${event.word_count.toLocaleString()} rows`);
  if (event.page_count) meta.push(`${event.page_count} pages`);

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        className,
      )}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <FileText className="h-3.5 w-3.5 text-warning-text flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Document
        </span>
      </div>

      <div className="px-3 pb-2.5">
        <div className="rounded-md bg-surface-secondary border border-subtle px-3 py-2 flex items-start gap-2.5">
          <FileText className="h-4 w-4 text-warning-text mt-0.5 flex-shrink-0" />
          <div className="min-w-0">
            <p className="text-xs font-medium text-content-primary truncate">
              {event.title}
            </p>
            {meta.length > 0 && (
              <p className="text-xs text-content-tertiary mt-0.5">
                {meta.join(' \u00B7 ')}
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

export default DocumentEventRenderer;
