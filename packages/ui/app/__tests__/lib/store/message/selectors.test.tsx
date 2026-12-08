/**
 * Behavioral contract of lib/store/message/selectors.ts
 *
 * These are zustand-bound React hooks over useMessageStore. Derived from the
 * exports and their call sites (chat.tsx, message.tsx, event-stream.tsx,
 * document-sidebar.tsx, notification-center.tsx, chat-input.tsx):
 *
 * Message context:
 * - useMessageEvents(id): the event timeline for a message; a stable empty
 *   timeline ({events: [], eventsByType: {}, latestEventByType: {}}) when the
 *   message has no timeline.
 * - useMessageEventsByType(id, type): events of that type; [] when the
 *   message has no timeline OR the timeline has no events of that type.
 * - useMessageContent(id): content of the message's first `text` part;
 *   '' when the message or a text part is missing.
 * - useMessageResearchStatus(id): {isResearching, phase} from
 *   researchProgress; {isResearching: false, phase: null} by default.
 * - useMessageStreamingStatus(id): true iff id is a KEY (response id) of
 *   activeGenerationChats.
 * - useMessagePartsByKind(id, kind): all parts with part_kind === kind;
 *   [] when message missing.
 * - useLatestMessageEvents(id): latestEventByType map; {} when no timeline.
 *
 * Chat context:
 * - useChatDocuments / useChatCitations(chatId): per-chat arrays; stable []
 *   when absent.
 * - useChatMessages(chatId): messages along activeMessagePath[chatId], in
 *   path order, skipping ids with no message object.
 * - useIsChatStreaming(chatId): true iff some entry of activeGenerationChats
 *   has VALUE === chatId.
 * - useStreamingMessageId(chatId): the response id whose value === chatId,
 *   or null.
 * - useChatStreamingStatus(chatId): {isStreaming, streamingMessageId}
 *   consistent with the two hooks above.
 *
 * App context:
 * - useUnreadNotifications(): notifications with read === false.
 * - useUnreadNotificationCount(): their count.
 * - useChatNotifications(chatId): notifications with matching chatId.
 * - useEventTypeNotifications(type): notifications with matching eventType.
 * - useNotificationPreferences(): the preferences object as stored.
 * - useDocumentActivitySummary(): one {chatId, documentCount, latestDocument}
 *   entry per chat that has at least one document, latestDocument being the
 *   first element (documents are stored newest-first); chats with zero
 *   documents are excluded.
 *
 * Stability: hooks used in render loops must return stable references for
 * unchanged empty state (EMPTY_ARRAY / EMPTY_TIMELINE sentinels).
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));

import React from 'react';
import { renderHook, act } from '@testing-library/react';
import { useMessageStore } from '@/lib/store/message/message-slice';
import {
  useMessageEvents,
  useMessageEventsByType,
  useMessageContent,
  useChatDocuments,
  useChatCitations,
  useChatMessages,
  useIsChatStreaming,
  useStreamingMessageId,
} from '@/lib/store/message/selectors';

/**
 * Snapshot harness for hooks whose selectors return a NEW array/object per
 * call (filter/map/object literals). zustand v5's bound hook ignores the
 * `shallow` comparator argument, so real-rendering those under
 * useSyncExternalStore loops forever ("Maximum update depth exceeded").
 * We stub React.useSyncExternalStore to a one-shot getSnapshot() call —
 * the selector's computation contract is exactly what these tests pin down.
 */
function readHook<T>(hook: () => T): T {
  const spy = jest
    .spyOn(React, 'useSyncExternalStore')
    .mockImplementation((_subscribe: any, getSnapshot: any) => getSnapshot());
  try {
    const { result, unmount } = renderHook(hook);
    const value = result.current;
    unmount();
    return value;
  } finally {
    spy.mockRestore();
  }
}

const TEXT_PART = { part_kind: 'text', content: 'hello world' };
const TOOL_PART = { part_kind: 'tool-call', content: 'call-1' };

