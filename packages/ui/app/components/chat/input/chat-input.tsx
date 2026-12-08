'use client';

import React, {
  useState,
  useRef,
  useCallback,
  useMemo,
} from 'react';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { IconButton } from '@/components/ui/icon-button';
import { Textarea } from '@/components/ui/textarea';
import { ArrowUp, Loader2, Square, Globe, Clock, X } from 'lucide-react';
import { useUserProfile } from '@/hooks/use-user-profile';
import { useFangorn } from '@fangorn/react';
import { getColumns } from '@fangorn/core';
import { cn } from '@/lib/utils';
import { useRenderingPreferences } from '@/components/rendering/rendering-context';
import { useIsChatStreaming } from '@/lib/store/message/selectors';
import { toast } from '@/components/ui/use-toast';
import { useQueuedSubmission } from '@/hooks/use-queued-message';
import type { MessagePart } from '@/lib/types';
import { useViewportStore } from '@/lib/store/viewport-slice';
import { unionMapDatasetIds } from '@/lib/store/map-state';
import { useCapabilityStore } from '@/lib/store/capability-slice';
import { useWorkspaceObjectsByIds } from '@/hooks/use-workspace-objects';

interface ChatInputProps {
  chatId?: string;
  onChatChange?: (newChatId: string) => void;
}

function WorkspaceObjectChips() {
  // Chips reflect the union of dataset IDs bound to any map viewport.
  //
  // Resolved by id, not by scanning the workspace: this component is mounted
  // for the whole session (chat is the default viewport), so subscribing it to
  // a whole-workspace query kept an unbounded fetch alive from workspace entry
  // — to render at most a few chips, and usually none at all.
  const layout = useViewportStore((s) => s.layout);
  const visibleIds = useMemo(() => unionMapDatasetIds(layout), [layout]);
  const caps = useCapabilityStore((s) => s.capabilities);
  const objects = useWorkspaceObjectsByIds(visibleIds);

  if (objects.length === 0) return null;

  return (
    <div className="flex flex-wrap gap-1 mb-1 px-3">
      {objects.map((obj) => {
        const c = caps[obj.id];
        return (
          <span
            key={obj.id}
            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-muted text-[9px] text-content-secondary max-w-[140px]"
            title={`${obj.title ?? obj.id} (${getColumns(obj)?.length ?? 0} columns)`}
          >
            {c?.isSpatial && (
              <Globe className="h-[8px] w-[8px] text-primary-text shrink-0" />
            )}
            {c?.isTemporal && (
              <Clock className="h-[8px] w-[8px] text-amber-500 shrink-0" />
            )}
            <span className="truncate">
              {obj.title || obj.id}
            </span>
          </span>
        );
      })}
    </div>
  );
}

