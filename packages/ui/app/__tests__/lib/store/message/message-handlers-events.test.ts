/**
 * Behavioral contract of lib/store/message/message-handlers.ts
 * (complements message-handlers-timeline.test.ts, which covers the four
 * timeline CRUD helpers in isolation).
 *
 * CONTRACT (derived from exports, types, and call sites):
 *
 * - withReplay/isReplaying: isReplaying() is true only while the callback
 *   passed to withReplay runs, including when the callback throws.
 *
 * - replayPersistedEvents(get, set, events): re-dispatches persisted parts as
 *   side-effect-only handlers. tool_return repopulates messageMetadata and
 *   artifact stubs WITHOUT live effects (no viewport auto-open); citation
 *   repopulates the citation store with a STABLE fallback id (idempotent
 *   across repeated replays) and the chat sidebar map; document populates
 *   chatDocuments (deduped by document_id). A throwing event must not stop
 *   later events from replaying.
 *
 * - handleStreamingEvent(get, set, event): drops exact duplicate events
 *   (same id), drops events whose sequence <= last seen sequence for that
 *   response (and records new sequences), appends non-ui_action events to
 *   the per-response event timeline, dispatches ui_action events to the UI
 *   action handler, appends an app notification for error events and
 *   status=error events, routes documents/citations to chatDocuments/
 *   chatCitations when a chat is resolvable, dispatches to the
 *   convention-named handler (onXxxEvent), and falls back to
 *   onUnknownEventType (which archives the event in messageMetadata)
 *   when no handler exists. A throwing handler must not propagate.
 *
 * - onContentEvent: appends content to the target message (or the current
 *   streaming message when response_id missing); increments bufferStats;
 *   ignores events with no content or no resolvable target.
 *
 * - onResponseStartEvent: fresh path swaps the optimistic temp message for
 *   the server request/response pair, sets the active path (replacing the
 *   tail after the parent for regenerations), clears pending state, tracks
 *   activeGenerations, and drains buffered content/document events; resume
 *   path (no pendingChatId) creates only the response message and splices
 *   it after the request in the active path; missing pending state and no
 *   response_id is a no-op.
 *
 * - onResponseEndEvent: marks the message complete (or error, without
 *   clobbering an existing error), stores usage stats, persists the active
 *   leaf, clears streaming/active-generation tracking.
 *
 * - onErrorEvent: extracts error info from either an ErrorEvent shape or a
 *   generic {error} object, stamps the target message with status error +
 *   eventData, adds an error event to the timeline, resets streaming state.
 *
 * - onStatusEvent: records messageStatus; the message itself is rendered as text;
 *   resume_complete is log-only; nothing parses the message or writes metadata.
 *
 * - onMetadataEvent: merges metadata into messageMetadata; a chat_title
 *   triggers the title animation for the response's chat.
 *
 * - onToolCallEvent: gated off during research phase; appends the call to
 *   the message's eventData/eventHistory when the message exists.
 *
 * - onToolReturnEvent: stores tool returns in messageMetadata (idempotent
 *   per tool_id) and surfaces *_SaveArtifact returns as persisted artifact
 *   stubs in the chat UI store (opening the artifacts viewport only live,
 *   not during replay).
 *
 * - onCitationEvent: adds citation (+ document when title/pointer present)
 *   to the citation store and pokes the message to re-render (live only).
 *
 * - onDocumentEvent: research-gated; adds the document to an existing
 *   message, otherwise buffers it (bounded to 10, flushed by a timeout).
 *
 * - onArtifactEvent / onUiActionEvent: add artifact to the chat UI store and
 *   ensure the artifacts viewport / forward the action to handleUIAction.
 *
 * - Scheduled-execution handlers: write lastActivity/lastProgress into the
 *   scheduled-tasks viewport's state; failed/timed_out completions append an
 *   app notification.
 *
 * - checkAndResumeActiveGenerations: no-op when a live stream exists for the
 *   chat; resumes locally-tracked generations for the chat; additionally
 *   resumes server-reported running executions for the chat (skipping ones
 *   already resumed locally); server discovery failures are swallowed.
 *
 * - resumeStream: debounced per response id (1s); asks the client for missed
 *   events from the last seen sequence (all events when the message is
 *   unknown, also resetting lastEventSequence); replays them through
 *   handleStreamingEvent (clearing the processed-event dedupe for that
 *   response first), guarding each event so one throwing handler does not
 *   abandon the rest; re-attaches to the live SSE stream when the snapshot
 *   had no terminal event, reconnecting from the last sequence when that
 *   stream drops (like startMessageGeneration); 404s are silent.
 *
 * - initializeHandlers: marks handlers initialized exactly once (respecting
 *   both the module registry and store state).
 *
 * - interruptChat (#615): requests cancellation of the chat's REAL execution
 *   and keeps the SSE stream open — response_end(status="cancelled") is the
 *   authoritative terminal. During submission (no execution id yet) it only
 *   sets cancelRequested; it never calls the cancel endpoint with an empty
 *   id, aborts the stream, clears the control, or completes the response.
 *   A failed cancel request shows a destructive toast, keeps the control,
 *   and allows Stop to be retried. interruptStream does the same for all
 *   active streams.
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
const mockToast = jest.fn();
jest.mock('@/components/ui/use-toast', () => ({
  toast: (...args: unknown[]) => mockToast(...args),
}));

import { MessageState } from '@/lib/store/message/message-types';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { useCitationStore } from '@/lib/store/citation-slice';
import { useViewportStore } from '@/lib/store/viewport-slice';
import {
  setStreamControl,
  getStreamControl,
  getAllActiveStreams,
  clearStreamState,
} from '@/lib/store/message/sse-abort';
import { waitFor } from '@testing-library/react';
import { onStreamingEvent } from '@/lib/store/message/streaming-event-bus';
import type { LayoutNode } from '@/lib/types/viewport-types';

import {
  isReplaying,
  withReplay,
  replayPersistedEvents,
  handleStreamingEvent,
  getEventTimeline,
  getEventsByType,
  addEventToTimeline,
  maybeSurfaceArtifactFromToolReturn,
  onToolReturnEvent,
  onContentEvent,
  onResponseStartEvent,
  onResponseEndEvent,
  onErrorEvent,
  onStatusEvent,
  onMetadataEvent,
  onToolCallEvent,
  onCitationEvent,
  onDocumentEvent,
  onArtifactEvent,
  onUiActionEvent,
  onReasoningEvent,
  onScheduledExecutionStartedEvent,
  onScheduledExecutionProgressEvent,
  onScheduledExecutionCompletedEvent,
  checkAndResumeActiveGenerations,
  resumeStream,
  initializeHandlers,
  interruptChat,
  interruptStream,
} from '@/lib/store/message/message-handlers';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

let uniq = 0;
const uid = (prefix: string) => `${prefix}-${Date.now()}-${uniq++}`;

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

interface FakeStore {
  get: () => MessageState;
  set: (
    updater:
      | Partial<MessageState>
      | ((s: MessageState) => Partial<MessageState>),
  ) => void;
  state: any;
  statusCalls: Array<[string, string]>;
  docsAdded: Array<[string, any]>;
}

function makeStore(initial: Partial<MessageState> = {}): FakeStore {
  const statusCalls: Array<[string, string]> = [];
  const docsAdded: Array<[string, any]> = [];
  const state: any = {
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    messageStatus: {},
    messageMetadata: {},
    usageStats: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { totalEvents: 0, bufferedEvents: 0, immediateEvents: 0 },
    researchProgress: {},
    eventTimeline: {},
    lastEventSequence: {},
    activeGenerations: new Set<string>(),
    activeGenerationChats: {},
    chatDocuments: {},
    chatCitations: {},
    chatMetadata: {},
    notifications: [],
    animatingTitles: {},
    chats: [],
    error: null,
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
    pendingOptimisticId: null,
    handlersInitialized: false,
    ...initial,
  };
  const get = () => state as MessageState;
  const set = (
    updater:
      | Partial<MessageState>
      | ((s: MessageState) => Partial<MessageState>),
  ) => {
    const partial =
      typeof updater === 'function' ? updater(state as MessageState) : updater;
    Object.assign(state, partial);
  };
  // Real-ish behaviors for store actions the handlers rely on
  state.appendToMessage = (id: string, delta: string) => {
    const m = state.messages[id];
    if (!m) return;
    const parts = [...m.parts];
    parts[0] = { ...parts[0], content: (parts[0].content || '') + delta };
    state.messages = { ...state.messages, [id]: { ...m, parts } };
  };
  state.updateMessageStatus = (id: string, status: string) => {
    statusCalls.push([id, status]);
    if (state.messages[id]) {
      state.messages = {
        ...state.messages,
        [id]: { ...state.messages[id], status },
      };
    }
  };
  state.addDocumentToMessage = (id: string, doc: any) => {
    docsAdded.push([id, doc]);
  };
  state.isMessageResearching = (id: string) =>
    state.researchProgress[id]?.isResearching ?? false;
  state.getResearchPhase = (id: string) =>
    state.researchProgress[id]?.phase ?? null;

  return { get, set, state, statusCalls, docsAdded };
}

function makeMessage(id: string, chatId: string, overrides: any = {}) {
  return {
    message_id: id,
    chat_id: chatId,
    parent_id: null,
    kind: 'response',
    parts: [{ part_kind: 'text', content: '', timestamp: '2026-01-01' }],
    timestamp: '2026-01-01',
    status: 'streaming',
    ...overrides,
  };
}

/** Events with explicit unique timestamps and NO sequence so the module-level
 *  dedupe sets never collide across tests. */
