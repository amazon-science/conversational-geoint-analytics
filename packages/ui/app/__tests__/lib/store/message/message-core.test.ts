/**
 * message-core.ts — observable contract under test
 *
 * Exports (get/set are zustand-style accessors over MessageState):
 *  - updateMessageContent(get,set,id,content): replaces parts[0].content of an
 *    existing message immutably; no-op when the message is unknown.
 *  - updateMessageStatus(get,set,id,status): sets message.status. When status
 *    transitions to 'error' and the message has no eventData yet, synthesizes
 *    eventData from an 'error' part (error_message/error_type/error_details)
 *    or, lacking one, from message.metadata, with generic fallbacks.
 *  - appendToMessage(get,set,id,delta): appends delta to parts[0].content,
 *    records the event in eventData.eventHistory, marks currentStreamingId,
 *    and ensures a response+parent land on the chat's activeMessagePath.
 *    When the target message does not exist yet, the delta is DEFENSIVELY
 *    BUFFERED in contentEventBuffer[id] (bounded to 15 entries, oldest
 *    dropped) with a 200ms cleanup timeout, and bufferStats.bufferedEvents
 *    is incremented.
 *  - setActiveMessagePath(get,set,chatId,ids): dedupes ids, stores them as
 *    the chat's active path, and persists the leaf (last id) to
 *    localStorage under `activeLeaf:<chatId>`.
 *  - getMessageChildren / getMessageSiblings: tree queries; siblings are
 *    same-parent messages sorted oldest-first; a root message has [].
 *  - navigateMessageBranch(get,set,chatId,id,'next'|'previous'): swaps the
 *    sibling at id's position in the active path (wrapping around) and
 *    appends the chosen sibling's descendant chain; no-op when the path is
 *    empty, the message is unknown/rootless, or id is not on the path.
 *  - messageHasNextSibling / messageHasPreviousSibling: position of id among
 *    timestamp-sorted siblings.
 *  - editMessage(get,set,startGen,id,newContent): rewrites the message text
 *    then asks startGen(chat_id,newContent,parent_id) for a new branch;
 *    failure sets state.error = 'Failed to generate new response'.
 *  - regenerateMessage(get,set,startGen,id): for a response message only,
 *    replays the parent request's content via
 *    startGen(chat_id,parentContent,grandparentId); failure sets
 *    state.error = 'Failed to regenerate response'.
 *  - addDocumentToMessage(get,set,id,docEvent): appends a 'document' part
 *    whose content is the doc title (fallback 'Document') and whose metadata
 *    carries pointer/mime_type/title/page_count/word_count.
 *  - startMessageGeneration(client,get,set,chatId,content,parentId):
 *      * bumps the chat's updated_at locally;
 *      * inserts an optimistic `pending-*` request message with
 *        status 'sending', submits an agent execution, then consumes the SSE
 *        stream — reconnecting from the last seen sequence when the stream
 *        ends or errors without a terminal event (response_end/error), up to
 *        5 times without progress; a handler exception must not kill the
 *        stream; submit failure keeps the optimistic message with status
 *        'error' and sets state.error; abort exits quietly. Stream control
 *        for the chat is always cleaned up.
 *  - clearMessages(set): resets message-related state but preserves chats.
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

let mockSelectedAgentId = 'chat';
jest.mock('@/lib/store/settings-slice', () => ({
  useSettingsStore: {
    getState: () => ({ selectedAgentId: mockSelectedAgentId }),
  },
}));

import type { MessageState } from '@/lib/store/message/message-types';
import { useViewportStore } from '@/lib/store/viewport-slice';
import { MAP_STATE_KEY } from '@/lib/store/map-state';
import type { MessagePart } from '@/lib/types';

let core: typeof import('@/lib/store/message/message-core');
let sseAbort: typeof import('@/lib/store/message/sse-abort');

beforeAll(async () => {
  core = await import('@/lib/store/message/message-core');
  sseAbort = await import('@/lib/store/message/sse-abort');
});

// ---------------------------------------------------------------------------
// Store harness
// ---------------------------------------------------------------------------

function makeStore(initial: Partial<Record<string, unknown>> = {}) {
  let state: any = {
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    chats: [],
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
    pendingOptimisticId: null,
    activeGenerations: new Set(),
    activeGenerationChats: {},
    lastEventSequence: {},
    researchProgress: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { bufferedEvents: 0 },
    eventTimeline: {},
    messageMetadata: {},
    notifications: [],
    error: null,
    isMessageResearching: () => false,
    getResearchPhase: () => null,
    ...initial,
  };
  const get = () => state as MessageState;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

let seqCounter = 0;
function msg(overrides: Partial<Record<string, any>> = {}) {
  seqCounter += 1;
  return {
    message_id: overrides.message_id ?? `m-${seqCounter}`,
    chat_id: 'chat-1',
    parent_id: null,
    kind: 'request',
    parts: [
      {
        part_kind: 'text',
        content: 'hello',
        timestamp: '2026-01-01T00:00:00Z',
      },
    ],
    timestamp: `2026-01-01T00:00:${String(seqCounter).padStart(2, '0')}Z`,
    status: 'complete',
    ...overrides,
  };
}

const frame = (data: any) => ({ event: data.type, data });

let debugSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;

beforeEach(() => {
  mockSelectedAgentId = 'chat';
  debugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {});
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  window.localStorage.clear();
});

afterEach(() => {
  debugSpy.mockRestore();
  warnSpy.mockRestore();
  errorSpy.mockRestore();
  jest.useRealTimers();
});

// ---------------------------------------------------------------------------
// updateMessageContent
// ---------------------------------------------------------------------------

describe('updateMessageContent', () => {
  it('replaces the first part content and keeps other parts', () => {
    const m = msg({
      message_id: 'a',
      parts: [
        { part_kind: 'text', content: 'old', timestamp: 't' },
        { part_kind: 'document', content: 'doc', timestamp: 't' },
      ],
    });
    const { get, set, state } = makeStore({ messages: { a: m } });

    core.updateMessageContent(get, set, 'a', 'new content');

    const updated = state().messages['a'];
    expect(updated.parts[0].content).toBe('new content');
    expect(updated.parts[1]).toEqual(m.parts[1]);
    // Immutability: original object untouched
    expect(m.parts[0].content).toBe('old');
  });

  it('is a no-op for an unknown message id', () => {
    const { get, set, state } = makeStore({ messages: {} });
    core.updateMessageContent(get, set, 'nope', 'x');
    expect(state().messages).toEqual({});
  });
});

// ---------------------------------------------------------------------------
// updateMessageStatus
// ---------------------------------------------------------------------------

describe('updateMessageStatus', () => {
  it('sets a non-error status without touching eventData', () => {
    const { get, set, state } = makeStore({
      messages: { a: msg({ message_id: 'a', status: 'streaming' }) },
    });
    core.updateMessageStatus(get, set, 'a', 'complete' as any);
    expect(state().messages['a'].status).toBe('complete');
    expect(state().messages['a'].eventData).toBeUndefined();
  });

  it('synthesizes error eventData from an error part', () => {
    const { get, set, state } = makeStore({
      messages: {
        a: msg({
          message_id: 'a',
          parts: [
            {
              part_kind: 'error',
              content: 'boom-content',
              error_message: 'boom',
              error_type: 'ValidationError',
              error_details: { field: 'x' },
              timestamp: 't',
            },
          ],
        }),
      },
    });
    core.updateMessageStatus(get, set, 'a', 'error' as any);
    const m = state().messages['a'];
    expect(m.status).toBe('error');
    expect(m.eventType).toBe('error');
    expect(m.eventData).toEqual({
      message: 'boom',
      error_type: 'ValidationError',
      details: { field: 'x' },
      response_id: 'a',
    });
  });

  it('carries error_code from the error part, matching the live onErrorEvent path', () => {
    const { get, set, state } = makeStore({
      messages: {
        a: msg({
          message_id: 'a',
          parts: [
            {
              part_kind: 'error',
              content: '',
              error_message: 'history unavailable',
              error_type: 'SessionError',
              error_code: 'SESSION_UNRECOVERABLE',
              timestamp: 't',
            },
          ],
        }),
      },
    });
    core.updateMessageStatus(get, set, 'a', 'error' as any);
    expect(state().messages['a'].eventData).toMatchObject({
      error_type: 'SessionError',
      error_code: 'SESSION_UNRECOVERABLE',
    });
  });

  it('falls back to metadata when there is no error part', () => {
    const { get, set, state } = makeStore({
      messages: {
        a: msg({
          message_id: 'a',
          metadata: { error_message: 'meta boom', error_type: 'MetaError' },
        }),
      },
    });
    core.updateMessageStatus(get, set, 'a', 'error' as any);
    const m = state().messages['a'];
    expect(m.eventData.message).toBe('meta boom');
    expect(m.eventData.error_type).toBe('MetaError');
    expect(m.eventData.details).toBeNull();
  });

  it('uses generic fallbacks when neither error part nor metadata exist', () => {
    const { get, set, state } = makeStore({
      messages: { a: msg({ message_id: 'a' }) },
    });
    core.updateMessageStatus(get, set, 'a', 'error' as any);
    const m = state().messages['a'];
    expect(m.eventData.message).toBe(
      'An error occurred during message generation',
    );
    expect(m.eventData.error_type).toBe('Error');
  });

  it('does not overwrite existing eventData on error transition', () => {
    const existing = { message: 'already here' };
    const { get, set, state } = makeStore({
      messages: { a: msg({ message_id: 'a', eventData: existing }) },
    });
    core.updateMessageStatus(get, set, 'a', 'error' as any);
    expect(state().messages['a'].eventData).toBe(existing);
    expect(state().messages['a'].status).toBe('error');
  });

  it('is a no-op for an unknown message', () => {
    const { get, set, state } = makeStore();
    core.updateMessageStatus(get, set, 'ghost', 'error' as any);
    expect(state().messages).toEqual({});
  });
});

// ---------------------------------------------------------------------------
// appendToMessage
// ---------------------------------------------------------------------------

describe('appendToMessage', () => {
  it('appends delta to existing content and records event history', () => {
    const { get, set, state } = makeStore({
      messages: {
        r: msg({
          message_id: 'r',
          kind: 'response',
          parent_id: 'q',
          parts: [{ part_kind: 'text', content: 'Hello', timestamp: 't' }],
        }),
      },
    });

    core.appendToMessage(get, set, 'r', ' world');

    const m = state().messages['r'];
    expect(m.parts[0].content).toBe('Hello world');
    expect(m.eventData.eventHistory.events).toHaveLength(1);
    expect(m.eventData.eventHistory.events[0]).toMatchObject({
      type: 'content',
      content: ' world',
      sequence: 0,
    });
    expect(state().currentStreamingId).toBe('r');
  });

  it('grows event history sequences across successive appends', () => {
    const { get, set, state } = makeStore({
      messages: {
        r: msg({ message_id: 'r', kind: 'response', parent_id: 'q' }),
      },
    });
    core.appendToMessage(get, set, 'r', 'a');
    core.appendToMessage(get, set, 'r', 'b');
    const events = state().messages['r'].eventData.eventHistory.events;
    expect(events.map((e: any) => e.sequence)).toEqual([0, 1]);
    expect(state().messages['r'].parts[0].content).toBe('helloab');
  });

  it('puts a response and its parent onto an empty active path', () => {
    const { get, set, state } = makeStore({
      messages: {
        r: msg({ message_id: 'r', kind: 'response', parent_id: 'q' }),
      },
    });
    core.appendToMessage(get, set, 'r', '!');
    expect(state().activeMessagePath['chat-1']).toEqual(['q', 'r']);
  });

  it('leaves the active path alone when the message is already on it', () => {
    const { get, set, state } = makeStore({
      messages: {
        r: msg({ message_id: 'r', kind: 'response', parent_id: 'q' }),
      },
      activeMessagePath: { 'chat-1': ['q', 'r'] },
    });
    core.appendToMessage(get, set, 'r', '!');
    expect(state().activeMessagePath['chat-1']).toEqual(['q', 'r']);
  });

  it('defensively buffers content for an unknown message', () => {
    jest.useFakeTimers();
    const { get, set, state } = makeStore();

    core.appendToMessage(get, set, 'future-msg', 'early delta');

    const buffer = state().contentEventBuffer['future-msg'];
    expect(buffer).toHaveLength(1);
    expect(buffer[0]).toMatchObject({
      type: 'content',
      response_id: 'future-msg',
      content: 'early delta',
    });
    expect(state().bufferStats.bufferedEvents).toBe(1);
    expect(state().bufferTimeouts['future-msg']).toBeDefined();
    // Message content was NOT created
    expect(state().messages['future-msg']).toBeUndefined();

    // Cleanup timeout drains the buffer after 200ms
    jest.advanceTimersByTime(200);
    expect(state().contentEventBuffer['future-msg']).toBeUndefined();
    expect(state().bufferTimeouts['future-msg']).toBeUndefined();
  });

  it('drops the oldest buffered event when the buffer exceeds 15', () => {
    jest.useFakeTimers();
    const prefill = Array.from({ length: 15 }, (_, i) => ({
      type: 'content',
      response_id: 'future-msg',
      content: `old-${i}`,
    }));
    const { get, set, state } = makeStore({
      contentEventBuffer: { 'future-msg': prefill },
      bufferTimeouts: { 'future-msg': 123 },
    });

    core.appendToMessage(get, set, 'future-msg', 'newest');

    const buffer = state().contentEventBuffer['future-msg'];
    expect(buffer).toHaveLength(15);
    expect(buffer[0].content).toBe('old-1'); // old-0 was shifted out
    expect(buffer[14].content).toBe('newest');
  });
});

// ---------------------------------------------------------------------------
// setActiveMessagePath
// ---------------------------------------------------------------------------

describe('setActiveMessagePath', () => {
  it('dedupes ids and persists the leaf to localStorage', () => {
    const { get, set, state } = makeStore();
    core.setActiveMessagePath(get, set, 'chat-1', ['a', 'b', 'a', 'c', 'b']);
    expect(state().activeMessagePath['chat-1']).toEqual(['a', 'b', 'c']);
    expect(window.localStorage.getItem('activeLeaf:chat-1')).toBe(
      JSON.stringify('c'),
    );
  });

  it('does not persist a leaf for an empty path', () => {
    const { get, set, state } = makeStore();
    core.setActiveMessagePath(get, set, 'chat-1', []);
    expect(state().activeMessagePath['chat-1']).toEqual([]);
    expect(window.localStorage.getItem('activeLeaf:chat-1')).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Tree queries
// ---------------------------------------------------------------------------

function branchTree() {
  // A (request) -> B1, B2 (responses); B1 -> C1; B2 -> C2
  return {
    A: msg({ message_id: 'A', parent_id: null, timestamp: '2026-01-01T00:00:00Z' }),
    B1: msg({
      message_id: 'B1',
      kind: 'response',
      parent_id: 'A',
      timestamp: '2026-01-01T00:01:00Z',
    }),
    B2: msg({
      message_id: 'B2',
      kind: 'response',
      parent_id: 'A',
      timestamp: '2026-01-01T00:02:00Z',
    }),
    C1: msg({
      message_id: 'C1',
      parent_id: 'B1',
      timestamp: '2026-01-01T00:03:00Z',
    }),
    C2: msg({
      message_id: 'C2',
      parent_id: 'B2',
      timestamp: '2026-01-01T00:04:00Z',
    }),
  };
}

describe('getMessageChildren / getMessageSiblings', () => {
  it('returns direct children only', () => {
    const { get } = makeStore({ messages: branchTree() });
    expect(core.getMessageChildren(get, 'A').sort()).toEqual(['B1', 'B2']);
    expect(core.getMessageChildren(get, 'C1')).toEqual([]);
  });

  it('returns siblings sorted oldest-first, including self', () => {
    const { get } = makeStore({ messages: branchTree() });
    expect(core.getMessageSiblings(get, 'B2')).toEqual(['B1', 'B2']);
  });

  it('returns [] for a root or unknown message', () => {
    const { get } = makeStore({ messages: branchTree() });
    expect(core.getMessageSiblings(get, 'A')).toEqual([]);
    expect(core.getMessageSiblings(get, 'nope')).toEqual([]);
  });
});

function threeSiblingTree() {
  // A (request) -> B1, B2, B3 (responses); each Bx -> Cx.
  // Three siblings make 'next' and 'previous' distinguishable: with only
  // two, wraparound maps both directions to the same node.
  return {
    A: msg({ message_id: 'A', parent_id: null, timestamp: '2026-01-01T00:00:00Z' }),
    B1: msg({
      message_id: 'B1',
      kind: 'response',
      parent_id: 'A',
      timestamp: '2026-01-01T00:01:00Z',
    }),
    B2: msg({
      message_id: 'B2',
      kind: 'response',
      parent_id: 'A',
      timestamp: '2026-01-01T00:02:00Z',
    }),
    B3: msg({
      message_id: 'B3',
      kind: 'response',
      parent_id: 'A',
      timestamp: '2026-01-01T00:03:00Z',
    }),
    C1: msg({
      message_id: 'C1',
      parent_id: 'B1',
      timestamp: '2026-01-01T00:04:00Z',
    }),
    C2: msg({
      message_id: 'C2',
      parent_id: 'B2',
      timestamp: '2026-01-01T00:05:00Z',
    }),
    C3: msg({
      message_id: 'C3',
      parent_id: 'B3',
      timestamp: '2026-01-01T00:06:00Z',
    }),
  };
}

describe('navigateMessageBranch', () => {
  it('moves exactly one sibling forward among three (next ≠ previous)', () => {
    const { get, set, state } = makeStore({
      messages: threeSiblingTree(),
      activeMessagePath: { 'chat-1': ['A', 'B1', 'C1'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B1', 'next');
    // Must be B2 — the adjacent sibling — not B3 (which 'previous' with
    // wraparound would give).
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B2', 'C2']);
  });

  it('moves exactly one sibling backward among three', () => {
    const { get, set, state } = makeStore({
      messages: threeSiblingTree(),
      activeMessagePath: { 'chat-1': ['A', 'B3', 'C3'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B3', 'previous');
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B2', 'C2']);
  });

  it('wraps next from the last of three siblings to the first', () => {
    const { get, set, state } = makeStore({
      messages: threeSiblingTree(),
      activeMessagePath: { 'chat-1': ['A', 'B3', 'C3'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B3', 'next');
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B1', 'C1']);
  });

  it('wraps previous from the first of three siblings to the last', () => {
    const { get, set, state } = makeStore({
      messages: threeSiblingTree(),
      activeMessagePath: { 'chat-1': ['A', 'B1', 'C1'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B1', 'previous');
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B3', 'C3']);
  });

  it('switches to the next sibling and pulls in its descendants', () => {
    const { get, set, state } = makeStore({
      messages: branchTree(),
      activeMessagePath: { 'chat-1': ['A', 'B1', 'C1'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B1', 'next');
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B2', 'C2']);
  });

  it('wraps around when navigating next past the last sibling', () => {
    const { get, set, state } = makeStore({
      messages: branchTree(),
      activeMessagePath: { 'chat-1': ['A', 'B2', 'C2'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B2', 'next');
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B1', 'C1']);
  });

  it('navigates to the previous sibling with wraparound', () => {
    const { get, set, state } = makeStore({
      messages: branchTree(),
      activeMessagePath: { 'chat-1': ['A', 'B1', 'C1'] },
    });
    core.navigateMessageBranch(get, set, 'chat-1', 'B1', 'previous');
    // previous from index 0 wraps to the last sibling
    expect(state().activeMessagePath['chat-1']).toEqual(['A', 'B2', 'C2']);
  });

  it('no-ops when the active path is empty, message unknown, or off-path', () => {
    const base = {
      messages: branchTree(),
      activeMessagePath: { 'chat-1': ['A', 'B1', 'C1'] },
    };

    // Empty path
    let s = makeStore({ ...base, activeMessagePath: { 'chat-1': [] } });
    core.navigateMessageBranch(s.get, s.set, 'chat-1', 'B1', 'next');
    expect(s.state().activeMessagePath['chat-1']).toEqual([]);

    // Unknown message
    s = makeStore(base);
    core.navigateMessageBranch(s.get, s.set, 'chat-1', 'ZZZ', 'next');
    expect(s.state().activeMessagePath['chat-1']).toEqual(['A', 'B1', 'C1']);

    // Message with no siblings (root)
    s = makeStore(base);
    core.navigateMessageBranch(s.get, s.set, 'chat-1', 'A', 'next');
    expect(s.state().activeMessagePath['chat-1']).toEqual(['A', 'B1', 'C1']);

    // Sibling exists but message not on the path
    s = makeStore({
      messages: branchTree(),
      activeMessagePath: { 'chat-1': ['A'] },
    });
    core.navigateMessageBranch(s.get, s.set, 'chat-1', 'B1', 'next');
    expect(s.state().activeMessagePath['chat-1']).toEqual(['A']);
  });
});

describe('messageHasNextSibling / messageHasPreviousSibling', () => {
  it('reports position among timestamp-sorted siblings', () => {
    const { get } = makeStore({ messages: branchTree() });
    expect(core.messageHasNextSibling(get, 'B1')).toBe(true);
    expect(core.messageHasNextSibling(get, 'B2')).toBe(false);
    expect(core.messageHasPreviousSibling(get, 'B1')).toBe(false);
    expect(core.messageHasPreviousSibling(get, 'B2')).toBe(true);
  });

  it('returns false for only-children, roots, and unknown ids', () => {
    const { get } = makeStore({ messages: branchTree() });
    expect(core.messageHasNextSibling(get, 'C1')).toBe(false);
    expect(core.messageHasPreviousSibling(get, 'C1')).toBe(false);
    expect(core.messageHasNextSibling(get, 'A')).toBe(false);
    expect(core.messageHasPreviousSibling(get, 'nope')).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// editMessage / regenerateMessage
// ---------------------------------------------------------------------------

describe('editMessage', () => {
  it('rewrites the message and requests a new branch from its parent', async () => {
    const { get, set, state } = makeStore({
      messages: {
        q: msg({ message_id: 'q', parent_id: 'root-resp' }),
      },
    });
    const calls: any[] = [];
    const startGen = jest.fn(async (...args: any[]) => {
      calls.push(args);
    });

    await core.editMessage(get, set, startGen, 'q', 'edited text');

    expect(state().messages['q'].parts[0].content).toBe('edited text');
    expect(calls).toEqual([['chat-1', 'edited text', 'root-resp']]);
    expect(state().error).toBeNull();
  });

  it('sets error state when regeneration fails', async () => {
    const { get, set, state } = makeStore({
      messages: { q: msg({ message_id: 'q' }) },
    });
    const startGen = jest.fn(async () => {
      throw new Error('bedrock down');
    });

    await core.editMessage(get, set, startGen, 'q', 'edited');

    expect(state().error).toBe('Failed to generate new response');
    // Content edit still applied before the failure
    expect(state().messages['q'].parts[0].content).toBe('edited');
  });

  it('does nothing for an unknown message', async () => {
    const { get, set, state } = makeStore();
    const startGen = jest.fn();
    await core.editMessage(get, set, startGen, 'ghost', 'x');
    expect(startGen).not.toHaveBeenCalled();
    expect(state().messages).toEqual({});
  });
});

describe('regenerateMessage', () => {
  function regenTree() {
    return {
      root: msg({
        message_id: 'root',
        kind: 'response',
        parent_id: null,
      }),
      q: msg({
        message_id: 'q',
        parent_id: 'root',
        parts: [
          { part_kind: 'text', content: 'original question', timestamp: 't' },
        ],
      }),
      r: msg({ message_id: 'r', kind: 'response', parent_id: 'q' }),
    };
  }

  it('replays the parent request content against the grandparent, resubmitting the existing request id', async () => {
    const { get, set, state } = makeStore({ messages: regenTree() });
    const calls: any[] = [];
    const startGen = jest.fn(async (...args: any[]) => {
      calls.push(args);
    });

    await core.regenerateMessage(get, set, startGen, 'r');

    // #614: the EXISTING request id ('q') rides along so the server reuses
    // it for the final user message instead of persisting a duplicate.
    expect(calls).toEqual([
      ['chat-1', 'original question', 'root', { regenerateRequestId: 'q' }],
    ]);
    expect(state().error).toBeNull();
  });

  it('ignores repeated clicks while a regenerate submission is pending', async () => {
    const { get, set } = makeStore({
      messages: regenTree(),
      pendingRegenerateRequestId: 'q',
    });
    const startGen = jest.fn();

    await core.regenerateMessage(get, set, startGen, 'r');

    expect(startGen).not.toHaveBeenCalled();
  });

  it('refuses to regenerate a request message', async () => {
    const { get, set } = makeStore({ messages: regenTree() });
    const startGen = jest.fn();
    await core.regenerateMessage(get, set, startGen, 'q');
    expect(startGen).not.toHaveBeenCalled();
  });

  it('no-ops when the response has no parent or parent is missing', async () => {
    const messages = regenTree();
    const orphan = msg({
      message_id: 'orphan',
      kind: 'response',
      parent_id: null,
    });
    const dangling = msg({
      message_id: 'dangling',
      kind: 'response',
      parent_id: 'gone',
    });
    const { get, set } = makeStore({
      messages: { ...messages, orphan, dangling },
    });
    const startGen = jest.fn();
    await core.regenerateMessage(get, set, startGen, 'orphan');
    await core.regenerateMessage(get, set, startGen, 'dangling');
    await core.regenerateMessage(get, set, startGen, 'ghost');
    expect(startGen).not.toHaveBeenCalled();
  });

  it('sets error state when regeneration fails', async () => {
    const { get, set, state } = makeStore({ messages: regenTree() });
    const startGen = jest.fn(async () => {
      throw new Error('nope');
    });
    await core.regenerateMessage(get, set, startGen, 'r');
    expect(state().error).toBe('Failed to regenerate response');
  });
});

// ---------------------------------------------------------------------------
// addDocumentToMessage
// ---------------------------------------------------------------------------

describe('addDocumentToMessage', () => {
  it('appends a document part built from the document event', () => {
    const { get, set, state } = makeStore({
      messages: { r: msg({ message_id: 'r' }) },
    });

    core.addDocumentToMessage(get, set, 'r', {
      type: 'document',
      response_id: 'r',
      title: 'Situation Report',
      pointer: 's3://bucket/report.pdf',
      mime_type: 'application/pdf',
      page_count: 12,
      word_count: 3400,
    } as any);

    const parts = state().messages['r'].parts;
    expect(parts).toHaveLength(2);
    expect(parts[1].part_kind).toBe('document');
    expect(parts[1].content).toBe('Situation Report');
    expect(parts[1].metadata).toMatchObject({
      pointer: 's3://bucket/report.pdf',
      mime_type: 'application/pdf',
      page_count: 12,
      word_count: 3400,
    });
  });

  it('falls back to "Document" when the title is missing', () => {
    const { get, set, state } = makeStore({
      messages: { r: msg({ message_id: 'r' }) },
    });
    core.addDocumentToMessage(get, set, 'r', {
      type: 'document',
      response_id: 'r',
      pointer: 'p',
      mime_type: 'text/plain',
    } as any);
    expect(state().messages['r'].parts[1].content).toBe('Document');
  });

  it('warns and leaves state alone for an unknown message', () => {
    const { get, set, state } = makeStore();
    core.addDocumentToMessage(get, set, 'ghost', {
      type: 'document',
      response_id: 'ghost',
      pointer: 'p',
      mime_type: 'text/plain',
    } as any);
    expect(state().messages).toEqual({});
  });
});

// ---------------------------------------------------------------------------
// startMessageGeneration — streaming mode
// ---------------------------------------------------------------------------

describe('startMessageGeneration (streaming mode)', () => {
  it('runs a full happy path: optimistic message, submit, stream, terminal', async () => {
    const { get, set, state } = makeStore({
      chats: [{ chat_id: 'chat-h', updated_at: 'old' }],
    });
    const submissions: any[] = [];
    const rid = `resp-happy-${Date.now()}`;
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async (sub: any) => {
          submissions.push(sub);
          // The optimistic message must already be visible pre-submit.
          const s: any = get();
          expect(s.isStreaming).toBe(true);
          expect(s.pendingOptimisticId).toMatch(/^pending-/);
          expect(s.messages[s.pendingOptimisticId]).toMatchObject({
            kind: 'request',
            status: 'sending',
          });
          return { execution_id: 'exec-h1' };
        }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: rid,
              sequence: 10,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(
      client, get, set, 'chat-h', 'what moved near the port?', null,
    );

    // Submission carries the built message tree and agent id
    expect(submissions[0].params).toMatchObject({
      type: 'agent',
      agent_id: 'chat',
      session_id: 'chat-h',
      messages: [{ role: 'user', content: 'what moved near the port?' }],
    });
    expect(submissions[0].params.parent_message_id).toBeUndefined();

    const s = state();
    expect(s.isStreaming).toBe(false);
    expect(s.currentStreamingId).toBeNull();
    expect(s.chats[0].updated_at).not.toBe('old');
    // Stream control cleaned up
    expect(sseAbort.getStreamControl('chat-h')).toBeNull();
  });

  it('sends what the open maps show with the turn', async () => {
    useViewportStore.setState({
      layout: {
        type: 'viewport',
        id: 'map-a',
        viewport: 'map',
        state: {
          [MAP_STATE_KEY]: {
            schemaVersion: 1,
            layers: [{ datasetId: 'ds_routes', style: 'points' }],
            camera: { longitude: -77, latitude: 38.9, zoom: 9 },
          },
        },
      },
      activeViewportId: null,
      maximizedViewportId: null,
      floatingViewport: null,
    });
    const { get, set } = makeStore();
    const submissions: any[] = [];
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async (sub: any) => {
          submissions.push(sub);
          return { execution_id: 'exec-map' };
        }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: `resp-map-${Date.now()}`,
              sequence: 1,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(client, get, set, 'chat-m', "what's on the map?", null);

    expect(submissions[0].params.ui_state).toEqual({
      maps: [
        expect.objectContaining({
          viewport_id: 'map-a',
          active: true,
          center: [-77, 38.9],
          zoom: 9,
          layers: [expect.objectContaining({ dataset_id: 'ds_routes', style: 'points' })],
        }),
      ],
    });
  });

  it('extracts text from MessagePart[] content and preserves parts optimistically', async () => {
    const { get, set, state } = makeStore();
    const parts: MessagePart[] = [
      { part_kind: 'text', content: 'first', timestamp: 't' },
      { part_kind: 'document', content: 'a doc', timestamp: 't' },
      { part_kind: 'text', content: 'second', timestamp: 't' },
    ];
    const submissions: any[] = [];
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async (sub: any) => {
          submissions.push(sub);
          return { execution_id: 'exec-p1' };
        }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: `resp-parts-${Date.now()}`,
              sequence: 1,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(client, get, set, 'chat-p', parts, 'parent-1');

    // Only text parts join into the submitted content
    const submitted = submissions[0].params.messages;
    expect(submitted[submitted.length - 1]).toEqual({
      role: 'user',
      content: 'first\nsecond',
    });
    expect(submissions[0].params.parent_message_id).toBe('parent-1');

    // Optimistic message kept the full parts array (incl. document)
    const s = state();
    const optimistic = Object.values(s.messages).find((m: any) =>
      m.message_id.startsWith('pending-'),
    ) as any;
    expect(optimistic.parts).toEqual(parts);
  });

  it('keeps the optimistic message in error state when submit fails', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => {
          throw new Error('gateway 502');
        }),
      },
    };

    await core.startMessageGeneration(client, get, set, 'chat-e', 'hello', null);

    const s = state();
    expect(s.error).toBe('gateway 502');
    expect(s.isStreaming).toBe(false);
    expect(s.pendingOptimisticId).toBeNull();
    const optimistic = Object.values(s.messages).find((m: any) =>
      m.message_id.startsWith('pending-'),
    ) as any;
    expect(optimistic).toBeDefined();
    expect(optimistic.status).toBe('error');
    // Control cleaned up despite the failure
    expect(sseAbort.getStreamControl('chat-e')).toBeNull();
  });

  it('survives a handler exception mid-stream and still reaches the terminal event', async () => {
    const { get, set, state } = makeStore();
    const rid = `resp-hx-${Date.now()}`;
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => ({ execution_id: 'exec-hx' })),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            // Malformed event: real handlers may throw; the loop must not die.
            yield frame({
              type: 'content',
              response_id: null,
              content: null,
              sequence: undefined,
            });
            yield frame({
              type: 'response_end',
              response_id: rid,
              sequence: 3,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await core.startMessageGeneration(client, get, set, 'chat-hx', 'q', null);

    expect(state().isStreaming).toBe(false);
    expect(state().error).toBeNull();
    // Only one connection was needed — terminal event was reached
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledTimes(1);
  });

  it('reconnects after a mid-stream throw and resumes from the last sequence', async () => {
    const { get, set, state } = makeStore();
    const rid = `resp-mt-${Date.now()}`;
    const streamCalls: Array<number | undefined> = [];
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => ({ execution_id: 'exec-mt' })),
        streamExecutionEvents: jest.fn(
          (_id: string, _sig: any, after?: number) => {
            streamCalls.push(after);
            if (streamCalls.length === 1) {
              return (async function* () {
                yield frame({
                  type: 'content',
                  response_id: rid,
                  sequence: 7,
                  content: 'partial',
                });
                throw new Error('proxy reset');
              })();
            }
            return (async function* () {
              yield frame({
                type: 'response_end',
                response_id: rid,
                sequence: 8,
                status: 'complete',
                metadata: {},
              });
            })();
          },
        ),
      },
    };

    // Backoff sleep is 1s — use fake timers to skip it.
    jest.useFakeTimers();
    const p = core.startMessageGeneration(client, get, set, 'chat-mt', 'q', null);
    await jest.advanceTimersByTimeAsync(2000);
    await p;

    expect(streamCalls).toEqual([undefined, 7]);
    expect(state().isStreaming).toBe(false);
    expect(state().error).toBeNull();
  });

  it('gives up after 5 reconnects with no progress', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => ({ execution_id: 'exec-gu' })),
        // Every connection ends cleanly with zero events → no progress.
        streamExecutionEvents: jest.fn(() => (async function* () {})()),
      },
    };

    jest.useFakeTimers();
    const p = core.startMessageGeneration(client, get, set, 'chat-gu', 'q', null);
    await jest.advanceTimersByTimeAsync(60000);
    await p;

    // Initial attempt + 5 reconnects
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledTimes(6);
    expect(state().isStreaming).toBe(false);
    // Giving up is not a user-facing error — resume happens on next load
    expect(state().error).toBeNull();
  });

  it('stop before the execution id exists cancels the eventual execution (#615)', async () => {
    const { get, set, state } = makeStore();
    const rid = `resp-sb-${Date.now()}`;
    let releaseSubmit: (v: { execution_id: string }) => void;
    const submitGate = new Promise<{ execution_id: string }>((resolve) => {
      releaseSubmit = resolve;
    });
    const cancelExecution = jest.fn(async () => ({}));
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(() => submitGate),
        cancelExecution,
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            // The authoritative cancelled terminal still arrives via SSE.
            yield frame({
              type: 'response_end',
              response_id: rid,
              sequence: 5,
              status: 'cancelled',
              metadata: {},
            });
          })(),
        ),
      },
    };

    const p = core.startMessageGeneration(client, get, set, 'chat-sb', 'q', null);
    await new Promise((r) => setTimeout(r, 0));

    // Stop pressed while submitExecution is still in flight: the control has
    // no execution id yet — only cancelRequested is set.
    const control = sseAbort.getStreamControl('chat-sb');
    expect(control).not.toBeNull();
    expect(control!.executionId).toBeNull();
    expect(control!.phase).toBe('submitting');
    control!.cancelRequested = true; // what interruptChat does pre-id

    // Nothing was cancelled with an empty id and the stream wasn't aborted.
    expect(cancelExecution).not.toHaveBeenCalled();
    expect(control!.abortController.signal.aborted).toBe(false);

    // Submission returns → the SAME control is updated with the real id and
    // the deferred cancel fires against it immediately.
    releaseSubmit!({ execution_id: 'exec-sb' });
    await p;

    expect(cancelExecution).toHaveBeenCalledWith('exec-sb');
    // SSE stayed open through cancellation and delivered the terminal event.
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalled();
    expect(state().isStreaming).toBe(false);
    // Finalizer compare-and-cleared its own control.
    expect(sseAbort.getStreamControl('chat-sb')).toBeNull();
  });

  it('a replacement stream control is not deleted by the old stream finalizer (#615)', async () => {
    const { get, set } = makeStore();
    const rid = `resp-rc-${Date.now()}`;
    let finishFirstStream: () => void;
    const firstStreamGate = new Promise<void>((resolve) => {
      finishFirstStream = resolve;
    });
    const client: any = {
      entmoot: {
        submitExecution: jest
          .fn()
          .mockResolvedValueOnce({ execution_id: 'exec-old' })
          .mockResolvedValueOnce({ execution_id: 'exec-new' }),
        streamExecutionEvents: jest.fn((id: string) => {
          if (id === 'exec-old') {
            return (async function* () {
              await firstStreamGate;
              yield frame({
                type: 'response_end',
                response_id: rid,
                sequence: 1,
                status: 'complete',
                metadata: {},
              });
            })();
          }
          // Second stream: stays open (never yields terminal here).
          return (async function* () {
            yield frame({
              type: 'content',
              response_id: `${rid}-2`,
              sequence: 1,
              content: 'x',
            });
            await new Promise(() => {}); // hold open
          })();
        }),
        getExecutionStatus: jest.fn(async () => ({ status: 'running' })),
      },
    };

    const first = core.startMessageGeneration(client, get, set, 'chat-rc', 'q1', null);
    await new Promise((r) => setTimeout(r, 0));
    expect(sseAbort.getStreamControl('chat-rc')!.executionId).toBe('exec-old');

    // A second generation replaces the chat's control while the first stream
    // is still unwinding.
    void core.startMessageGeneration(client, get, set, 'chat-rc', 'q2', null);
    await new Promise((r) => setTimeout(r, 0));
    expect(sseAbort.getStreamControl('chat-rc')!.executionId).toBe('exec-new');

    // First stream finishes; its finalizer must NOT delete exec-new's control.
    finishFirstStream!();
    await first;
    expect(sseAbort.getStreamControl('chat-rc')).not.toBeNull();
    expect(sseAbort.getStreamControl('chat-rc')!.executionId).toBe('exec-new');
  });

  it('exits quietly on abort without setting an error', async () => {
    const { get, set, state } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn(async () => ({ execution_id: 'exec-ab' })),
        streamExecutionEvents: jest.fn((_id: string, signal: AbortSignal) =>
          (async function* () {
            yield frame({
              type: 'content',
              response_id: `resp-ab-${Date.now()}`,
              sequence: 1,
              content: 'thinking…',
            });
            // Block until aborted, then throw like fetch/SSE would.
            await new Promise((_resolve, reject) => {
              signal.addEventListener('abort', () =>
                reject(new DOMException('Aborted', 'AbortError')),
              );
            });
          })(),
        ),
      },
    };

    const p = core.startMessageGeneration(client, get, set, 'chat-ab', 'q', null);
    // Wait until the stream control exists, then abort it.
    await new Promise((r) => setTimeout(r, 0));
    const control = sseAbort.getStreamControl('chat-ab');
    expect(control).not.toBeNull();
    expect(control!.executionId).toBe('exec-ab');
    control!.abortController.abort();
    await p;

    expect(state().error).toBeNull();
    // Abort returns early — isStreaming is left for the abort caller to manage,
    // but the per-chat control must be released.
    expect(sseAbort.getStreamControl('chat-ab')).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// clearMessages
// ---------------------------------------------------------------------------

describe('clearMessages', () => {
  it('resets message state but preserves chats', () => {
    const chats = [{ chat_id: 'c1' }, { chat_id: 'c2' }];
    const { set, state } = makeStore({
      chats,
      messages: { a: msg({ message_id: 'a' }) },
      messagesByChat: { c1: ['a'] },
      activeMessagePath: { c1: ['a'] },
      isStreaming: true,
      currentStreamingId: 'a',
      pendingChatId: 'c1',
      error: 'stale error',
    });

    core.clearMessages(set);

    const s = state();
    expect(s.messages).toEqual({});
    expect(s.messagesByChat).toEqual({});
    expect(s.activeMessagePath).toEqual({});
    expect(s.isStreaming).toBe(false);
    expect(s.currentStreamingId).toBeNull();
    expect(s.pendingChatId).toBeNull();
    expect(s.error).toBeNull();
    expect(s.chats).toBe(chats);
  });
});
