'use client';

import React, { useState } from 'react';
import {
  MetadataEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import { cn } from '@/lib/utils';
import { Info, ChevronDown, ChevronUp } from 'lucide-react';

export const MetadataEventRenderer: React.FC<
  Omit<EventRendererProps<MetadataEvent>, 'isInline'>
> = ({ event, className = '' }) => {
  const [isExpanded, setIsExpanded] = useState(false);

  // metadata is Record<string, unknown> on the event; narrow the fields we show.
  const metadata = event.metadata;
  const model =
    (metadata?.model as string | undefined) ||
    (metadata?.model_id as string | undefined) ||
    null;
  const usage = metadata?.usage as
    | {
        input_tokens?: number;
        output_tokens?: number;
        prompt_tokens?: number;
        completion_tokens?: number;
      }
    | undefined;
  const tokensIn = usage?.input_tokens ?? usage?.prompt_tokens ?? null;
  const tokensOut = usage?.output_tokens ?? usage?.completion_tokens ?? null;

  const hasPreview = model || tokensIn != null;

  return (
    <div
      className={cn(
        'rounded-lg border border-subtle bg-card',
        'hover:bg-surface-tertiary/50 transition-colors cursor-pointer',
        className,
      )}
      onClick={() => setIsExpanded(!isExpanded)}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Info className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
        <span className="text-xs font-medium text-content-primary">
          Metadata
        </span>
        <span className="flex-grow" />
        {isExpanded ? (
          <ChevronUp className="h-3.5 w-3.5 text-content-tertiary" />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 text-content-tertiary" />
        )}
      </div>

      <div className="px-3 pb-2.5">
        {!isExpanded && hasPreview && (
          <div className="rounded-md bg-surface-elevated border border-subtle px-3 py-2 font-mono text-xs text-content-secondary space-y-0.5">
            {model && <div>model: &quot;{model}&quot;</div>}
            {tokensIn != null && tokensOut != null && (
              <div>
                tokens: {tokensIn.toLocaleString()} in /{' '}
                {tokensOut.toLocaleString()} out
              </div>
            )}
          </div>
        )}

        {isExpanded && (
          <div className="rounded-md bg-surface-elevated border border-subtle px-3 py-2">
            <pre className="text-xs font-mono text-content-secondary whitespace-pre-wrap overflow-auto max-h-48">
              {JSON.stringify(event.metadata, null, 2)}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
};

export default MetadataEventRenderer;
