'use client';

import React, { useRef } from 'react';
import { cn } from '@/lib/utils';
import { ChatHeader } from '@/components/chat/chat-header';
import { ChatInput } from '@/components/chat/input/chat-input';
import { UserMessage, AssistantMessage } from '@/components/chat/message';
import { DocumentSidebar } from '@/components/chat/document-sidebar';
import {
  useChatDocuments,
  useIsChatStreaming,
  useStreamingMessageId,
} from '@/lib/store/message/selectors';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useFangorn } from '@fangorn/react';
import { useAutoScroll } from '@/hooks/use-auto-scroll';
import { useChatMessages } from '@/hooks/use-chat-messages';
import { useChatInputHeight } from '@/hooks/use-chat-input-height';
import { Message } from '@/lib/types';

export function Chat({
  chatId,
  onChatChange,
}: {
  chatId?: string;
  onChatChange?: (newChatId: string) => void;
}) {
  const client = useFangorn();
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const chatInputRef = useRef<HTMLDivElement>(null);

  const {
    messages,
    activeMessagePath,
    fetchMessages,
    checkAndResumeActiveGenerations,
  } = useMessageStore();

  useChatMessages(client, chatId, fetchMessages, checkAndResumeActiveGenerations);

  // If no chatId provided, use the most recent chat with messages
  let effectiveChatId = chatId;
  if (!effectiveChatId) {
    const chatIds = Object.keys(activeMessagePath).filter(
      (id) => activeMessagePath[id].length > 0,
    );
    if (chatIds.length > 0) {
      effectiveChatId = chatIds.reduce((latestChatId, currentChatId) => {
        const currentPath = activeMessagePath[currentChatId] || [];
        const latestPath = activeMessagePath[latestChatId] || [];

        if (currentPath.length === 0) return latestChatId;
        if (latestPath.length === 0) return currentChatId;

        const currentLastMessage =
          messages[currentPath[currentPath.length - 1]];
        const latestLastMessage = messages[latestPath[latestPath.length - 1]];

        if (!currentLastMessage) return latestChatId;
        if (!latestLastMessage) return currentChatId;

        return new Date(currentLastMessage.timestamp) >
          new Date(latestLastMessage.timestamp)
          ? currentChatId
          : latestChatId;
      });
    }
  }

  const rawPath = effectiveChatId
    ? activeMessagePath[effectiveChatId] || []
    : [];
  // Deduplicate path to prevent double rendering
  const currentPath = [...new Set(rawPath)];
  const hasMessages = currentPath.length > 0;

  // Per-chat streaming state (independent of other viewports)
  const isStreaming = useIsChatStreaming(effectiveChatId || '');
  const currentStreamingId = useStreamingMessageId(effectiveChatId || '');

  useAutoScroll({
    scrollContainerRef,
    messagesEndRef,
    isStreaming,
    currentStreamingId,
    messages,
    activeMessagePath,
    chatId,
  });

  const chatInputHeight = useChatInputHeight(chatInputRef);

  const activePathMessages = currentPath
    .filter((messageId: string) => messages[messageId])
    .map((messageId: string) => messages[messageId]);

  const documents = useChatDocuments(effectiveChatId || '');

  return (
    <div className="flex h-full flex-col relative">
      <ChatHeader />

      <div className="flex flex-1 overflow-hidden">
        {/* `min-w-0` is load-bearing: without it this column cannot shrink
            below its min-content width, so one non-wrapping descendant stretches
            it past the viewport and the row above clips every message. */}
        <div className="flex-1 flex flex-col min-h-0 min-w-0">
          <div
            ref={scrollContainerRef}
            className={cn(
              'flex-1 overflow-y-auto p-4',
              !hasMessages && 'flex flex-col justify-end',
            )}
          >
            <div className="flex flex-col items-center w-full">
              {!hasMessages && <div className="flex-1" />}

              <div
                className={cn(
                  'flex flex-col gap-4 relative',
                  'transition-all duration-300',
                  'w-full',
                )}
                style={{ marginBottom: `${chatInputHeight}px` }}
                key={currentPath.join('-')}
              >
                {activePathMessages.map((message: Message) => {
                  if (!message) return null;

                  const isCurrentlyStreaming =
                    currentStreamingId === message.message_id;

                  return (
                    <React.Fragment key={message.message_id}>
                      {message.kind === 'request' ? (
                        <UserMessage
                          messageId={message.message_id}
                          getMessageSiblings={
                            useMessageStore.getState().getMessageSiblings
                          }
                        />
                      ) : (
                        <AssistantMessage
                          messageId={message.message_id}
                          isStreaming={isCurrentlyStreaming}
                          getMessageSiblings={
                            useMessageStore.getState().getMessageSiblings
                          }
                        />
                      )}
                    </React.Fragment>
                  );
                })}

                <div ref={messagesEndRef} className="h-8" />
              </div>

              {!hasMessages && <div className="flex-1" />}
            </div>
          </div>

          <div
            ref={chatInputRef}
            className="w-full"
          >
            <ChatInput chatId={effectiveChatId} onChatChange={onChatChange} />
          </div>
        </div>

        <DocumentSidebar chatId={effectiveChatId} documents={documents} />
      </div>
    </div>
  );
}