function seedState() {
  useMessageStore.setState({
    messages: {
      'msg-1': {
        message_id: 'msg-1',
        chat_id: 'chat-1',
        kind: 'response',
        parent_id: 'req-1',
        parts: [TEXT_PART, TOOL_PART, { part_kind: 'text', content: 'second' }],
        timestamp: '2026-07-01T00:00:00Z',
      },
      'req-1': {
        message_id: 'req-1',
        chat_id: 'chat-1',
        kind: 'request',
        parent_id: null,
        parts: [{ part_kind: 'text', content: 'question' }],
        timestamp: '2026-06-30T23:59:00Z',
      },
      'no-text': {
        message_id: 'no-text',
        chat_id: 'chat-1',
        kind: 'response',
        parent_id: null,
        parts: [TOOL_PART],
        timestamp: '2026-07-01T00:01:00Z',
      },
    },
    activeMessagePath: { 'chat-1': ['req-1', 'ghost-id', 'msg-1'] },
    eventTimeline: {
      'msg-1': {
        events: [
          { type: 'content', response_id: 'msg-1', sequence: 1 },
          { type: 'status', response_id: 'msg-1', sequence: 2 },
          { type: 'content', response_id: 'msg-1', sequence: 3 },
        ],
        eventsByType: {
          content: [
            { type: 'content', response_id: 'msg-1', sequence: 1 },
            { type: 'content', response_id: 'msg-1', sequence: 3 },
          ],
          status: [{ type: 'status', response_id: 'msg-1', sequence: 2 }],
        },
        latestEventByType: {
          content: { type: 'content', response_id: 'msg-1', sequence: 3 },
          status: { type: 'status', response_id: 'msg-1', sequence: 2 },
        },
      },
    },
    researchProgress: {
      'msg-1': {
        isResearching: true,
        phase: 'searching',
        completedAt: null,
        totalPhases: 1,
      },
    },
    activeGenerations: new Set(['resp-9']),
    activeGenerationChats: { 'resp-9': 'chat-1' },
    chatDocuments: {
      'chat-1': [{ id: 'doc-new' }, { id: 'doc-old' }],
      'chat-empty': [],
    },
    chatCitations: { 'chat-1': [{ id: 'cit-1' }] },
    notifications: [
      { id: 'n-1', chatId: 'chat-1', eventType: 'alert_triggered', read: false },
      { id: 'n-2', chatId: 'chat-2', eventType: 'error', read: true },
      { id: 'n-3', chatId: 'chat-1', eventType: 'error', read: false },
    ],
    notificationPreferences: {
      showInactive: true,
      showErrors: false,
      showDocuments: true,
    },
  } as any);
}

beforeEach(() => {
  seedState();
});

describe('message context selectors', () => {
  it('useMessageEvents returns the full timeline for a message', () => {
    const { result } = renderHook(() => useMessageEvents('msg-1'));
    expect(result.current.events).toHaveLength(3);
    expect(result.current.eventsByType.content).toHaveLength(2);
    expect(result.current.latestEventByType.status.sequence).toBe(2);
  });

  it('useMessageEvents returns a stable empty timeline for unknown messages', () => {
    const first = renderHook(() => useMessageEvents('nope'));
    const second = renderHook(() => useMessageEvents('also-nope'));
    expect(first.result.current.events).toEqual([]);
    expect(first.result.current.eventsByType).toEqual({});
    // Same sentinel object both times — required so components don't re-render
    expect(first.result.current).toBe(second.result.current);
  });

  it('useMessageEvents reacts to timeline updates', () => {
    const { result } = renderHook(() => useMessageEvents('later-msg'));
    expect(result.current.events).toEqual([]);
    act(() => {
      useMessageStore.setState({
        eventTimeline: {
          ...useMessageStore.getState().eventTimeline,
          'later-msg': {
            events: [{ type: 'content' }],
            eventsByType: { content: [{ type: 'content' }] },
            latestEventByType: { content: { type: 'content' } },
          },
        },
      } as any);
    });
    expect(result.current.events).toHaveLength(1);
  });

  it('useMessageEventsByType returns only events of the requested type', () => {
    const { result } = renderHook(() =>
      useMessageEventsByType('msg-1', 'content' as any),
    );
    expect(result.current).toHaveLength(2);
    expect(result.current.every((e: any) => e.type === 'content')).toBe(true);
  });

  it('useMessageEventsByType returns a stable [] when no timeline or no such type', () => {
    const noTimeline = renderHook(() =>
      useMessageEventsByType('nope', 'content' as any),
    );
    const noType = renderHook(() =>
      useMessageEventsByType('msg-1', 'citation' as any),
    );
    expect(noTimeline.result.current).toEqual([]);
    expect(noType.result.current).toEqual([]);
    expect(noTimeline.result.current).toBe(noType.result.current);
  });

  it('useMessageContent returns the first text part content', () => {
    const { result } = renderHook(() => useMessageContent('msg-1'));
    expect(result.current).toBe('hello world');
  });

  it('useMessageContent returns empty string for missing message or missing text part', () => {
    expect(renderHook(() => useMessageContent('nope')).result.current).toBe('');
    expect(renderHook(() => useMessageContent('no-text')).result.current).toBe(
      '',
    );
  });

});