function ev(type: string, responseId: string, extra: any = {}): any {
  return {
    type,
    response_id: responseId,
    timestamp: `ts-${uid('t')}`,
    ...extra,
  };
}

const DEFAULT_LAYOUT: LayoutNode = {
  type: 'viewport',
  id: 'default',
  viewport: 'chat',
} as LayoutNode;

beforeEach(() => {
  clearStreamState();
  mockToast.mockClear();
  useChatUIStore.setState({
    floatingChatOpen: false,
    artifacts: [],
    activeArtifactId: null,
  });
  useCitationStore.getState().reset();
  useViewportStore.setState({
    layout: JSON.parse(JSON.stringify(DEFAULT_LAYOUT)),
    activeViewportId: null,
    maximizedViewportId: null,
  });
  window.localStorage.clear();
});

// ---------------------------------------------------------------------------
// withReplay / isReplaying
// ---------------------------------------------------------------------------

describe('withReplay / isReplaying', () => {
  it('is true only inside the callback', () => {
    expect(isReplaying()).toBe(false);
    let inside = false;
    withReplay(() => {
      inside = isReplaying();
    });
    expect(inside).toBe(true);
    expect(isReplaying()).toBe(false);
  });

  it('restores the flag when the callback throws', () => {
    expect(() =>
      withReplay(() => {
        throw new Error('boom');
      }),
    ).toThrow('boom');
    expect(isReplaying()).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// maybeSurfaceArtifactFromToolReturn
// ---------------------------------------------------------------------------

describe('maybeSurfaceArtifactFromToolReturn', () => {
  it('surfaces a SaveArtifact return as a persisted stub and opens the artifacts viewport (live)', () => {
    const respId = uid('resp');
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', respId, {
        tool_name: 'xylem_SaveArtifact',
        tool_id: 't1',
        result: { id: 'art-1', title: 'Report', mime_type: 'text/html' },
      }),
      { replay: false },
    );

    const artifacts = useChatUIStore.getState().artifacts;
    expect(artifacts).toHaveLength(1);
    expect(artifacts[0]).toMatchObject({
      id: 'art-1',
      title: 'Report',
      type: 'html',
      persisted: true,
      messageId: respId,
      content: '',
    });
    // Live path splits the layout to ensure an artifacts viewport exists
    expect(JSON.stringify(useViewportStore.getState().layout)).toContain(
      '"viewport":"artifacts"',
    );
  });

  it('does NOT open the viewport during replay but still upserts the stub', () => {
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', uid('resp'), {
        tool_name: 'xylem_SaveArtifact',
        result: { id: 'art-2' },
      }),
      { replay: true },
    );
    expect(useChatUIStore.getState().artifacts).toHaveLength(1);
    // Title falls back to the id when missing
    expect(useChatUIStore.getState().artifacts[0].title).toBe('art-2');
    expect(JSON.stringify(useViewportStore.getState().layout)).not.toContain(
      '"viewport":"artifacts"',
    );
  });

  it('ignores non-SaveArtifact tools and malformed results', () => {
    const respId = uid('resp');
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', respId, { tool_name: 'SomeOtherTool', result: { id: 'x' } }),
      { replay: false },
    );
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', respId, { tool_name: 'a_SaveArtifact', result: null }),
      { replay: false },
    );
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', respId, { tool_name: 'a_SaveArtifact', result: ['arr'] }),
      { replay: false },
    );
    maybeSurfaceArtifactFromToolReturn(
      ev('tool_return', respId, { tool_name: 'a_SaveArtifact', result: { id: 42 } }),
      { replay: false },
    );
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// onToolReturnEvent
// ---------------------------------------------------------------------------

describe('onToolReturnEvent', () => {
  it('stores tool returns in messageMetadata and is idempotent per tool_id', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');
    const event = ev('tool_return', respId, {
      tool_name: 'calc',
      tool_id: 'tool-1',
      result: { answer: 42 },
    });

    onToolReturnEvent(get, set, event);
    onToolReturnEvent(get, set, event); // replayed part — must not duplicate

    const returns = state.messageMetadata[respId].toolReturns;
    expect(returns).toHaveLength(1);
    expect(returns[0]).toEqual({
      tool_name: 'calc',
      tool_id: 'tool-1',
      result: { answer: 42 },
    });
  });

  it('accumulates distinct tool_ids', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');
    onToolReturnEvent(get, set, ev('tool_return', respId, { tool_name: 'a', tool_id: 't1', result: 1 }));
    onToolReturnEvent(get, set, ev('tool_return', respId, { tool_name: 'b', tool_id: 't2', result: 2 }));
    expect(state.messageMetadata[respId].toolReturns).toHaveLength(2);
  });

  it('is a no-op without response_id', () => {
    const { get, set, state } = makeStore();
    onToolReturnEvent(get, set, ev('tool_return', '', { tool_name: 'x', tool_id: 't', result: 1 }));
    expect(Object.keys(state.messageMetadata)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// replayPersistedEvents
// ---------------------------------------------------------------------------

describe('replayPersistedEvents', () => {
  it('replays tool_return, citation and document parts idempotently with replay semantics', () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
    });

    const events = [
      ev('tool_return', respId, {
        tool_name: 'sandbox_SaveArtifact',
        tool_id: 'ta',
        result: { id: 'replay-art', title: 'A', mime_type: 'text/markdown' },
      }),
      ev('citation', respId, {
        citation_id: `cit-${respId}`,
        document_id: 'doc-1',
        text: 'quoted',
        document_title: 'Doc One',
        document_pointer: 'https://x/doc1',
        sequence: 3,
      }),
      ev('document', respId, {
        document_id: 'doc-1',
        title: 'Doc One',
        pointer: 'https://x/doc1',
        mime_type: 'application/pdf',
      }),
    ];

    replayPersistedEvents(get, set, events as any);
    replayPersistedEvents(get, set, events as any); // second chat navigation

    // tool return deduped
    expect(state.messageMetadata[respId].toolReturns).toHaveLength(1);
    // artifact stub present, but no artifacts viewport auto-open (replay)
    expect(useChatUIStore.getState().artifacts).toHaveLength(1);
    expect(JSON.stringify(useViewportStore.getState().layout)).not.toContain(
      '"viewport":"artifacts"',
    );
    // citation store deduped by citation_id across replays
    const citations = useCitationStore.getState().getCitationsForResponse(respId);
    expect(citations).toHaveLength(1);
    expect(citations[0].citation_id).toBe(`cit-${respId}`);
    // sidebar maps deduped
    expect(state.chatCitations[chatId]).toHaveLength(1);
    expect(state.chatDocuments[chatId]).toHaveLength(1);
  });

  it('mints a STABLE fallback citation_id under replay (idempotent across chat navigations)', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    const citation = ev('citation', respId, {
      document_id: 'doc-stable',
      text: 'q',
      sequence: 7,
    });

    replayPersistedEvents(get, set, [citation] as any);
    replayPersistedEvents(get, set, [{ ...citation }] as any);

    const citations = useCitationStore.getState().getCitationsForResponse(respId);
    expect(citations).toHaveLength(1);
    expect(citations[0].citation_id).toBe(`citation-${respId}-doc-stable-7`);
  });

  it('continues past a throwing event', () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
    });

    const bad: any = ev('tool_return', respId, {});
    Object.defineProperty(bad, 'tool_name', {
      get() {
        throw new Error('corrupt part');
      },
    });
    const good = ev('document', respId, {
      document_id: 'doc-ok',
      title: 'Fine',
      pointer: 'p',
      mime_type: 'application/pdf',
    });

    expect(() => replayPersistedEvents(get, set, [bad, good] as any)).not.toThrow();
    expect(state.chatDocuments[chatId]).toHaveLength(1);
    expect(isReplaying()).toBe(false);
  });

  it('ignores event types outside the whitelist', () => {
    const { get, set, state } = makeStore();
    replayPersistedEvents(get, set, [ev('content', uid('resp'), { content: 'hi' })] as any);
    expect(state.bufferStats.totalEvents).toBe(0);
    expect(Object.keys(state.eventTimeline)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// handleStreamingEvent — dedupe, timeline, routing, dispatch
// ---------------------------------------------------------------------------

describe('handleStreamingEvent', () => {
  it('adds events to the timeline and dispatches to the type handler', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });

    handleStreamingEvent(get, set, ev('content', respId, { content: 'Hello' }));

    expect(state.eventTimeline[respId].events).toHaveLength(1);
    expect(state.eventTimeline[respId].latestEventByType.content.content).toBe('Hello');
    // the content handler appended to the message
    expect(state.messages[respId].parts[0].content).toBe('Hello');
  });

  it('skips exact duplicate events (same id)', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });
    const event = ev('content', respId, { content: 'once' });

    handleStreamingEvent(get, set, event);
    handleStreamingEvent(get, set, { ...event }); // identical id fields

    expect(state.eventTimeline[respId].events).toHaveLength(1);
    expect(state.messages[respId].parts[0].content).toBe('once');
  });

  it('drops events with sequence <= last seen and records new sequences', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });

    handleStreamingEvent(get, set, ev('content', respId, { content: 'A', sequence: 5 }));
    expect(state.lastEventSequence[respId]).toBe(5);

    // equal sequence → dropped
    handleStreamingEvent(get, set, ev('content', respId, { content: 'B', sequence: 5 }));
    // lower sequence → dropped
    handleStreamingEvent(get, set, ev('content', respId, { content: 'C', sequence: 4 }));
    expect(state.messages[respId].parts[0].content).toBe('A');
    expect(state.eventTimeline[respId].events).toHaveLength(1);

    // higher sequence → processed
    handleStreamingEvent(get, set, ev('content', respId, { content: 'D', sequence: 6 }));
    expect(state.messages[respId].parts[0].content).toBe('AD');
    expect(state.lastEventSequence[respId]).toBe(6);
  });

  it('broadcasts deduplicated events on the streaming event bus', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    const seen: any[] = [];
    const off = onStreamingEvent('reasoning', (e) => seen.push(e));
    try {
      const event = ev('reasoning', respId, { text: 'hmm' });
      handleStreamingEvent(get, set, event);
      handleStreamingEvent(get, set, { ...event }); // duplicate not re-broadcast
      expect(seen).toHaveLength(1);
      expect(seen[0].text).toBe('hmm');
    } finally {
      off();
    }
  });

  it('dispatches ui_action events to the UI action handler without adding them to the timeline', async () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');

    handleStreamingEvent(
      get,
      set,
      ev('ui_action', respId, {
        action: 'ensure_viewport',
        params: { viewport_type: 'explorer' },
      }),
    );

    expect(state.eventTimeline[respId]).toBeUndefined();
    // Application is async (per-execution promise queue, #529)
    await flush();
    expect(JSON.stringify(useViewportStore.getState().layout)).toContain(
      '"viewport":"explorer"',
    );
  });

  it('creates an app notification for error events', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });

    handleStreamingEvent(
      get,
      set,
      ev('error', respId, { error_type: 'runtime', message: 'exploded' }),
    );

    expect(state.notifications).toHaveLength(1);
    expect(state.notifications[0]).toMatchObject({
      eventType: 'error',
      responseId: respId,
      message: 'Error: exploded',
      read: false,
    });
    // and the error handler ran
    expect(state.messages[respId].status).toBe('error');
  });

  it('creates an app notification for status=error events (with message suffix)', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore();

    handleStreamingEvent(
      get,
      set,
      ev('status', respId, { status: 'error', message: '"bad"' }),
    );
    expect(state.notifications).toHaveLength(1);
    expect(state.notifications[0].message).toBe('Status: error: "bad"');

    // non-error status → no notification
    handleStreamingEvent(get, set, ev('status', respId, { status: 'working' }));
    expect(state.notifications).toHaveLength(1);
  });

  it('routes document events to chatDocuments (chat resolved via the message)', () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: {
        [respId]: makeMessage(respId, chatId),
      } as any,
      researchProgress: {
        [respId]: { isResearching: false, phase: 'complete', completedAt: null, totalPhases: 1 },
      } as any,
    });

    handleStreamingEvent(
      get,
      set,
      ev('document', respId, {
        document_id: 'doc-r',
        title: 'Routed',
        pointer: 'p',
        mime_type: 'application/pdf',
      }),
    );
    expect(state.chatDocuments[chatId]).toHaveLength(1);
    expect(state.chatDocuments[chatId][0].document_id).toBe('doc-r');
  });

  it('does not route to chat context when no chat can be resolved', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');
    handleStreamingEvent(
      get,
      set,
      ev('document', respId, {
        document_id: 'doc-x',
        title: 'Orphan',
        pointer: 'p',
        mime_type: 'application/pdf',
      }),
    );
    expect(Object.keys(state.chatDocuments)).toHaveLength(0);
  });

  it('routes citation events with document info to chatCitations via event chat_id', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');
    const chatId = uid('chat');
    const cid = `cit-${respId}`;

    const citation = ev('citation', respId, {
      chat_id: chatId,
      document_id: 'doc-c',
      citation_id: cid,
      text: 't',
      document_title: 'T',
    });
    handleStreamingEvent(get, set, citation);
    expect(state.chatCitations[chatId]).toHaveLength(1);

    // second event, same citation_id → deduped in sidebar
    handleStreamingEvent(get, set, { ...citation, timestamp: `ts-${uid('t')}` });
    expect(state.chatCitations[chatId]).toHaveLength(1);
  });

  it('archives unknown event types in messageMetadata', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');

    handleStreamingEvent(get, set, ev('mystery_signal', respId, { payload: 1 }));

    const unknown = state.messageMetadata[respId].unknownEvents;
    expect(unknown.mystery_signal).toHaveLength(1);
    expect(unknown.mystery_signal[0].payload).toBe(1);
    // and the raw event still landed in the timeline
    expect(state.eventTimeline[respId].eventsByType.mystery_signal).toHaveLength(1);
  });

  it('prunes the processed-event set after 1000 events, letting old ids through again', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');
    const first = ev('reasoning', respId, { text: 'first' });

    handleStreamingEvent(get, set, first);
    expect(state.eventTimeline[respId].events).toHaveLength(1);

    // Blow past the 1000-entry cap so `first`'s id is pruned
    for (let i = 0; i < 1001; i++) {
      handleStreamingEvent(get, set, ev('reasoning', uid('fill'), { text: `${i}` }));
    }

    handleStreamingEvent(get, set, { ...first });
    expect(state.eventTimeline[respId].events).toHaveLength(2);
  });
});

