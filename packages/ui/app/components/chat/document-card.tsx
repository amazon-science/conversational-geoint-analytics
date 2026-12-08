'use client';

import React from 'react';
import { DocumentEvent } from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { ExternalLink } from 'lucide-react';

interface DocumentCardProps {
  document: DocumentEvent;
  isNew?: boolean;
  className?: string;
  summary?: string;
}

export const DocumentCard = React.memo(function DocumentCard({
  document,
  isNew = false,
  className = '',
  summary = '',
}: DocumentCardProps) {
  const domain = React.useMemo(() => {
    try {
      if (document.pointer?.startsWith('http')) {
        return new URL(document.pointer).hostname;
      }
    } catch (_e) {
      // Ignore parsing errors
    }
    return null;
  }, [document.pointer]);

  const isWebDocument = document.pointer?.startsWith('http');

  return (
    <div
      className={cn(
        'document-card p-4 mb-3 bg-document-background rounded-[15px] border border-document-border',
        'transition-all duration-300',
        isNew && 'animate-fade-in',
        className,
      )}
    >
      <div className="flex flex-col">
        <h3 className="font-medium text-base text-content-primary mb-1">
          {document.title || 'Document'}
        </h3>

        {summary && (
          <p className="text-sm text-content-secondary line-clamp-3">
            {summary}
          </p>
        )}

        {!summary && domain && (
          <div className="text-sm text-content-tertiary">
            <span className="truncate">{domain}</span>
            {document.page_count && (
              <span className="ml-2">{document.page_count} pages</span>
            )}
          </div>
        )}

        {isWebDocument && (
          <div className="mt-1">
            <a
              href={document.pointer}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center text-sm text-primary-text hover:underline"
            >
              View source
              <ExternalLink className="icon-sm ml-1 icon-tertiary stroke-[1.1]" />
            </a>
          </div>
        )}
      </div>
    </div>
  );
});

export default React.memo(DocumentCard, (prevProps, nextProps) => {
  return (
    prevProps.document.title === nextProps.document.title &&
    prevProps.document.pointer === nextProps.document.pointer &&
    prevProps.document.mime_type === nextProps.document.mime_type &&
    prevProps.isNew === nextProps.isNew &&
    prevProps.className === nextProps.className
  );
});
