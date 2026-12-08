'use client';

import React from 'react';
import {
  ArtifactEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Gem } from 'lucide-react';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { handleUIAction } from '@/lib/store/ui-action-handler';

export const ArtifactEventRenderer: React.FC<
  Omit<EventRendererProps<ArtifactEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  const setActiveArtifactId = useChatUIStore(
    (state) => state.setActiveArtifactId,
  );

  const isPersisted = event.persisted ?? false;

  const preview = React.useMemo(() => {
    if (!event.content) return '';
    const lines = event.content.split('\n').filter(Boolean);
    return lines.slice(0, 2).join('\n');
  }, [event.content]);

  const handleClick = () => {
    setActiveArtifactId(event.artifact_id);
    handleUIAction({
      action: 'show_artifact',
      params: {
        artifact_id: event.artifact_id,
        split_if_needed: true,
      },
    });
  };

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        'hover:bg-surface-tertiary/50 transition-colors cursor-pointer',
        className,
      )}
      onClick={handleClick}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Gem className="h-3.5 w-3.5 text-warning-text flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Artifact
        </span>
      </div>

      <div className="px-3 pb-2.5">
        <div className="rounded-md bg-[#2C2A27] px-3 py-2">
          {event.title && (
            <p className="text-xs font-medium text-[#ECEAE7] mb-1">
              {event.title}
            </p>
          )}
          {isPersisted && !preview ? (
            <p className="text-xs text-[#9C9893] italic">
              Saved to workspace — click to view
            </p>
          ) : preview ? (
            <pre className="text-xs font-mono text-[#9C9893] truncate whitespace-pre-wrap">
              {preview}
            </pre>
          ) : null}
        </div>
      </div>
    </div>
  );
};

export default ArtifactEventRenderer;