// ---------------------------------------------------------------------------
// Timeline helpers (defaults not covered by the sibling timeline test file)
// ---------------------------------------------------------------------------

describe('timeline helper defaults', () => {
  it('getEventTimeline returns null and getEventsByType returns [] when missing', () => {
    const { get, set } = makeStore();
    expect(getEventTimeline(get, 'nope')).toBeNull();
    expect(getEventsByType(get, 'nope', 'content')).toEqual([]);

    const respId = uid('resp');
    addEventToTimeline(get, set, ev('content', respId, { content: 'x' }));
    expect(getEventsByType(get, respId, 'status')).toEqual([]);
    expect(getEventsByType(get, respId, 'content')).toHaveLength(1);
  });
});

// ---------------------------------------------------------------------------
// onContentEvent
// ---------------------------------------------------------------------------

describe('onContentEvent', () => {
  it('appends to an existing message and updates buffer stats', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });

    onContentEvent(get, set, ev('content', respId, { content: 'Hi ' }) as any);
    onContentEvent(get, set, ev('content', respId, { content: 'there' }) as any);

    expect(state.messages[respId].parts[0].content).toBe('Hi there');
    expect(state.bufferStats.totalEvents).toBe(2);
    expect(state.bufferStats.immediateEvents).toBe(2);
  });

  it('falls back to currentStreamingId when response_id missing', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      currentStreamingId: respId,
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });
    onContentEvent(get, set, ev('content', '', { content: 'fallback' }) as any);
    expect(state.messages[respId].parts[0].content).toBe('fallback');
  });

  it('ignores events with no content or no target', () => {
    const { get, set, state } = makeStore();
    onContentEvent(get, set, ev('content', uid('resp'), { content: '' }) as any);
    onContentEvent(get, set, ev('content', '', { content: 'lost' }) as any);
    expect(state.bufferStats.totalEvents).toBe(0);
  });

  it('still attempts append (defensively) when the message does not exist yet', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore();
    onContentEvent(get, set, ev('content', respId, { content: 'early' }) as any);
    // no crash, stats incremented, no message materialized
    expect(state.bufferStats.immediateEvents).toBe(1);
    expect(state.messages[respId]).toBeUndefined();
  });

  it('worker content (source_id set) is not merged into the lead message (#609)', () => {
    // The lead response exists and already holds text. A content event tagged
    // with a source_id belongs to a spawned worker's sub-stream — it renders
    // inside its own section from the timeline and MUST NOT accumulate into
    // the lead's parts[0].content (copy-to-clipboard / timeline-less fallback).
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: {
        [respId]: makeMessage(respId, uid('chat'), {
          parts: [{ part_kind: 'text', content: 'lead ', timestamp: 'ts-0' }],
        }),
      } as any,
    });

    onContentEvent(
      get,
      set,
      ev('content', respId, {
        content: 'worker chatter',
        source_id: 'researcher#1',
      }) as any,
    );

    // Lead content unchanged; the early return also skips the stats bump.
    expect(state.messages[respId].parts[0].content).toBe('lead ');
    expect(state.bufferStats.totalEvents).toBe(0);
    expect(state.bufferStats.immediateEvents).toBe(0);

    // A subsequent lead-content event (no source_id) still appends normally.
    onContentEvent(get, set, ev('content', respId, { content: 'answer' }) as any);
    expect(state.messages[respId].parts[0].content).toBe('lead answer');
  });
});

// ---------------------------------------------------------------------------
// onResponseStartEvent
// ---------------------------------------------------------------------------