function ChatInputBase({ chatId, onChatChange }: ChatInputProps) {
  const client = useFangorn();
  const [userInput, setUserInput] = useState('');

  // Use message store — select only the actions we need to avoid
  // re-rendering on every state change (actions are stable references)
  const startMessageGeneration = useMessageStore((s) => s.startMessageGeneration);
  const interruptChatAction = useMessageStore((s) => s.interruptChat);
  const interruptStream = useCallback(
    () => interruptChatAction(chatId ?? ''),
    [interruptChatAction, chatId],
  );

  const isStreaming = useIsChatStreaming(chatId ?? '');

  // Store-owned queued submission: survives unmount/remount; released
  // by the followed execution's terminal response_end, not by this component.
  const {
    queued: queuedSubmission,
    enqueue: enqueueSubmission,
    beginEdit: beginQueuedEdit,
    dequeue: dequeueSubmission,
  } = useQueuedSubmission(chatId);

  const { userProfile } = useUserProfile();
  const userId = userProfile?.id;

  useRenderingPreferences();

  const hasMessages = !!chatId && chatId !== 'new';

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [isSending, setIsSending] = useState(false);
  // Synchronous double-submit guard. Set before any deferred work starts and
  // cleared when the send settles: a second Enter or click in the same tick
  // (before the draft clears, or before React re-renders isSending) sees it
  // and is dropped, so one submit sends one message and creates one chat.
  const sendInFlightRef = useRef(false);
  const [_isFocused, setIsFocused] = useState(false);

  const handleFocus = useCallback(() => setIsFocused(true), []);
  const handleBlur = useCallback(() => setIsFocused(false), []);

  const displayValue = userInput;

  /** Find the parent for a follow-up: last response along the active path. */
  const deriveParentId = useCallback((currentChatId: string): string | null => {
    const store = useMessageStore.getState();
    const currentPath = store.activeMessagePath[currentChatId] || [];
    const messages = store.messages;
    for (let i = currentPath.length - 1; i >= 0; i--) {
      const message = messages[currentPath[i]];
      if (message && message.kind === 'response') {
        return message.message_id;
      }
    }
    return null;
  }, []);

  const buildSubmissionParts = useCallback(
    (currentInput: string): MessagePart[] =>
      currentInput.trim()
        ? [
            {
              part_kind: 'text',
              content: currentInput.trim(),
            } as unknown as MessagePart,
          ]
        : [],
    [],
  );

  /**
   * Queue path: hand the built submission to the store. Rejection (already
   * queued) keeps the composer content so nothing is lost.
   */
  const queueSubmission = useCallback(
    async (currentChatId: string, currentInput: string) => {
      // Reject up-front (visible toast, composer untouched).
      const existing =
        useMessageStore.getState().queuedSubmissions?.[currentChatId];
      if (existing && (existing.status === 'queued' || existing.status === 'sending')) {
        toast({
          title: 'A message is already queued',
          description:
            'Only one follow-up can be queued per chat. Edit or cancel the queued message first.',
          variant: 'destructive',
        });
        return;
      }

      const parts = buildSubmissionParts(currentInput);
      if (parts.length === 0) return;
      const accepted = enqueueSubmission(
        parts,
        deriveParentId(currentChatId),
        client,
      );
      if (accepted) {
        setUserInput('');
      }
    },
    [buildSubmissionParts, enqueueSubmission, deriveParentId, client],
  );

  /**
   * Send path. The caller must have claimed sendInFlightRef; this releases
   * it once the send settles, on every exit path.
   */
  const sendMessage = useCallback(
    async (currentInput: string) => {
      setIsSending(true);
      let currentChatId = chatId;

      try {
        if (!currentChatId || currentChatId === 'new') {
          // Match backend _MAX_TITLE_LEN in entmoot/application/persistence.py
          const TITLE_PREVIEW_MAX = 50;
          const trimmed = currentInput.trim();
          const titlePreview =
            trimmed.length > TITLE_PREVIEW_MAX
              ? trimmed.substring(0, TITLE_PREVIEW_MAX) + '...'
              : trimmed || 'New Chat';

          if (!userId) {
            console.error('No user ID available for creating chat');
            setIsSending(false);
            return;
          }

          if (typeof window !== 'undefined') {
            const chat = await useMessageStore
              .getState()
              .createChat(client, titlePreview, userId);
            currentChatId = chat.chat_id;
            // Notify parent viewport of new chat ID immediately so the
            // viewport switches and renders the user message as it streams.
            onChatChange?.(currentChatId);
          } else {
            console.error('Cannot create chat during server-side rendering');
            setIsSending(false);
            return;
          }
        }

        if (!currentChatId) {
          setIsSending(false);
          return;
        }

        const parentId = deriveParentId(currentChatId);

        // Stay on current page -- chat is managed within the workspace viewport

        const parts = buildSubmissionParts(currentInput);

        if (parts.length > 0 && currentChatId) {
          const savedInput = currentInput;
          setUserInput('');
          // An 'editing' queued item's parts live in the composer — this
          // submission consumes them, so drop the stale store copy.
          const editing =
            useMessageStore.getState().queuedSubmissions?.[currentChatId];
          if (editing?.status === 'editing') {
            dequeueSubmission();
          }
          try {
            await startMessageGeneration(client, currentChatId, parts, parentId);
          } catch (genError) {
            setUserInput(savedInput);
            throw genError;
          }
        }
      } catch (error) {
        console.error('Failed to send message:', error);
      } finally {
        sendInFlightRef.current = false;
        setIsSending(false);
      }
    },
    [
      chatId,
      userId,
      setUserInput,
      setIsSending,
      startMessageGeneration,
      buildSubmissionParts,
      deriveParentId,
      dequeueSubmission,
      onChatChange,
      client,
    ],
  );

  /** Claims the in-flight guard; false when a send is already running. */
  const claimSend = useCallback((): boolean => {
    if (sendInFlightRef.current) return false;
    sendInFlightRef.current = true;
    return true;
  }, []);

  const handleSubmit = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();

      const currentInput = userInput;

      if (!currentInput.trim()) return;

      // Queue the message if this chat is streaming — the followed
      // execution's terminal event releases it.
      if (isStreaming && chatId && chatId !== 'new') {
        await queueSubmission(chatId, currentInput);
        return;
      }

      if (typeof window === 'undefined') {
        console.debug('Cannot submit during server-side rendering');
        return;
      }

      if (!claimSend()) return;
      await sendMessage(currentInput);
    },
    [userInput, isStreaming, chatId, queueSubmission, claimSend, sendMessage],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape' && isStreaming) {
        e.preventDefault();
        interruptStream();
        return;
      }

      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();

        if (!userInput.trim()) return;

        if (isStreaming) {
          // Same queue path as form submit.
          void handleSubmit({ preventDefault: () => {} } as React.FormEvent);
          return;
        }

        // Claim before deferring: a second Enter in this tick must not
        // schedule a second send.
        if (!claimSend()) return;
        setIsSending(true);

        const currentInput = userInput;
        setTimeout(() => {
          void sendMessage(currentInput);
        }, 0);
      }
    },
    [
      handleSubmit,
      isStreaming,
      interruptStream,
      userInput,
      claimSend,
      sendMessage,
    ],
  );

  return (
    <div className="w-full mt-auto">
      <div className="flex flex-col w-full">

        <WorkspaceObjectChips />

        <form onSubmit={handleSubmit} className="w-full transition-all">

          {/* Fangorn input bar -- .pen spec: h=44, bg=surface-1, border-t surface-3 */}
          <div className="flex items-center min-h-[44px] px-3 py-2 gap-2 bg-card border-t border-border">

            {/* Input field -- .pen: h=28, cr=3, bg=surface-2, 11px */}
            <Textarea
              ref={textareaRef}
              autoFocus
              value={displayValue}
              onChange={(e) => {
                setUserInput(e.target.value);
                // Auto-resize textarea up to max-height
                e.target.style.height = '0';
                e.target.style.height = `${Math.min(e.target.scrollHeight, 48)}px`;
              }}
              onKeyDown={handleKeyDown}
              onFocus={handleFocus}
              onBlur={handleBlur}
              placeholder={
                hasMessages
                  ? 'Ask a follow up...'
                  : 'Ask about the briefing...'
              }
              className="flex-1 min-h-[16px] max-h-[48px] resize-none rounded-[3px] bg-secondary border border-control shadow-none focus:ring-0 focus-visible:ring-0 text-[11px] leading-[16px] px-2 py-[6px] overflow-y-auto"
              rows={1}
            />

            {isStreaming && (
              <IconButton
                type="button"
                variant="custom"
                size="sm"
                onClick={() => interruptStream()}
                className="h-[28px] w-[28px] rounded-[3px] bg-secondary hover:bg-muted text-content-tertiary hover:text-foreground transition-colors"
                label="Stop generating"
              >
                <Square className="h-[10px] w-[10px]" />
              </IconButton>
            )}

            <IconButton
              type="submit"
              variant="custom"
              size="sm"
              disabled={
                !userInput.trim() && !queuedSubmission
              }
              className="h-[28px] w-[28px] rounded-[3px] bg-primary hover:bg-accent-hover text-primary-foreground disabled:opacity-30"
              label={isStreaming ? 'Queue message' : 'Send message'}
            >
              {isSending ? (
                <Loader2 className="h-[12px] w-[12px] animate-spin" />
              ) : (
                <ArrowUp className="h-[12px] w-[12px]" />
              )}
            </IconButton>

            {/* Queued submission badge: click restores the text to
                the composer for editing (editing never auto-sends); the X
                explicitly dequeues. Hidden while 'editing' — the parts are
                already back in the composer. */}
            {queuedSubmission && queuedSubmission.status !== 'editing' && (
              <div
                className={cn(
                  'flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium',
                  queuedSubmission.status === 'failed'
                    ? 'bg-destructive/10 text-destructive-text'
                    : 'bg-primary/10 text-primary-text',
                )}
              >
                <button
                  type="button"
                  className="flex items-center gap-1 cursor-pointer disabled:cursor-default"
                  disabled={queuedSubmission.status === 'sending'}
                  onClick={() => {
                    const item = beginQueuedEdit();
                    if (!item) return;
                    setUserInput(
                      item.parts
                        .filter((p) => p.part_kind === 'text')
                        .map((p) => p.content)
                        .join('\n'),
                    );
                    // The item stays in the store as 'editing' (release
                    // guards skip it — editing never auto-sends) and is
                    // consumed by the next submission or explicit cancel.
                  }}
                  title={
                    queuedSubmission.status === 'failed'
                      ? 'Send failed — click to edit and retry'
                      : 'Click to edit queued message'
                  }
                >
                  {queuedSubmission.status !== 'failed' && (
                    <Loader2 className="h-[8px] w-[8px] animate-spin" />
                  )}
                  {queuedSubmission.status === 'failed'
                    ? 'Failed'
                    : queuedSubmission.status === 'sending'
                      ? 'Sending'
                      : 'Queued'}
                </button>
                {queuedSubmission.status !== 'sending' && (
                  <button
                    type="button"
                    onClick={() => dequeueSubmission()}
                    title="Cancel queued message"
                    aria-label="Cancel queued message"
                    className="hover:opacity-70"
                  >
                    <X className="h-[8px] w-[8px]" />
                  </button>
                )}
              </div>
            )}

          </div>
        </form>
      </div>

    </div>
  );
}

export const ChatInput = ChatInputBase;
