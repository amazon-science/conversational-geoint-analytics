'use client';

import React, { useCallback } from 'react';
import { Markdown } from '@/components/ui/markdown';
import { useCitationStore } from '@/lib/store/citation-slice';
import {
  EventRendererProps,
  ContentEvent,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';

export const ContentEventRenderer: React.FC<
  Omit<EventRendererProps<ContentEvent>, 'isInline'>
> = ({ event, isLatest = false, className = '' }) => {
  const { getDocumentById } = useCitationStore();
  const content = event.content || '';

  // Event-delegated click handler for citation markers
  const handleCitationClick = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      const target = e.target as HTMLElement;
      if (target.classList.contains('citation-marker')) {
        e.preventDefault();
        e.stopPropagation();

        const documentId = target.getAttribute('data-document-id');
        if (documentId) {
          const document = getDocumentById(documentId);
          if (document?.pointer) {
            window.open(document.pointer, '_blank');
          }
        }
      }
    },
    [getDocumentById],
  );

  return (
    <div
      className={cn(
        'py-2 text-content-secondary text-sm',
        className,
      )}
    >
      <div
        className="prose prose-sm prose-neutral max-w-none dark:prose-invert font-sans text-sm leading-relaxed [&_pre]:font-mono [&_code]:font-mono [&_p]:my-1.5 [&_ul]:my-1.5 [&_ol]:my-1.5 [&_li]:my-0.5"
        onClick={handleCitationClick}
      >
        <Markdown content={content || ''} isStreaming={isLatest} />
      </div>
    </div>
  );
};

export default ContentEventRenderer;