describe('onResponseStartEvent', () => {
  it('fresh generation: creates the request/response pair, swaps the optimistic message, tracks generation', () => {
    const chatId = uid('chat');
    const optimisticId = 'temp-1';
    const { get, set, state } = makeStore({
      pendingChatId: chatId,
      pendingContent: 'ask something',
      pendingParentId: null,
      pendingOptimisticId: optimisticId,
      error: 'stale error',
      messages: { [optimisticId]: makeMessage(optimisticId, chatId, { kind: 'request' }) } as any,
      messagesByChat: { [chatId]: [optimisticId] },
      activeMessagePath: { [chatId]: [optimisticId] },
    });

    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-fresh', {
        request_id: 'req-fresh',
        chat_id: chatId,
      }) as any,
    );

    expect(state.messages[optimisticId]).toBeUndefined();
    expect(state.messages['req-fresh']).toMatchObject({
      kind: 'request',
      status: 'complete',
      parts: [expect.objectContaining({ content: 'ask something' })],
    });
    expect(state.messages['resp-fresh']).toMatchObject({
      kind: 'response',
      status: 'streaming',
      parent_id: 'req-fresh',
    });
    expect(state.activeMessagePath[chatId]).toEqual(['req-fresh', 'resp-fresh']);
    expect(state.messagesByChat[chatId]).toEqual(['req-fresh', 'resp-fresh']);
    expect(state.pendingChatId).toBeNull();
    expect(state.pendingContent).toBeNull();
    expect(state.pendingOptimisticId).toBeNull();
    expect(state.error).toBeNull();
    expect(state.currentStreamingId).toBe('resp-fresh');
    expect(state.activeGenerations.has('resp-fresh')).toBe(true);
    expect(state.activeGenerationChats['resp-fresh']).toBe(chatId);
    expect(state.researchProgress['resp-fresh']).toMatchObject({
      isResearching: true,
      phase: 'start',
    });
  });

  it('regeneration: replaces the path tail after the parent', () => {
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      pendingChatId: chatId,
      pendingContent: [{ content: 'part', part_kind: 'text', timestamp: 'x' }],
      pendingParentId: 'parent-1',
      activeMessagePath: { [chatId]: ['root', 'parent-1', 'old-req', 'old-resp'] },
      messagesByChat: { [chatId]: ['root', 'parent-1', 'old-req', 'old-resp'] },
    });

    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-regen', {
        request_id: 'req-regen',
        chat_id: chatId,
      }) as any,
    );

    expect(state.activeMessagePath[chatId]).toEqual([
      'root',
      'parent-1',
      'req-regen',
      'resp-regen',
    ]);
    // array pendingContent is used verbatim as parts
    expect(state.messages['req-regen'].parts).toEqual([
      { content: 'part', part_kind: 'text', timestamp: 'x' },
    ]);
  });

  it('branch with unknown parent: appends the pair to the end of the path', () => {
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      pendingChatId: chatId,
      pendingContent: 'hello',
      pendingParentId: 'ghost-parent',
      activeMessagePath: { [chatId]: ['a', 'b'] },
    });

    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-b', { request_id: 'req-b', chat_id: chatId }) as any,
    );
    expect(state.activeMessagePath[chatId]).toEqual(['a', 'b', 'req-b', 'resp-b']);
  });

  it('is a no-op without pending state and without a response_id', () => {
    const { get, set, state } = makeStore();
    onResponseStartEvent(
      get,
      set,
      ev('response_start', '', { request_id: 'r', chat_id: 'c' }) as any,
    );
    expect(Object.keys(state.messages)).toHaveLength(0);
  });

  it('resume: creates only the response message, spliced after the request in the path', () => {
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      activeMessagePath: { [chatId]: ['req-r', 'other'] },
      messagesByChat: { [chatId]: ['req-r'] },
    });

    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-r', { request_id: 'req-r', chat_id: chatId }) as any,
    );

    expect(state.messages['req-r']).toBeUndefined(); // no user message created
    expect(state.messages['resp-r']).toMatchObject({ kind: 'response', status: 'streaming' });
    expect(state.activeMessagePath[chatId]).toEqual(['req-r', 'resp-r']);
    expect(state.isStreaming).toBe(true);
    expect(state.currentStreamingId).toBe('resp-r');
  });

  it('resume with request not in path: appends both ids', () => {
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      activeMessagePath: { [chatId]: ['x'] },
    });
    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-r2', { request_id: 'req-r2', chat_id: chatId }) as any,
    );
    expect(state.activeMessagePath[chatId]).toEqual(['x', 'req-r2', 'resp-r2']);
  });

  it('drains buffered content and document events into the new response message', () => {
    const chatId = uid('chat');
    const timeoutId = setTimeout(() => {}, 60_000);
    const { get, set, state, docsAdded } = makeStore({
      pendingChatId: chatId,
      pendingContent: 'q',
      contentEventBuffer: {
        'resp-buf': [{ content: '早い' } as any, { content: '!' } as any],
      },
      documentEventBuffer: {
        'resp-buf': [{ title: 'BufferedDoc', document_id: 'bd' } as any],
      },
      bufferTimeouts: { 'resp-buf': timeoutId } as any,
    });

    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-buf', { request_id: 'req-buf', chat_id: chatId }) as any,
    );

    expect(state.messages['resp-buf'].parts[0].content).toBe('早い!');
    expect(docsAdded).toEqual([['resp-buf', expect.objectContaining({ title: 'BufferedDoc' })]]);
    expect(state.contentEventBuffer['resp-buf']).toBeUndefined();
    expect(state.documentEventBuffer['resp-buf']).toBeUndefined();
    expect(state.bufferTimeouts['resp-buf']).toBeUndefined();
  });

  it('warns but proceeds on chat_id mismatch', () => {
    const { get, set, state } = makeStore({
      pendingChatId: 'chat-A',
      pendingContent: 'q',
    });
    onResponseStartEvent(
      get,
      set,
      ev('response_start', 'resp-mm', { request_id: 'req-mm', chat_id: 'chat-B' }) as any,
    );
    // messages created under the event's chat_id
    expect(state.messages['resp-mm'].chat_id).toBe('chat-B');
  });
});

// ---------------------------------------------------------------------------
// onResponseEndEvent
// ---------------------------------------------------------------------------

describe('onResponseEndEvent', () => {
  it('marks the message complete, stores usage, persists the active leaf, clears generation tracking', () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      isStreaming: true,
      currentStreamingId: respId,
      activeGenerations: new Set([respId]),
      activeGenerationChats: { [respId]: chatId },
    });

    onResponseEndEvent(
      get,
      set,
      ev('response_end', respId, {
        status: 'complete',
        metadata: { usage: { input_tokens: 10 } },
      }) as any,
    );

    expect(state.messages[respId].status).toBe('complete');
    expect(state.usageStats[respId]).toEqual({ input_tokens: 10 });
    expect(state.isStreaming).toBe(false);
    expect(state.currentStreamingId).toBeNull();
    expect(state.activeGenerations.has(respId)).toBe(false);
    expect(state.activeGenerationChats[respId]).toBeUndefined();
    expect(window.localStorage.getItem(`activeLeaf:${chatId}`)).toBe(
      JSON.stringify(respId),
    );
  });

  it('error status marks error but does not clobber an existing detailed error', () => {
    const respA = uid('resp');
    const respB = uid('resp');
    const chatId = uid('chat');
    const { get, set, state, statusCalls } = makeStore({
      messages: {
        [respA]: makeMessage(respA, chatId),
        [respB]: makeMessage(respB, chatId, { status: 'error' }),
      } as any,
    });

    onResponseEndEvent(get, set, ev('response_end', respA, { status: 'error' }) as any);
    expect(state.messages[respA].status).toBe('error');

    statusCalls.length = 0;
    onResponseEndEvent(get, set, ev('response_end', respB, { status: 'error' }) as any);
    // already error → no updateMessageStatus call for respB
    expect(statusCalls).toEqual([]);
    expect(state.messages[respB].status).toBe('error');
  });

  it('cancelled status is terminal-distinct: marks cancelled, no completion toast (#615)', () => {
    const notification = jest.requireMock('@/lib/services/notification-service');
    notification.showResponseCompletedToast.mockClear();

    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      isStreaming: true,
      currentStreamingId: respId,
      activeGenerations: new Set([respId]),
      activeGenerationChats: { [respId]: chatId },
    });

    onResponseEndEvent(
      get,
      set,
      ev('response_end', respId, { status: 'cancelled', metadata: {} }) as any,
    );

    // Cancelled — never collapsed into optimistic completion.
    expect(state.messages[respId].status).toBe('cancelled');
    expect(notification.showResponseCompletedToast).not.toHaveBeenCalled();
    // Terminal cleanup still runs.
    expect(state.isStreaming).toBe(false);
    expect(state.activeGenerations.has(respId)).toBe(false);
  });

  it('incomplete status is kept as incomplete, not collapsed into complete', () => {
    const notification = jest.requireMock('@/lib/services/notification-service');
    notification.showResponseCompletedToast.mockClear();

    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      isStreaming: true,
      currentStreamingId: respId,
      activeGenerations: new Set([respId]),
      activeGenerationChats: { [respId]: chatId },
    });

    onResponseEndEvent(
      get,
      set,
      ev('response_end', respId, { status: 'incomplete', metadata: {} }) as any,
    );

    expect(state.messages[respId].status).toBe('incomplete');
    expect(state.isStreaming).toBe(false);
  });

  it('marks the owning stream control terminal so only its finalizer clears it (#615)', () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const client = makeClient();
    setStreamControl(chatId, {
      abortController: new AbortController(),
      executionId: respId,
      phase: 'cancelling',
      client,
    });
    const { get, set } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
    });

    onResponseEndEvent(
      get,
      set,
      ev('response_end', respId, { status: 'cancelled', metadata: {} }) as any,
    );

    // Control retained (finalizer owns removal) but flipped to terminal.
    expect(getStreamControl(chatId)).toMatchObject({ phase: 'terminal' });
  });
});

// ---------------------------------------------------------------------------
// onErrorEvent
// ---------------------------------------------------------------------------

