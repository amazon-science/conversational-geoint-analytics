/**
 * Efficient selectors for accessing message store state with minimal re-renders.
 * These selectors help components subscribe to exactly the data they need.
 */

import React from 'react';
import { useMessageStore } from './message-slice';
import { useShallow } from 'zustand/shallow';
import { StreamingEventType } from '@/lib/services/streaming-types';

// Fixed empty arrays and objects for stable references
const EMPTY_ARRAY: any[] = [];
const EMPTY_OBJECT = {};
const EMPTY_TIMELINE = {
  events: EMPTY_ARRAY,
  eventsByType: EMPTY_OBJECT,
  latestEventByType: EMPTY_OBJECT,
};

export const useMessageEvents = (messageId: string) =>
  useMessageStore(
    useShallow(
      (state: any) => state.eventTimeline[messageId] || EMPTY_TIMELINE,
    ),
  );

export const useMessageEventsByType = (
  messageId: string,
  eventType: StreamingEventType,
) =>
  useMessageStore(
    useShallow((state: any) => {
      const timeline = state.eventTimeline[messageId];
      if (!timeline) return EMPTY_ARRAY;
      return timeline.eventsByType[eventType] || EMPTY_ARRAY;
    }),
  );

export const useMessageContent = (messageId: string) =>
  useMessageStore((state: any) => {
    const message = state.messages[messageId];
    return (
      message?.parts?.find((p: any) => p.part_kind === 'text')?.content || ''
    );
  });

export const useChatDocuments = (chatId: string) =>
  useMessageStore(
    // Use a stable reference selector that doesn't recreate arrays
    useShallow((state: any) => state.chatDocuments?.[chatId] || EMPTY_ARRAY),
  );

export const useChatCitations = (chatId: string) =>
  useMessageStore(
    useShallow((state: any) => state.chatCitations?.[chatId] || EMPTY_ARRAY),
  );

export const useChatMessages = (chatId: string) =>
  useMessageStore(
    useShallow((state: any) => {
      const messagePath = state.activeMessagePath[chatId] || [];
      return messagePath.map((id: any) => state.messages[id]).filter(Boolean);
    }),
  );

/**
 * Boolean check: is this specific chat currently streaming?
 * Uses per-chat activeGenerationChats — no dependency on global isStreaming.
 */
function isChatStreamingSelector(state: any, chatId: string): boolean {
  const genChats = state.activeGenerationChats;
  if (!genChats) return false;
  for (const responseId of Object.keys(genChats)) {
    if (genChats[responseId] === chatId) return true;
  }
  return false;
}

/**
 * Returns the response_id currently streaming in this chat, or null.
 */
function streamingMessageIdForChatSelector(
  state: any,
  chatId: string,
): string | null {
  const genChats = state.activeGenerationChats;
  if (!genChats) return null;
  for (const responseId of Object.keys(genChats)) {
    if (genChats[responseId] === chatId) return responseId;
  }
  return null;
}

/**
 * Get whether a specific chat is streaming (boolean).
 * Preferred over useChatStreamingStatus when streamingMessageId is not needed.
 */
export const useIsChatStreaming = (chatId: string) =>
  useMessageStore(
    React.useCallback(
      (state: any) => isChatStreamingSelector(state, chatId),
      [chatId],
    ),
  );

export const useStreamingMessageId = (chatId: string) =>
  useMessageStore(
    React.useCallback(
      (state: any) => streamingMessageIdForChatSelector(state, chatId),
      [chatId],
    ),
  );

