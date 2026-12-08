'use client';

import React, { useState, useMemo } from 'react';
import { DocumentEvent } from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { X, ChevronRight } from 'lucide-react';
import { useMediaQuery } from '@/hooks/use-media-query';
import { DocumentCard } from './document-card';
import { useRenderingPreferences } from '@/components/rendering/rendering-context';
import {
  useChatDocuments,
  useChatCitations,
} from '@/lib/store/message/selectors';

type TabType = 'sources' | 'artifacts';

interface DocumentSidebarProps {
  chatId?: string;
  documents?: DocumentEvent[]; // Deprecated: Only for backwards compatibility
  className?: string;
}

export const DocumentSidebar = React.memo(function DocumentSidebar({
  chatId,
  documents: propDocuments,
  className: _className = '',
}: DocumentSidebarProps) {
  // IMPORTANT: All hooks must be called in the same order on every render

  const isMobile = useMediaQuery('(max-width: 768px)');

  const { sidebarVisible, toggleSidebar } = useRenderingPreferences();

  // Always call these hooks, but with empty strings for undefined chatIds
  const storeDocuments = useChatDocuments(chatId || '');
  const citations = useChatCitations(chatId || '');

  // 4. Use documents from props for backwards compatibility or from store
  const documents = useMemo(() => {
    const effectiveStoreDocuments = chatId ? storeDocuments : [];

    if (propDocuments && propDocuments.length > 0) {
      console.warn(
        'DocumentSidebar: documents prop is deprecated. The component now uses efficient selectors.',
      );
      return propDocuments;
    }
    return effectiveStoreDocuments;
  }, [propDocuments, storeDocuments, chatId]);

  const sidebarItems = useMemo(() => {
    const safeDocuments = documents || [];
    const effectiveCitations = chatId ? citations : [];
    const safeCitations = effectiveCitations || [];

    if (!safeDocuments || safeDocuments.length === 0) {
      return [];
    }

    const items = [...safeDocuments];

    const docIds = new Set(
      safeDocuments.map((doc: DocumentEvent) => doc.document_id),
    );

    safeCitations
      .filter(
        (citation: any) =>
          citation.document_id &&
          citation.document_title &&
          !docIds.has(citation.document_id),
      )
      .forEach((citation: any) => {
        items.push({
          type: 'document',
          document_id: citation.document_id,
          pointer: citation.document_pointer || '',
          title: citation.document_title || 'Citation Source',
          mime_type: 'application/pdf',
          response_id: citation.response_id,
          timestamp: citation.timestamp,
          sequence: citation.sequence,
        });
      });

    return items;
  }, [documents, citations, chatId]);

  // Declared up here, not next to its use, to keep hook order consistent.
  const [isMobileExpanded, setIsMobileExpanded] = useState(false);

  const [activeTab, setActiveTab] = useState<TabType>('sources');

  const isExpanded = isMobile ? isMobileExpanded : sidebarVisible;

  if (!sidebarItems || sidebarItems.length === 0) {
    return null;
  }

  const safeSidebarItems = sidebarItems || [];

  if (isMobile) {
    return (
      <>
        <button
          onClick={() => setIsMobileExpanded(true)}
          className="fixed right-2 top-16 z-20 flex items-center justify-center h-10 w-10 rounded-full bg-surface-elevated border border-subtle shadow-md"
          aria-label="Show documents panel"
        >
          <span className="text-sm font-medium">Sources</span>
        </button>

        {isExpanded && (
          <div className="fixed inset-0 bg-black bg-opacity-50 z-40 flex items-center justify-center p-4">
            <div className="bg-surface rounded-lg shadow-xl w-full max-w-md max-h-[80vh] flex flex-col">
              <div className="flex items-center justify-between p-4 border-b border-border-subtle">
                <div className="flex items-center">
                  <span className="font-medium">Sources</span>
                </div>
                <button
                  onClick={() => setIsMobileExpanded(false)}
                  className="text-content-tertiary hover:text-content-secondary"
                  aria-label="Close documents panel"
                >
                  <X className="icon-md icon-tertiary stroke-[1.1]" />
                </button>
              </div>

              <div className="overflow-y-auto p-3 flex-1">
                {documents.map((doc: DocumentEvent) => (
                  <DocumentCard
                    key={doc.document_id}
                    document={doc}
                    isNew={false}
                  />
                ))}
              </div>
            </div>
          </div>
        )}
      </>
    );
  }

  const toggleSidebarWidth = () => {
    toggleSidebar();
  };

  return (
    <>
      {!isExpanded && !isMobile && (
        <div className="fixed right-0 top-[42px] mt-6 mr-1 border-r-2 border-border-subtle flex flex-col items-end z-10">
          <div
            onClick={() => {
              setActiveTab('sources');
              if (!sidebarVisible) toggleSidebar();
            }}
            className="flex items-center justify-end px-4 cursor-pointer hover:text-content-primary transition-colors"
          >
            <span
              className={cn(
                'py-2 text-right text-base',
                activeTab === 'sources'
                  ? 'font-medium text-content-primary'
                  : 'font-medium text-content-muted',
              )}
            >
              Sources
            </span>
          </div>
          <div
            onClick={() => {
              setActiveTab('artifacts');
              if (!sidebarVisible) toggleSidebar();
            }}
            className="flex items-center justify-end px-4 cursor-pointer hover:text-content-primary transition-colors"
          >
            <span
              className={cn(
                'py-2 text-right text-base',
                activeTab === 'artifacts'
                  ? 'font-medium text-content-primary'
                  : 'font-medium text-content-muted',
              )}
            >
              Artifacts
            </span>
          </div>
        </div>
      )}

      <div
        className={cn(
          'bg-transparent border-l border-border-subtle flex flex-col transition-all duration-300',
          isExpanded ? 'w-80' : 'w-0 opacity-0 hidden',
        )}
      >
        {isExpanded ? (
          <div className="border-b border-border-subtle">
            <div className="px-4">
              <div className="flex justify-between items-center pt-2">
                <div className="flex">
                  <div
                    onClick={() => setActiveTab('sources')}
                    className={cn(
                      'py-2 px-4 transition-colors cursor-pointer relative',
                      activeTab === 'sources'
                        ? 'text-content-primary font-medium'
                        : 'text-content-muted hover:text-content-secondary',
                    )}
                  >
                    Sources
                  </div>
                  <div
                    onClick={() => setActiveTab('artifacts')}
                    className={cn(
                      'py-2 px-4 transition-colors cursor-pointer relative',
                      activeTab === 'artifacts'
                        ? 'text-content-primary font-medium'
                        : 'text-content-muted hover:text-content-secondary',
                    )}
                  >
                    Artifacts
                  </div>
                </div>
                <button
                  onClick={toggleSidebarWidth}
                  className="flex items-center justify-center h-6 w-6 rounded-full bg-surface-elevated border border-subtle shadow-sm hover:bg-surface-accent active:bg-surface-tertiary z-10"
                  aria-label="Collapse documents panel"
                >
                  <ChevronRight className="icon-sm icon-tertiary stroke-[1.1]" />
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="flex flex-col pt-2 items-end w-full">
            <div
              onClick={() => {
                setActiveTab('sources');
                if (!sidebarVisible) toggleSidebar();
              }}
              className={cn(
                'flex items-center justify-end px-3 cursor-pointer hover:text-content-primary transition-colors mb-8 w-full',
                activeTab === 'sources'
                  ? 'border-r-2 border-border-strong'
                  : 'border-r border-border-subtle',
              )}
            >
              <span
                className={cn(
                  'py-2 text-right',
                  activeTab === 'sources'
                    ? 'font-medium text-content-primary'
                    : 'font-medium text-content-muted',
                )}
              >
                Sources
              </span>
            </div>
            <div
              onClick={() => {
                setActiveTab('artifacts');
                if (!sidebarVisible) toggleSidebar();
              }}
              className={cn(
                'flex items-center justify-end px-3 cursor-pointer hover:text-content-primary transition-colors w-full',
                activeTab === 'artifacts'
                  ? 'border-r-2 border-border-strong'
                  : 'border-r border-border-subtle',
              )}
            >
              <span
                className={cn(
                  'py-2 text-right',
                  activeTab === 'artifacts'
                    ? 'font-medium text-content-primary'
                    : 'font-medium text-content-muted',
                )}
              >
                Artifacts
              </span>
            </div>
          </div>
        )}

        {isExpanded && (
          <div className="overflow-y-auto flex-1 p-3">
            {activeTab === 'sources' &&
              safeSidebarItems.map((doc, index) => {
                return (
                  <DocumentCard
                    key={
                      doc.document_id
                        ? `${doc.document_id}-${index}`
                        : `doc-${index}`
                    }
                    document={doc}
                    isNew={false}
                    summary={doc.summary}
                  />
                );
              })}
            {activeTab === 'artifacts' && (
              <div className="p-4 text-center text-content-tertiary">
                No artifacts available
              </div>
            )}
          </div>
        )}
      </div>
    </>
  );
});