describe('onErrorEvent', () => {
  it('applies ErrorEvent details to the target message and resets streaming state', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      isStreaming: true,
      currentStreamingId: respId,
      pendingChatId: 'p',
      pendingContent: 'c',
      pendingParentId: 'pp',
    });

    onErrorEvent(
      get,
      set,
      ev('error', respId, {
        error_type: 'ValidationError',
        message: 'bad input',
        details: { field: 'x' },
      }) as any,
    );

    expect(state.messages[respId]).toMatchObject({
      status: 'error',
      eventType: 'error',
      eventData: {
        message: 'bad input',
        error_type: 'ValidationError',
        details: { field: 'x' },
      },
    });
    // timeline got a rendered error event
    expect(state.eventTimeline[respId].eventsByType.error).toHaveLength(1);
    expect(state.error).toBe('bad input');
    expect(state.isStreaming).toBe(false);
    expect(state.currentStreamingId).toBeNull();
    expect(state.pendingChatId).toBeNull();
    expect(state.pendingContent).toBeNull();
    expect(state.pendingParentId).toBeNull();
  });

  it('carries error_code into message state and the timeline event (!425 follow-up)', () => {
    // SESSION_UNRECOVERABLE says the failure belongs to the session, not the
    // turn — the renderer needs the code to say so, so it must survive the hop
    // from event to state.
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      isStreaming: true,
      currentStreamingId: respId,
    });

    onErrorEvent(
      get,
      set,
      ev('error', respId, {
        error_type: 'SessionError',
        message: 'I encountered an error processing your request.',
        error_code: 'SESSION_UNRECOVERABLE',
      }) as any,
    );

    expect(state.messages[respId].eventData).toMatchObject({
      error_type: 'SessionError',
      error_code: 'SESSION_UNRECOVERABLE',
    });
    expect(state.eventTimeline[respId].eventsByType.error[0]).toMatchObject({
      error_code: 'SESSION_UNRECOVERABLE',
    });
  });

  it('omits error_code when the event does not carry one', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      currentStreamingId: respId,
    });

    onErrorEvent(
      get,
      set,
      ev('error', respId, {
        error_type: 'ValidationError',
        message: 'bad input',
      }) as any,
    );

    expect(state.messages[respId].eventData).not.toHaveProperty('error_code');
    expect(state.eventTimeline[respId].eventsByType.error[0]).not.toHaveProperty(
      'error_code',
    );
  });

  it('extracts from a generic object with an error property, falling back to currentStreamingId', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      currentStreamingId: respId,
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
    });

    onErrorEvent(get, set, { type: 'error', error: 'nested boom' } as any);

    expect(state.messages[respId].status).toBe('error');
    expect(state.messages[respId].eventData.message).toBe('nested boom');
    expect(state.error).toBe('nested boom');
  });

  it('sets global error state even without a target message', () => {
    const { get, set, state } = makeStore();
    onErrorEvent(get, set, { type: 'error', error: 'orphan error' } as any);
    expect(state.error).toBe('orphan error');
    expect(Object.keys(state.messages)).toHaveLength(0);
  });

  it('worker error (source_id set) does not terminate the lead (#609/#615)', () => {
    // A failed spawn worker publishes its ErrorEvent through _publish_tagged
    // carrying the LEAD's response_id plus its own source_id, and spawn does
    // NOT crash the lead. So this must not flip the lead message to error,
    // stop streaming, or clear currentStreamingId — otherwise Stop becomes a
    // no-op (interruptChat bails on phase==='terminal') and the read loop
    // exits before the lead's real response_end.
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      isStreaming: true,
      currentStreamingId: respId,
    });

    onErrorEvent(
      get,
      set,
      ev('error', respId, {
        error_type: 'RuntimeError',
        message: 'worker blew up',
        source_id: 'researcher#1',
      }) as any,
    );

    // Lead message untouched; stream stays live.
    expect(state.messages[respId].status).not.toBe('error');
    expect(state.isStreaming).toBe(true);
    expect(state.currentStreamingId).toBe(respId);
    // Global error is not hijacked by the worker failure.
    expect(state.error).toBeFalsy();
  });
});

// ---------------------------------------------------------------------------
// onStatusEvent
// ---------------------------------------------------------------------------

