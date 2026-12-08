'use client';

import { useState } from 'react';
import {
  Copy,
  Check,
  Pencil,
  ChevronLeft,
  ChevronRight,
  RefreshCw,
  Info,
  Database,
  Server,
  Sparkles,
  Zap,
  Wrench,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useFangorn } from '@fangorn/react';
import { useMessageEventsByType } from '@/lib/store/message/selectors';
import { EventStream } from '@/components/chat/event-stream';
import { handleUIAction } from '@/lib/store/ui-action-handler';
import { useViewportStore } from '@/lib/store/viewport-slice';
import type { ResponseStartEvent, ResponseEndEvent } from '@/lib/services/streaming-types';


export interface MessageProps {
  messageId: string;
  getMessageSiblings: (messageId: string) => string[];
}

export interface AssistantMessageProps extends MessageProps {
  isStreaming?: boolean;
}

export function UserMessage({ messageId, getMessageSiblings }: MessageProps) {
  const client = useFangorn();
  const [copied, setCopied] = useState(false);
  const [isEditing, setIsEditing] = useState(false);

  const {
    editMessage,
    messageHasNextSibling,
    messageHasPreviousSibling,
    navigateMessageBranch,
  } = useMessageStore();

  const { messages } = useMessageStore();
  const message = messages[messageId];

  const textContent =
    message?.parts
      ?.filter((part: any) => part.part_kind === 'text')
      .map((part: any) => part.content)
      .join('') || '';

  const [editContent, setEditContent] = useState(textContent);



  const chatId = message?.chat_id || '';

  const hasNextSibling = messageHasNextSibling(messageId);
  const hasPreviousSibling = messageHasPreviousSibling(messageId);

  const copyToClipboard = async () => {
    if (!textContent) return;

    try {
      await navigator.clipboard.writeText(textContent || '');
      setCopied(true);

      setTimeout(() => {
        setCopied(false);
      }, 2000);
    } catch (err) {
      console.error('Failed to copy text: ', err);
    }
  };

  const startEditing = () => {
    setIsEditing(true);
    setEditContent(textContent);
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editContent.trim()) return;

    await editMessage(client, messageId, editContent);
    setIsEditing(false);
  };

  const handleKeyPress = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleEditSubmit(e as unknown as React.FormEvent);
    }
  };

  const navigateNext = () => {
    if (chatId && hasNextSibling) {
      navigateMessageBranch(chatId, messageId, 'next');
    }
  };

  const navigatePrevious = () => {
    if (chatId && hasPreviousSibling) {
      navigateMessageBranch(chatId, messageId, 'previous');
    }
  };

  if (isEditing) {
    return (
      <div
        className={cn('flex items-start gap-4 py-2 flex-row-reverse')}
        data-message-id={messageId}
      >
        <div className="flex-1 md:max-w-[720px] space-y-2">
          <form onSubmit={handleEditSubmit} className="w-full">
            <textarea
              value={editContent}
              aria-label="Edit message"
              onChange={(e) => setEditContent(e.target.value)}
              className="w-full p-2 border border-control rounded-lg mb-2 bg-background"
              rows={3}
              autoFocus
              onKeyDown={handleKeyPress}
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setIsEditing(false)}
                className="px-3 py-1 text-sm rounded-lg border"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="px-3 py-1 text-sm bg-primary text-primary-foreground rounded-lg"
              >
                Save
              </button>
            </div>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div
      className={cn('flex items-start gap-4 flex-row-reverse mt-4')}
      data-message-id={messageId}
    >
      {/* `min-w-0`: see the note in chat.tsx — without it one non-wrapping
          descendant stretches this message and the whole column with it. */}
      <div className="flex-1 min-w-0 space-y-2">
        <div className="group/user flex flex-col items-end ml-auto">
          <div className="inline-block max-w-[85%] rounded-lg bg-surface-accent text-content-primary">
            <div className="px-4 py-2.5 text-sm leading-relaxed">
              {textContent}
            </div>

            {message?.status === 'error' && (
              <div className="mt-2 text-sm text-error-text px-4 pb-2.5">
                Failed to process message. Please try again.
              </div>
            )}
          </div>

          <div className="flex items-center gap-1 pt-1 opacity-0 group-hover/user:opacity-100 group-focus-within/user:opacity-100 transition-opacity">
            <button
              onClick={startEditing}
              className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary transition-colors"
              title="Edit"
            >
              <Pencil className="h-3 w-3" />
            </button>
            <button
              onClick={copyToClipboard}
              className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary transition-colors"
              title="Copy"
            >
              {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
            </button>

            {(hasNextSibling || hasPreviousSibling) && (
              <div
                className="flex items-center gap-0.5 ml-1"
                data-testid="branch-nav"
              >
                <button
                  onClick={navigatePrevious}
                  disabled={!hasPreviousSibling}
                  aria-label="Previous branch"
                  data-testid="branch-prev"
                  className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary disabled:opacity-30 transition-colors"
                >
                  <ChevronLeft className="h-3 w-3" />
                </button>
                <span
                  className="text-xs font-medium text-content-tertiary min-w-[20px] text-center"
                  data-testid="branch-counter"
                >
                  {(() => {
                    const siblings = getMessageSiblings(messageId);
                    const currentIndex = siblings.indexOf(messageId);
                    return `${currentIndex + 1}/${siblings.length}`;
                  })()}
                </span>
                <button
                  onClick={navigateNext}
                  disabled={!hasNextSibling}
                  aria-label="Next branch"
                  data-testid="branch-next"
                  className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary disabled:opacity-30 transition-colors"
                >
                  <ChevronRight className="h-3 w-3" />
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// --- Response references (chip row linking a turn to its artifacts) --------

type ResponseReferenceKind =
  | 'capability'
  | 'mlflow_run'
  | 'endpoint'
  | 'dataset';

interface ResponseReference {
  kind: ResponseReferenceKind;
  label: string;
  ref: string;
}

const REFERENCE_ICON: Record<ResponseReferenceKind, typeof Database> = {
  capability: Sparkles,
  mlflow_run: Zap,
  dataset: Database,
  endpoint: Server,
};

/** Open the workspace surface a reference points at. */
function openReference(reference: ResponseReference): void {
  const { kind, ref } = reference;
  switch (kind) {
    case 'capability':
      handleUIAction({
        action: 'ensure_viewport',
        params: { viewport_type: 'capabilities' },
      });
      useViewportStore.getState().setViewportStateByType('capabilities', {
        viewMode: 'detail',
        selectedCapability: ref,
      });
      break;
    case 'mlflow_run':
      // ref is a run URL when absolute; otherwise treat it as a run id and
      // deep-link the in-app experiments viewport.
      if (/^https?:\/\//i.test(ref)) {
        window.open(ref, '_blank', 'noopener,noreferrer');
      } else {
        handleUIAction({
          action: 'ensure_viewport',
          params: { viewport_type: 'mlflow' },
        });
        useViewportStore
          .getState()
          .setViewportStateByType('mlflow', { runId: ref });
      }
      break;
    case 'dataset':
      handleUIAction({ action: 'open_dataset', params: { dataset_id: ref } });
      break;
    case 'endpoint':
      // Info-only chip: nothing to open.
      break;
  }
}

/**
 * Clickable chip row linking a completed turn to the artifacts it produced
 * (capabilities, experiment runs, datasets) plus info-only endpoint chips.
 * Renders nothing when there are no references.
 */
function ReferenceChips({ references }: { references: ResponseReference[] }) {
  if (!references.length) return null;
  return (
    <div
      className="flex flex-wrap items-center gap-1.5"
      data-testid="reference-chips"
    >
      {references.map((reference, index) => {
        const Icon = REFERENCE_ICON[reference.kind] ?? Sparkles;
        const clickable = reference.kind !== 'endpoint';
        const chipClass =
          'inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded font-medium max-w-full';
        const content = (
          <>
            <Icon className="h-3 w-3 shrink-0" />
            <span className="truncate">{reference.label}</span>
          </>
        );
        if (!clickable) {
          return (
            <span
              key={`${reference.kind}-${reference.ref}-${index}`}
              className={cn(chipClass, 'bg-muted text-content-tertiary')}
              title={reference.ref}
            >
              {content}
            </span>
          );
        }
        return (
          <button
            key={`${reference.kind}-${reference.ref}-${index}`}
            type="button"
            onClick={() => openReference(reference)}
            className={cn(
              chipClass,
              'bg-accent/10 text-primary-text hover:bg-accent/20 transition-colors',
            )}
            title={reference.ref}
          >
            {content}
          </button>
        );
      })}
    </div>
  );
}

// --- Call log ("what ran") disclosure --------------------------------------

interface CallLogEntry {
  id?: string;
  tool_name?: string;
  arguments?: Record<string, unknown>;
  result?: unknown;
  is_error?: boolean;
  duration_ms?: number;
}

const CALL_LOG_PREVIEW_MAX = 140;

function previewValue(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  const trimmed = text.trim();
  if (!trimmed) return null;
  return trimmed.length > CALL_LOG_PREVIEW_MAX
    ? `${trimmed.slice(0, CALL_LOG_PREVIEW_MAX)}…`
    : trimmed;
}

/**
 * Collapsible "what ran" disclosure listing the nested SDK tool calls a turn
 * made (metadata.call_log). Collapsed by default; renders nothing when empty.
 */
function CallLogDisclosure({ entries }: { entries: CallLogEntry[] }) {
  const [open, setOpen] = useState(false);
  if (!entries.length) return null;
  return (
    <div
      className="rounded-md border border-subtle bg-surface-secondary"
      data-testid="call-log"
    >
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-[11px] text-content-tertiary hover:text-content-secondary transition-colors"
      >
        <ChevronRight
          className={cn('h-3 w-3 transition-transform', open && 'rotate-90')}
        />
        <Wrench className="h-3 w-3" />
        <span className="font-medium">What ran</span>
        <span className="text-content-muted">({entries.length})</span>
      </button>
      {open && (
        <ul className="px-2.5 pb-2 space-y-1.5">
          {entries.map((entry, index) => {
            const args = previewValue(entry.arguments);
            const result = previewValue(entry.result);
            return (
              <li
                key={entry.id ?? index}
                className="text-[11px] font-mono text-content-tertiary"
              >
                <div className="flex items-center gap-1.5">
                  <span
                    className={cn(
                      'font-medium break-all',
                      entry.is_error ? 'text-error-text' : 'text-content-secondary',
                    )}
                  >
                    {entry.tool_name || 'tool'}
                  </span>
                  {typeof entry.duration_ms === 'number' &&
                    entry.duration_ms > 0 && (
                      <span className="text-content-muted">
                        {entry.duration_ms}ms
                      </span>
                    )}
                </div>
                {args && (
                  <div className="truncate text-content-muted">{args}</div>
                )}
                {result && (
                  <div className="truncate text-content-muted">→ {result}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function AssistantMessage({
  messageId,
  isStreaming,
  getMessageSiblings,
}: AssistantMessageProps) {
  const client = useFangorn();
  const [copied, setCopied] = useState(false);
  const [showInfo, setShowInfo] = useState(false);

  const {
    regenerateMessage,
    getEventTimeline,
    messageHasNextSibling,
    messageHasPreviousSibling,
    navigateMessageBranch,
  } = useMessageStore();
  const { messages } = useMessageStore();
  // Regenerate click guard: disabled while a regenerate submission is in
  // flight so rapid repeated clicks start exactly one regeneration.
  const pendingRegenerateRequestId = useMessageStore(
    (state) => state.pendingRegenerateRequestId,
  );

  // Pull response_start and response_end for the info disclosure
  const responseStartEvents = useMessageEventsByType(messageId, 'response_start') as ResponseStartEvent[];
  const responseEndEvents = useMessageEventsByType(messageId, 'response_end') as ResponseEndEvent[];
  const responseStart = responseStartEvents[0] ?? null;
  const responseEnd = responseEndEvents[0] ?? null;
  // metadata is Record<string, unknown> on the event; narrow the fields we show.
  const metadata = responseEnd?.metadata;
  const usage = metadata?.usage as
    | { input_tokens?: number; output_tokens?: number }
    | undefined;
  const durationMs = metadata?.duration_ms;
  // Terminal metadata bags (untyped) — surface references and the call log.
  const references: ResponseReference[] = Array.isArray(metadata?.references)
    ? (metadata!.references as ResponseReference[])
    : [];
  const callLog: CallLogEntry[] = Array.isArray(metadata?.call_log)
    ? (metadata!.call_log as CallLogEntry[])
    : [];
  const message = messages[messageId];

  // Regeneration reuses the request and creates sibling RESPONSES under it, so
  // the counter/arrows are keyed off this response's siblings (same parent
  // request) and rendered here.
  const chatId = message?.chat_id || '';
  const hasNextSibling = messageHasNextSibling(messageId);
  const hasPreviousSibling = messageHasPreviousSibling(messageId);

  const navigateNext = () => {
    if (chatId && hasNextSibling) {
      navigateMessageBranch(chatId, messageId, 'next');
    }
  };

  const navigatePrevious = () => {
    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
    if (chatId && hasPreviousSibling) {
      navigateMessageBranch(chatId, messageId, 'previous');
    }
  };

  const _timeline = getEventTimeline(messageId);

  const messageParts = message?.parts || [];

  // Extract text content for copy functionality and fallback display
  const textContent =
    messageParts
      ?.filter(
        (part: any) =>
          part.part_kind === 'text' ||
          part.part_kind === 'error' ||
          part.part_kind === 'tool-call' ||
          part.part_kind === 'tool-return' ||
          part.part_kind === 'citation' ||
          part.part_kind === 'reasoning',
      )
      .map((part: any) => {
        if (part.part_kind === 'error') {
          return part.error_message || part.content || '';
        } else if (part.part_kind === 'tool-call') {
          return `Tool: ${part.tool_name || 'Unknown'}\nArguments: ${JSON.stringify(part.tool_args || {}, null, 2)}`;
        } else if (part.part_kind === 'tool-return') {
          return `Result: ${JSON.stringify(part.result || {}, null, 2)}`;
        } else if (part.part_kind === 'citation') {
          return part.text || part.content || '';
        }
        return part.content || '';
      })
      .join('\n\n') || '';

  if (!textContent) {
    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
    console.log(`AssistantMessage ${messageId} has empty content:`, {
      messageId,
      messageStatus: message?.status,
      messageEventType: message?.eventType,
      hasEventData: !!message?.eventData,
      messageObject: message,
    });
  }

  // Default to 'content' for backward compatibility
  let rendererType = message?.eventType || 'content';

  if (message?.status === 'error') {
    rendererType = 'error';
  }

  if (message?.status === 'error' || rendererType === 'error') {
    console.log('Detected error message:', {
      messageId,
      status: message?.status,
      rendererType,
      eventData: message?.eventData,
      messageObject: message,
    });
  }

  const copyToClipboard = async () => {
    if (!textContent) return;

    try {
      await navigator.clipboard.writeText(textContent || '');
      setCopied(true);

      setTimeout(() => {
        setCopied(false);
      }, 2000);
    } catch (err) {
      console.error('Failed to copy text: ', err);
    }
  };

  const handleRegenerate = async () => {
    try {
      await regenerateMessage(client, messageId);
    } catch (error) {
      console.error('Regeneration failed:', error);
    }
  };

  return (
    <div className={cn('flex items-start gap-4')} data-message-id={messageId}>
      {/* `min-w-0`: see the note in chat.tsx — without it one non-wrapping
          descendant stretches this message and the whole column with it. */}
      <div className="flex-1 min-w-0 space-y-2">
        <div className="font-sans text-[11px] font-semibold tracking-[1.5px] text-content-tertiary uppercase">
          Fangorn
        </div>

        <div data-message-content={messageId}>
          <EventStream
            messageId={messageId}
            isStreaming={isStreaming}
            hide={['metadata', 'response_start', 'response_end', 'note']}
            className="w-full"
          />
        </div>

        {!isStreaming && (
          <div className="space-y-1.5">
            <ReferenceChips references={references} />
            <div className="flex items-center gap-1">
              {(responseStart || responseEnd) && (
                <button
                  onClick={() => setShowInfo(!showInfo)}
                  className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary transition-colors"
                  title="Response info"
                >
                  <Info className="h-3 w-3" />
                </button>
              )}
              <button
                onClick={copyToClipboard}
                className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary transition-colors"
                title="Copy"
              >
                {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
              </button>
              <button
                onClick={handleRegenerate}
                aria-label="Resubmit"
                data-testid="regenerate"
                disabled={!!pendingRegenerateRequestId}
                className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary transition-colors disabled:opacity-50 disabled:pointer-events-none"
                title="Resubmit"
              >
                <RefreshCw className="h-3 w-3" />
              </button>

              {(hasNextSibling || hasPreviousSibling) && (
                <div
                  className="flex items-center gap-0.5 ml-1"
                  data-testid="branch-nav"
                >
                  <button
                    onClick={navigatePrevious}
                    disabled={!hasPreviousSibling}
                    aria-label="Previous branch"
                    data-testid="branch-prev"
                    className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary disabled:opacity-30 transition-colors"
                  >
                    <ChevronLeft className="h-3 w-3" />
                  </button>
                  <span
                    className="text-xs font-medium text-content-tertiary min-w-[20px] text-center"
                    data-testid="branch-counter"
                  >
                    {(() => {
                      const siblings = getMessageSiblings(messageId);
                      const currentIndex = siblings.indexOf(messageId);
                      return `${currentIndex + 1}/${siblings.length}`;
                    })()}
                  </span>
                  <button
                    onClick={navigateNext}
                    disabled={!hasNextSibling}
                    aria-label="Next branch"
                    data-testid="branch-next"
                    className="inline-flex items-center justify-center h-6 w-6 rounded-lg bg-chrome text-content-tertiary hover:text-content-secondary disabled:opacity-30 transition-colors"
                  >
                    <ChevronRight className="h-3 w-3" />
                  </button>
                </div>
              )}
            </div>

            {showInfo && (responseStart || responseEnd) && (
              <div className="rounded-md bg-surface-secondary border border-subtle px-3 py-2 text-xs font-mono text-content-tertiary space-y-0.5">
                {responseStart?.model_id && (
                  <div>model: {responseStart.model_id}</div>
                )}
                {responseEnd?.status && (
                  <div>status: {responseEnd.status}</div>
                )}
                {usage && (
                  <div>
                    tokens: {usage.input_tokens?.toLocaleString() ?? '?'} in /{' '}
                    {usage.output_tokens?.toLocaleString() ?? '?'} out
                  </div>
                )}
                {typeof durationMs === 'number' && (
                  <div>duration: {durationMs}ms</div>
                )}
              </div>
            )}

            <CallLogDisclosure entries={callLog} />
          </div>
        )}
      </div>
    </div>
  );
}