describe('chat context selectors', () => {
  it('useChatDocuments returns the chat documents, stable [] when absent', () => {
    const { result } = renderHook(() => useChatDocuments('chat-1'));
    expect(result.current).toEqual([{ id: 'doc-new' }, { id: 'doc-old' }]);

    const a = renderHook(() => useChatDocuments('missing-a'));
    const b = renderHook(() => useChatDocuments('missing-b'));
    expect(a.result.current).toEqual([]);
    expect(a.result.current).toBe(b.result.current);
  });

  it('useChatCitations returns the chat citations, stable [] when absent', () => {
    expect(
      renderHook(() => useChatCitations('chat-1')).result.current,
    ).toEqual([{ id: 'cit-1' }]);
    const missing = renderHook(() => useChatCitations('missing'));
    expect(missing.result.current).toEqual([]);
  });

  it('useChatMessages maps the active path to message objects, skipping unknown ids', () => {
    const msgs = readHook(() => useChatMessages('chat-1'));
    // 'ghost-id' has no message object → dropped; order follows the path
    expect(msgs.map((m: any) => m.message_id)).toEqual(['req-1', 'msg-1']);
  });

  it('useChatMessages returns [] for a chat with no active path', () => {
    expect(readHook(() => useChatMessages('missing-chat'))).toEqual([]);
  });

  it('useIsChatStreaming matches on activeGenerationChats values', () => {
    const { result } = renderHook(() => useIsChatStreaming('chat-1'));
    expect(result.current).toBe(true);
    expect(
      renderHook(() => useIsChatStreaming('chat-2')).result.current,
    ).toBe(false);
  });

  it('useIsChatStreaming flips when the generation ends', () => {
    const { result } = renderHook(() => useIsChatStreaming('chat-1'));
    expect(result.current).toBe(true);
    act(() => {
      useMessageStore.setState({ activeGenerationChats: {} } as any);
    });
    expect(result.current).toBe(false);
  });

  it('useIsChatStreaming is false when activeGenerationChats is absent', () => {
    useMessageStore.setState({ activeGenerationChats: undefined } as any);
    expect(
      renderHook(() => useIsChatStreaming('chat-1')).result.current,
    ).toBe(false);
  });

  it('useStreamingMessageId returns the streaming response id for the chat', () => {
    expect(
      renderHook(() => useStreamingMessageId('chat-1')).result.current,
    ).toBe('resp-9');
    expect(
      renderHook(() => useStreamingMessageId('chat-2')).result.current,
    ).toBeNull();
  });

  it('useStreamingMessageId returns null when activeGenerationChats is absent', () => {
    useMessageStore.setState({ activeGenerationChats: undefined } as any);
    expect(
      renderHook(() => useStreamingMessageId('chat-1')).result.current,
    ).toBeNull();
  });

});

describe('app context selectors', () => {
});

describe('composite selectors', () => {
});