describe('onStatusEvent', () => {
  it.each([
    ['a plain progress line', 'Waiting for training job train-42 (3/10 epochs)'],
    ['a JSON-looking message', JSON.stringify({ title: 'Planning route' })],
    ['malformed JSON', '{not-json'],
  ])('records the status of %s without parsing it or warning', (_, message) => {
    const respId = uid('resp');
    const { get, set, state } = makeStore();
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    try {
      onStatusEvent(
        get,
        set,
        ev('status', respId, { status: 'processing', message }) as any,
      );
      expect(state.messageStatus[respId]).toBe('processing');
      expect(state.messageMetadata[respId]).toBeUndefined();
      expect(warnSpy).not.toHaveBeenCalled();
    } finally {
      warnSpy.mockRestore();
    }
  });

  it('resume_complete is log-only (no state change)', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore();
    onStatusEvent(
      get,
      set,
      ev('status', respId, { status: 'resume_complete', events_sent: 4 }) as any,
    );
    expect(state.messageStatus[respId]).toBeUndefined();
  });

  it('ignores events without response_id', () => {
    const { get, set, state } = makeStore();
    onStatusEvent(get, set, ev('status', '', { status: 'x' }) as any);
    expect(Object.keys(state.messageStatus)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// onMetadataEvent
// ---------------------------------------------------------------------------

describe('onMetadataEvent', () => {
  it('merges metadata into messageMetadata', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messageMetadata: { [respId]: { existing: 1 } } as any,
    });
    onMetadataEvent(
      get,
      set,
      ev('metadata', respId, { metadata: { model: 'opus' } }) as any,
    );
    expect(state.messageMetadata[respId]).toEqual({ existing: 1, model: 'opus' });
  });

  it('a chat_title starts the title animation for the response message chat', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
    });

    onMetadataEvent(
      get,
      set,
      ev('metadata', respId, { metadata: { chat_title: 'Maritime Watch' } }) as any,
    );
    await flush(); // dynamic import of chat-slice

    expect(state.animatingTitles[chatId]).toBe('Maritime Watch');
    expect(state.messageMetadata[respId].chat_title).toBe('Maritime Watch');
  });

  it('does not animate when the response has no known chat', async () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore();
    onMetadataEvent(
      get,
      set,
      ev('metadata', respId, { metadata: { chat_title: 'Lost Title' } }) as any,
    );
    await flush();
    expect(Object.keys(state.animatingTitles)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// onToolCallEvent
// ---------------------------------------------------------------------------

describe('onToolCallEvent', () => {
  const completeResearch = (respId: string) => ({
    [respId]: {
      isResearching: false,
      phase: 'complete' as const,
      completedAt: 'x',
      totalPhases: 1,
    },
  });

  it('appends the call to the message eventData and eventHistory', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      researchProgress: completeResearch(respId) as any,
    });

    onToolCallEvent(
      get,
      set,
      ev('tool_call', respId, {
        tool_name: 'geocode',
        tool_id: 'tc-1',
        tool_args: { q: 'Odense' },
      }) as any,
    );
    onToolCallEvent(
      get,
      set,
      ev('tool_call', respId, {
        tool_name: 'buffer',
        tool_id: 'tc-2',
        tool_args: { m: 500 },
      }) as any,
    );

    const msg = state.messages[respId];
    expect(msg.eventType).toBe('tool_call');
    expect(msg.eventData.tool_name).toBe('buffer');
    expect(msg.eventData.tool_id).toBe('tc-2');
    expect(msg.eventData.tool_args).toEqual({ m: 500 });
    expect(msg.eventData.eventHistory.events).toHaveLength(2);
    expect(msg.eventData.eventHistory.events[0].data.tool_name).toBe('geocode');
    expect(msg.eventData.eventHistory.events[1].sequence).toBe(1);
  });

  it('skips tool calls while the message is researching', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      researchProgress: {
        [respId]: { isResearching: true, phase: 'searching', completedAt: null, totalPhases: 1 },
      } as any,
    });
    onToolCallEvent(
      get,
      set,
      ev('tool_call', respId, { tool_name: 't', tool_id: 'i', tool_args: {} }) as any,
    );
    expect(state.messages[respId].eventData).toBeUndefined();
  });

  it('is a no-op without response_id or when message missing', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      researchProgress: completeResearch(respId) as any,
    });
    onToolCallEvent(get, set, ev('tool_call', '', { tool_name: 't' }) as any);
    onToolCallEvent(
      get,
      set,
      ev('tool_call', respId, { tool_name: 't', tool_id: 'i', tool_args: {} }) as any,
    );
    expect(Object.keys(state.messages)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// onCitationEvent
// ---------------------------------------------------------------------------

describe('onCitationEvent', () => {
  it('adds the citation and document to the citation store and pokes the message (live)', () => {
    const respId = uid('resp');
    const { get, set, state } = makeStore({
      messages: {
        [respId]: makeMessage(respId, uid('chat'), {
          parts: [{ part_kind: 'text', content: 'body', timestamp: 'x' }],
        }),
      } as any,
    });

    onCitationEvent(
      get,
      set,
      ev('citation', respId, {
        citation_id: `c-${respId}`,
        document_id: 'doc-9',
        text: 'quote',
        page: 3,
        document_title: 'Atlas',
        document_pointer: 'https://x/atlas',
      }) as any,
    );

    const cites = useCitationStore.getState().getCitationsForResponse(respId);
    expect(cites).toHaveLength(1);
    expect(cites[0]).toMatchObject({
      citation_id: `c-${respId}`,
      document_id: 'doc-9',
      text: 'quote',
      page: 3,
    });
    expect(useCitationStore.getState().getDocumentById('doc-9')).toMatchObject({
      title: 'Atlas',
      pointer: 'https://x/atlas',
    });
    // live poke: appendToMessage(respId, '') keeps content intact
    expect(state.messages[respId].parts[0].content).toBe('body');
  });

  it('keeps the dataset, block and bbox of a resolved citation', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    const bbox = { left: 0.1, top: 0.2, width: 0.3, height: 0.04 };

    onCitationEvent(
      get,
      set,
      ev('citation', respId, {
        citation_id: `c-${respId}`,
        document_id: 'doc-9',
        text: 'quote',
        page: 4,
        dataset_id: 'chunks-1',
        block_id: 'blk-7',
        bbox,
      }) as any,
    );

    expect(
      useCitationStore.getState().getCitationsForResponse(respId)[0],
    ).toMatchObject({ dataset_id: 'chunks-1', block_id: 'blk-7', bbox });
  });

  it('generates a Date-based fallback id live and skips document add without doc info', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    onCitationEvent(
      get,
      set,
      ev('citation', respId, { document_id: 'doc-nofallback', text: 'q' }) as any,
    );
    const cites = useCitationStore.getState().getCitationsForResponse(respId);
    expect(cites).toHaveLength(1);
    expect(cites[0].citation_id).toMatch(new RegExp(`^citation-${respId}-\\d+$`));
    expect(useCitationStore.getState().getDocumentById('doc-nofallback')).toBeUndefined();
  });

  it('rejects citations missing response_id or document_id', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    onCitationEvent(get, set, ev('citation', '', { document_id: 'd' }) as any);
    onCitationEvent(get, set, ev('citation', respId, { text: 'no doc' }) as any);
    expect(useCitationStore.getState().getCitationsForResponse(respId)).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// onDocumentEvent
// ---------------------------------------------------------------------------

describe('onDocumentEvent', () => {
  const complete = (respId: string) =>
    ({
      [respId]: { isResearching: false, phase: 'complete', completedAt: 'x', totalPhases: 1 },
    }) as any;

  it('adds the document to an existing message', () => {
    const respId = uid('resp');
    const { get, set, docsAdded } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      researchProgress: complete(respId),
    });
    onDocumentEvent(
      get,
      set,
      ev('document', respId, { document_id: 'd1', title: 'Doc', pointer: 'p', mime_type: 'application/pdf' }) as any,
    );
    expect(docsAdded).toEqual([[respId, expect.objectContaining({ document_id: 'd1' })]]);
  });

  it('skips document events during the research phase', () => {
    const respId = uid('resp');
    const { get, set, state, docsAdded } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      researchProgress: {
        [respId]: { isResearching: true, phase: 'searching', completedAt: null, totalPhases: 1 },
      } as any,
    });
    onDocumentEvent(get, set, ev('document', respId, { document_id: 'd', title: 't' }) as any);
    expect(docsAdded).toEqual([]);
    expect(state.documentEventBuffer[respId]).toBeUndefined();
  });

  it('is a no-op without response_id', () => {
    const { get, set, docsAdded, state } = makeStore();
    onDocumentEvent(get, set, ev('document', '', { document_id: 'd' }) as any);
    expect(docsAdded).toEqual([]);
    expect(Object.keys(state.documentEventBuffer)).toHaveLength(0);
  });

  it('buffers events for unknown messages, bounds the buffer at 10, and flushes on timeout', () => {
    jest.useFakeTimers();
    try {
      const respId = uid('resp');
      const { get, set, state } = makeStore({ researchProgress: complete(respId) });

      for (let i = 0; i < 11; i++) {
        onDocumentEvent(
          get,
          set,
          ev('document', respId, { document_id: `d${i}`, title: `t${i}` }) as any,
        );
      }

      const buffer = state.documentEventBuffer[respId];
      expect(buffer).toHaveLength(10); // oldest evicted
      expect(buffer[0].document_id).toBe('d1');
      expect(state.bufferStats.bufferedEvents).toBe(11);
      expect(state.bufferTimeouts[respId]).toBeDefined();

      jest.advanceTimersByTime(150);
      expect(state.documentEventBuffer[respId]).toBeUndefined();
      expect(state.bufferTimeouts[respId]).toBeUndefined();
    } finally {
      jest.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// onArtifactEvent / onUiActionEvent / onReasoningEvent
// ---------------------------------------------------------------------------

describe('onArtifactEvent', () => {
  it('adds the artifact to the chat UI store and ensures the artifacts viewport', () => {
    const respId = uid('resp');
    const { get, set } = makeStore();
    onArtifactEvent(
      get,
      set,
      ev('artifact', respId, {
        artifact_id: 'af-1',
        title: 'Chart',
        content: '<svg/>',
        artifact_type: 'svg',
        persisted: true,
      }) as any,
    );
    const arts = useChatUIStore.getState().artifacts;
    expect(arts).toHaveLength(1);
    expect(arts[0]).toMatchObject({
      id: 'af-1',
      title: 'Chart',
      content: '<svg/>',
      type: 'svg',
      persisted: true,
      messageId: respId,
    });
    expect(JSON.stringify(useViewportStore.getState().layout)).toContain(
      '"viewport":"artifacts"',
    );
  });

  it('defaults title/content/type and ignores non-artifact events', () => {
    const { get, set } = makeStore();
    onArtifactEvent(get, set, ev('content', uid('resp'), { content: 'x' }) as any);
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);

    onArtifactEvent(
      get,
      set,
      ev('artifact', uid('resp'), { artifact_id: 'af-2' }) as any,
    );
    expect(useChatUIStore.getState().artifacts[0]).toMatchObject({
      id: 'af-2',
      title: 'Untitled',
      content: '',
      type: 'markdown',
      persisted: false,
    });
  });
});

describe('onUiActionEvent / onReasoningEvent', () => {
  it('forwards the action to handleUIAction', async () => {
    const { get, set } = makeStore();
    onUiActionEvent(
      get,
      set,
      ev('ui_action', uid('resp'), {
        action: 'ensure_viewport',
        params: { viewport_type: 'map' },
      }) as any,
    );
    // Application is async (per-execution promise queue, #529)
    await flush();
    expect(JSON.stringify(useViewportStore.getState().layout)).toContain(
      '"viewport":"map"',
    );
  });

  it('onReasoningEvent is intentionally a no-op on state', () => {
    const { get, set, state } = makeStore();
    onReasoningEvent(get, set as any, ev('reasoning', uid('resp'), { text: 'hm' }) as any);
    expect(Object.keys(state.messages)).toHaveLength(0);
    expect(Object.keys(state.messageMetadata)).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------
// Scheduled execution + alert handlers
// ---------------------------------------------------------------------------

describe('scheduled execution handlers', () => {
  const layoutWith = (viewport: string): LayoutNode =>
    ({
      type: 'split',
      id: 'root',
      direction: 'horizontal',
      ratio: 0.5,
      children: [
        { type: 'viewport', id: 'v1', viewport: 'chat' },
        { type: 'viewport', id: 'v2', viewport },
      ],
    }) as any;

  const viewportState = (viewport: string): any => {
    const find = (node: any): any =>
      node.type === 'viewport'
        ? node.viewport === viewport
          ? node
          : null
        : node.children.map(find).find(Boolean) || null;
    return find(useViewportStore.getState().layout)?.state;
  };

  it('started/progress events land in the scheduled-tasks viewport state', () => {
    useViewportStore.setState({ layout: layoutWith('scheduled-tasks') });
    const { get, set } = makeStore();
    const respId = uid('resp');

    onScheduledExecutionStartedEvent(
      get,
      set,
      ev('scheduled_execution_started', respId, {
        source_id: 'plan-1',
        execution_type: 'plan',
        workspace_id: 'ws-1',
      }) as any,
    );
    expect(viewportState('scheduled-tasks').lastActivity).toMatchObject({
      type: 'scheduled_execution_started',
      executionId: respId,
      sourceId: 'plan-1',
      executionType: 'plan',
      workspaceId: 'ws-1',
    });

    onScheduledExecutionProgressEvent(
      get,
      set,
      ev('scheduled_execution_progress', respId, {
        source_id: 'plan-1',
        step_id: 's2',
        status: 'running',
      }) as any,
    );
    expect(viewportState('scheduled-tasks').lastProgress).toMatchObject({
      executionId: respId,
      stepId: 's2',
      status: 'running',
    });
  });

  it('completed with failure/timeout appends a notification; success does not', () => {
    useViewportStore.setState({ layout: layoutWith('scheduled-tasks') });
    const { get, set, state } = makeStore();

    onScheduledExecutionCompletedEvent(
      get,
      set,
      ev('scheduled_execution_completed', uid('r'), {
        source_id: 'plan-ok',
        status: 'complete',
        duration_ms: 5,
      }) as any,
    );
    expect(state.notifications).toHaveLength(0);
    expect(viewportState('scheduled-tasks').lastActivity).toMatchObject({
      type: 'scheduled_execution_completed',
      status: 'complete',
      durationMs: 5,
    });

    onScheduledExecutionCompletedEvent(
      get,
      set,
      ev('scheduled_execution_completed', uid('r'), {
        source_id: 'plan-f',
        status: 'failed',
      }) as any,
    );
    onScheduledExecutionCompletedEvent(
      get,
      set,
      ev('scheduled_execution_completed', uid('r'), { status: 'timed_out' }) as any,
    );

    expect(state.notifications).toHaveLength(2);
    expect(state.notifications[0].message).toBe('Plan execution failed (plan-f)');
    expect(state.notifications[1].message).toBe('Plan execution timed out (unknown)');
    expect(state.notifications.every((n: any) => n.read === false)).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// initializeHandlers
// ---------------------------------------------------------------------------

describe('initializeHandlers', () => {
  it('respects store-level initialization, then marks via the module registry exactly once', () => {
    // Store already initialized (registry still fresh) → skip, no set
    const a = makeStore({ handlersInitialized: true });
    initializeHandlers(a.get, a.set);
    expect(a.state.handlersInitialized).toBe(true);

    // Fresh store → initializes and marks
    const b = makeStore();
    initializeHandlers(b.get, b.set);
    expect(b.state.handlersInitialized).toBe(true);

    // Registry now initialized → subsequent stores skip
    const c = makeStore();
    initializeHandlers(c.get, c.set);
    expect(c.state.handlersInitialized).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// interruptChat / interruptStream
// ---------------------------------------------------------------------------

function makeClient(overrides: any = {}) {
  return {
    entmoot: {
      cancelExecution: jest.fn(() => Promise.resolve()),
      listExecutions: jest.fn(() => Promise.resolve({ items: [] })),
      resumeExecutionEvents: jest.fn(() => Promise.resolve([])),
      streamExecutionEvents: jest.fn(async function* () {}),
      ...overrides,
    },
  } as any;
}

describe('interruptChat (#615)', () => {
  it('requests cancellation of the real execution and keeps the stream open', () => {
    const chatId = uid('chat');
    const respId = uid('resp');
    const client = makeClient();
    const abortController = new AbortController();
    setStreamControl(chatId, { abortController, executionId: 'exec-1', client });

    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      activeGenerations: new Set([respId]),
      activeGenerationChats: { [respId]: chatId },
    });

    interruptChat(chatId, get, set);

    // Cancel is requested against the REAL id...
    expect(client.entmoot.cancelExecution).toHaveBeenCalledWith('exec-1');
    // ...but the SSE stream stays open: no abort, control retained, no
    // optimistic completion — response_end(status="cancelled") owns terminal.
    expect(abortController.signal.aborted).toBe(false);
    expect(getStreamControl(chatId)).toMatchObject({ phase: 'cancelling' });
    expect(state.activeGenerations.has(respId)).toBe(true);
    expect(state.messages[respId].status).toBe('streaming');
  });

  it('during submission only sets cancelRequested — never cancels an empty id', () => {
    const chatId = uid('chat');
    const client = makeClient();
    const abortController = new AbortController();
    setStreamControl(chatId, {
      abortController,
      executionId: null,
      phase: 'submitting',
      client,
    });

    const { get, set } = makeStore();
    interruptChat(chatId, get, set);

    expect(client.entmoot.cancelExecution).not.toHaveBeenCalled();
    expect(abortController.signal.aborted).toBe(false);
    expect(getStreamControl(chatId)).toMatchObject({
      phase: 'submitting',
      cancelRequested: true,
    });
  });

  it('on cancel API failure keeps the control, reverts to streaming, and toasts', async () => {
    const chatId = uid('chat');
    const client = makeClient({
      cancelExecution: jest.fn(() => Promise.reject(new Error('gateway 502'))),
    });
    setStreamControl(chatId, {
      abortController: new AbortController(),
      executionId: 'exec-f',
      client,
    });
    const { get, set } = makeStore();

    interruptChat(chatId, get, set);
    expect(getStreamControl(chatId)).toMatchObject({ phase: 'cancelling' });
    await flush();

    // Retained + retryable
    expect(getStreamControl(chatId)).toMatchObject({
      phase: 'streaming',
      executionId: 'exec-f',
    });
    expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({ variant: 'destructive' }),
    );

    // Stop retried → cancel called again
    interruptChat(chatId, get, set);
    expect(client.entmoot.cancelExecution).toHaveBeenCalledTimes(2);
  });

  it('treats a 409 (already terminal) cancel failure as success — no toast, no revert', async () => {
    const chatId = uid('chat');
    const client = makeClient({
      cancelExecution: jest.fn(() => Promise.reject({ status: 409 })),
    });
    setStreamControl(chatId, {
      abortController: new AbortController(),
      executionId: 'exec-409',
      client,
    });
    const { get, set } = makeStore();

    interruptChat(chatId, get, set);
    await flush();

    expect(mockToast).not.toHaveBeenCalled();
    expect(getStreamControl(chatId)).toMatchObject({ phase: 'cancelling' });
  });

  it('is a no-op once the control is terminal', () => {
    const chatId = uid('chat');
    const client = makeClient();
    setStreamControl(chatId, {
      abortController: new AbortController(),
      executionId: 'exec-t',
      phase: 'terminal',
      client,
    });
    const { get, set } = makeStore();

    interruptChat(chatId, get, set);
    expect(client.entmoot.cancelExecution).not.toHaveBeenCalled();
  });

  it('is safe without an active stream control', () => {
    const chatId = uid('chat');
    const { get, set, state } = makeStore();
    expect(() => interruptChat(chatId, get, set)).not.toThrow();
    expect(state.activeGenerations.size).toBe(0);
  });
});

describe('interruptStream', () => {
  it('requests cancellation for every active stream without aborting them', () => {
    const chat1 = uid('chat');
    const chat2 = uid('chat');
    const chat3 = uid('chat');
    const client = makeClient();
    const ac1 = new AbortController();
    const ac2 = new AbortController();
    const ac3 = new AbortController();
    setStreamControl(chat1, { abortController: ac1, executionId: 'e1', client });
    setStreamControl(chat2, { abortController: ac2, executionId: 'e2', client });
    // Mid-submission stream: no id yet — must get cancelRequested, not a call.
    setStreamControl(chat3, {
      abortController: ac3,
      executionId: null,
      phase: 'submitting',
      client,
    });

    const { get, set } = makeStore();
    interruptStream(get, set);

    expect(client.entmoot.cancelExecution).toHaveBeenCalledWith('e1');
    expect(client.entmoot.cancelExecution).toHaveBeenCalledWith('e2');
    expect(client.entmoot.cancelExecution).toHaveBeenCalledTimes(2);
    expect(ac1.signal.aborted).toBe(false);
    expect(ac2.signal.aborted).toBe(false);
    // Streams remain registered until their terminal events arrive.
    expect(getAllActiveStreams().size).toBe(3);
    expect(getStreamControl(chat3)).toMatchObject({ cancelRequested: true });
  });
});

// ---------------------------------------------------------------------------
// resumeStream / checkAndResumeActiveGenerations
// ---------------------------------------------------------------------------

describe('resumeStream', () => {
  it('replays snapshot events through handleStreamingEvent and stops when the snapshot ended', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const events = [
      ev('content', respId, { content: 'resumed ', sequence: 1 }),
      ev('response_end', respId, { status: 'complete', sequence: 2 }),
    ];
    const client = makeClient({
      resumeExecutionEvents: jest.fn(() => Promise.resolve(events)),
    });
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      lastEventSequence: {},
    });

    resumeStream(client, respId, get, set);
    await flush();
    await flush();

    // message existed with lastSeq -1 → resume from beginning (undefined)
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith(respId, undefined);
    expect(state.messages[respId].parts[0].content).toBe('resumed ');
    expect(state.messages[respId].status).toBe('complete');
    // terminal event seen → no live re-subscribe
    expect(client.entmoot.streamExecutionEvents).not.toHaveBeenCalled();
  });

  it('debounces duplicate resume calls within 1s (StrictMode)', async () => {
    const respId = uid('resp');
    const client = makeClient();
    const { get, set } = makeStore();

    resumeStream(client, respId, get, set);
    resumeStream(client, respId, get, set);
    await flush();

    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledTimes(1);
  });

  it('resumes from the last known sequence when the message exists', async () => {
    const respId = uid('resp');
    const client = makeClient({
      resumeExecutionEvents: jest.fn(() =>
        Promise.resolve([ev('response_end', respId, { status: 'complete', sequence: 8 })]),
      ),
    });
    const { get, set } = makeStore({
      messages: { [respId]: makeMessage(respId, uid('chat')) } as any,
      lastEventSequence: { [respId]: 7 },
    });

    resumeStream(client, respId, get, set);
    await flush();
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith(respId, 7);
  });

  it('resets lastEventSequence and clears event dedupe when the message is unknown (fresh page load)', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const startEvent = ev('response_start', respId, {
      request_id: `req-${respId}`,
      chat_id: chatId,
      sequence: 0,
    });
    // Pre-poison the processed set with the exact event the server will replay
    const poison = makeStore({ lastEventSequence: { [respId]: 99 } });
    handleStreamingEvent(poison.get, poison.set, startEvent);

    const client = makeClient({
      resumeExecutionEvents: jest.fn(() =>
        Promise.resolve([
          startEvent,
          ev('content', respId, { content: 'revived', sequence: 1 }),
          ev('response_end', respId, { status: 'complete', sequence: 2 }),
        ]),
      ),
    });
    const { get, set, state } = makeStore({
      lastEventSequence: { [respId]: 99 }, // stale localStorage-restored value
    });

    resumeStream(client, respId, get, set);
    await flush();
    await flush();

    // all events from the beginning
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith(respId, undefined);
    // response_start recreated the message and content flowed in despite the
    // stale sequence and the previously-processed identical event id
    expect(state.messages[respId]).toBeDefined();
    expect(state.messages[respId].parts[0].content).toBe('revived');
    expect(state.messages[respId].status).toBe('complete');
  });

  it('re-attaches to the live SSE stream when the snapshot lacks a terminal event', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const snapshot = [ev('content', respId, { content: 'part1 ', sequence: 3 })];
    let controlDuringStream: any = null;
    const client = makeClient({
      resumeExecutionEvents: jest.fn(() => Promise.resolve(snapshot)),
      streamExecutionEvents: jest.fn(async function* () {
        controlDuringStream = getStreamControl(chatId);
        yield { data: ev('content', respId, { content: 'live2', sequence: 4 }) };
        yield { data: ev('response_end', respId, { status: 'complete', sequence: 5 }) };
      }),
    });
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      lastEventSequence: { [respId]: 2 },
    });

    resumeStream(client, respId, get, set);
    await flush();
    await flush();
    await flush();

    // re-subscribed from the max sequence in the snapshot, with the idle
    // watchdog armed so a dead connection is detected within the window
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledWith(
      respId,
      expect.any(AbortSignal),
      3,
      expect.objectContaining({ idleTimeoutMs: expect.any(Number) }),
    );
    // stream control registered during the live stream and cleared after
    expect(controlDuringStream).toMatchObject({ executionId: respId });
    expect(getStreamControl(chatId)).toBeNull();
    expect(state.messages[respId].parts[0].content).toBe('part1 live2');
  });

  it('re-attaches when the snapshot ends on a worker error, not a lead terminal (#609)', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const snapshot = [
      ev('content', respId, { content: 'part1 ', sequence: 2 }),
      ev('error', respId, { source_id: 'analyst#1', error: 'worker died', sequence: 3 }),
    ];
    const client = makeClient({
      resumeExecutionEvents: jest.fn(() => Promise.resolve(snapshot)),
      streamExecutionEvents: jest.fn(async function* () {
        yield { data: ev('response_end', respId, { status: 'complete', sequence: 4 }) };
      }),
    });
    const { get, set, state } = makeStore({
      messages: { [respId]: makeMessage(respId, chatId) } as any,
      lastEventSequence: { [respId]: 1 },
    });

    resumeStream(client, respId, get, set);

    // Completes only on the lead's live response_end, after re-attaching
    // from the worker error's sequence.
    await waitFor(() => expect(state.messages[respId].status).toBe('complete'));
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledWith(
      respId,
      expect.any(AbortSignal),
      3,
      expect.objectContaining({ idleTimeoutMs: expect.any(Number) }),
    );
  });

  it('silently ignores AbortError from the live stream and 404 from resume', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const client = makeClient({
        resumeExecutionEvents: jest.fn(() => Promise.resolve([])),

        streamExecutionEvents: jest.fn(async function* (): any {
          throw new DOMException('aborted', 'AbortError');
        }),
      });
      const { get, set } = makeStore({
        messages: { [respId]: makeMessage(respId, chatId) } as any,
      });
      resumeStream(client, respId, get, set);
      await flush();
      await flush();
      await flush();
      expect(getStreamControl(chatId)).toBeNull();
      expect(errorSpy).not.toHaveBeenCalled();

      // 404 resume → silent
      const client404 = makeClient({
        resumeExecutionEvents: jest.fn(() => Promise.reject({ status: 404 })),
      });
      const s2 = makeStore();
      resumeStream(client404, uid('resp'), s2.get, s2.set);
      await flush();
      expect(errorSpy).not.toHaveBeenCalled();

      // non-404 → logged
      const clientBad = makeClient({
        resumeExecutionEvents: jest.fn(() => Promise.reject(new Error('server down'))),
      });
      const s3 = makeStore();
      resumeStream(clientBad, uid('resp'), s3.get, s3.set);
      await flush();
      expect(errorSpy).toHaveBeenCalled();
    } finally {
      errorSpy.mockRestore();
    }
  });

  it('reconnects from the last sequence when the live stream drops', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    const afterSeqs: Array<number | undefined> = [];
    try {
      const client = makeClient({
        resumeExecutionEvents: jest.fn(() =>
          Promise.resolve([ev('content', respId, { content: 'a ', sequence: 3 })]),
        ),
        // Status unreachable: fall back to the plain reconnect budget.
        getExecutionStatus: jest.fn(() => Promise.reject(new Error('down'))),
        streamExecutionEvents: jest.fn(async function* (
          _id: string,
          _signal: AbortSignal,
          after?: number,
        ): any {
          afterSeqs.push(after);
          if (afterSeqs.length === 1) {
            yield { data: ev('content', respId, { content: 'b ', sequence: 4 }) };
            throw new Error('network reset');
          }
          yield { data: ev('content', respId, { content: 'c', sequence: 5 }) };
          yield { data: ev('response_end', respId, { status: 'complete', sequence: 6 }) };
        }),
      });
      const { get, set, state } = makeStore({
        messages: { [respId]: makeMessage(respId, chatId) } as any,
        lastEventSequence: { [respId]: 2 },
      });

      resumeStream(client, respId, get, set);

      await waitFor(() => expect(state.messages[respId].status).toBe('complete'), {
        timeout: 4000,
      });
      expect(afterSeqs).toEqual([3, 4]);
      expect(state.messages[respId].parts[0].content).toBe('a b c');
      expect(getStreamControl(chatId)).toBeNull();
    } finally {
      warnSpy.mockRestore();
    }
  });

  it('keeps replaying and re-attaches when one snapshot event handler throws', async () => {
    const respId = uid('resp');
    const chatId = uid('chat');
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const client = makeClient({
        resumeExecutionEvents: jest.fn(() =>
          Promise.resolve([
            ev('content', respId, { content: 'bad', sequence: 3 }),
            ev('content', respId, { content: 'good ', sequence: 4 }),
          ]),
        ),
        streamExecutionEvents: jest.fn(async function* () {
          yield { data: ev('content', respId, { content: 'live', sequence: 5 }) };
          yield { data: ev('response_end', respId, { status: 'complete', sequence: 6 }) };
        }),
      });
      const store = makeStore({
        messages: { [respId]: makeMessage(respId, chatId) } as any,
        lastEventSequence: { [respId]: 2 },
      });
      // The first state write (the "bad" event's) throws.
      let hasThrown = false;
      const set: typeof store.set = (update) => {
        if (!hasThrown) {
          hasThrown = true;
          throw new Error('handler blew up');
        }
        store.set(update);
      };

      resumeStream(client, respId, store.get, set);

      await waitFor(() =>
        expect(store.state.messages[respId].status).toBe('complete'),
      );
      expect(hasThrown).toBe(true);
      expect(store.state.messages[respId].parts[0].content).toBe('good live');
      expect(errorSpy).toHaveBeenCalledWith(
        'Streaming event handler failed:',
        expect.any(Error),
        expect.objectContaining({ content: 'bad' }),
      );
    } finally {
      errorSpy.mockRestore();
    }
  });
});

describe('checkAndResumeActiveGenerations', () => {
  it('does nothing when a live stream already exists for the chat', () => {
    const chatId = uid('chat');
    const client = makeClient();
    setStreamControl(chatId, {
      abortController: new AbortController(),
      executionId: 'e',
      client,
    });
    const { get, set, state } = makeStore({
      activeGenerations: new Set([uid('resp')]),
    });

    checkAndResumeActiveGenerations(client, chatId, get, set);

    expect(client.entmoot.resumeExecutionEvents).not.toHaveBeenCalled();
    expect(client.entmoot.listExecutions).not.toHaveBeenCalled();
    expect(state.activeGenerations.size).toBe(1); // untouched
  });

  it('resumes locally-tracked generations for this chat only', async () => {
    const chatId = uid('chat');
    const respMine = uid('resp');
    const respOther = uid('resp');
    const client = makeClient();
    const { get, set } = makeStore({
      activeGenerations: new Set([respMine, respOther]),
      activeGenerationChats: { [respMine]: chatId, [respOther]: uid('chat') },
    });

    checkAndResumeActiveGenerations(client, chatId, get, set);
    await flush();

    const calls = client.entmoot.resumeExecutionEvents.mock.calls.map((c: any[]) => c[0]);
    expect(calls).toContain(respMine);
    expect(calls).not.toContain(respOther);
  });

  it('resumes server-reported running executions, skipping locally-resumed and other-chat ones', async () => {
    const chatId = uid('chat');
    const localResp = uid('resp');
    const serverResp = uid('resp');
    const client = makeClient({
      listExecutions: jest.fn(() =>
        Promise.resolve({
          items: [
            { id: localResp, session_id: chatId }, // already resumed locally
            { id: serverResp, session_id: chatId }, // new — resume
            { id: uid('resp'), session_id: uid('chat') }, // other chat — skip
          ],
        }),
      ),
    });
    const { get, set } = makeStore({
      activeGenerations: new Set([localResp]),
      activeGenerationChats: { [localResp]: chatId },
    });

    checkAndResumeActiveGenerations(client, chatId, get, set);
    await flush();
    await flush();

    const calls = client.entmoot.resumeExecutionEvents.mock.calls.map((c: any[]) => c[0]);
    expect(calls).toEqual(expect.arrayContaining([localResp, serverResp]));
    expect(calls).toHaveLength(2);
    expect(client.entmoot.listExecutions).toHaveBeenCalledWith({
      status: 'running',
      limit: 50,
    });
  });

  it('survives server discovery failures (sync throw and rejection)', async () => {
    const chatId = uid('chat');
    const clientThrow = makeClient({
      listExecutions: jest.fn(() => {
        throw new Error('client not ready');
      }),
    });
    const s1 = makeStore();
    expect(() =>
      checkAndResumeActiveGenerations(clientThrow, chatId, s1.get, s1.set),
    ).not.toThrow();

    const clientReject = makeClient({
      listExecutions: jest.fn(() => Promise.reject(new Error('503'))),
    });
    const s2 = makeStore();
    checkAndResumeActiveGenerations(clientReject, uid('chat'), s2.get, s2.set);
    await flush();
    // no crash / no unhandled rejection
  });
});
