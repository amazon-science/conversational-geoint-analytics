/**
 * Contract under test — components/chat/chat.tsx (Chat container)
 *
 * Chat({ chatId?, onChatChange? }) orchestrates the chat viewport:
 *
 * - Message fetch/resume: when a real chatId is provided (not undefined and
 *   not 'new'), the store's fetchMessages(client, chatId) is invoked on
 *   mount, and checkAndResumeActiveGenerations(client, chatId) runs only
 *   AFTER the fetch resolves. Neither is called for undefined or 'new'.
 *
 * - Effective chat selection: with an explicit chatId, that chat's active
 *   message path is rendered. Without one, the component picks the chat
 *   whose LAST message in its active path has the most recent timestamp,
 *   ignoring chats with empty paths. If no chat has messages, no messages
 *   render and the ChatInput/DocumentSidebar receive an undefined chatId.
 *   When comparing, a chat whose last message is missing from the messages
 *   map loses to one whose last message exists.
 *
 * - Message rendering: each id in the active path renders exactly once
 *   (duplicated ids in the path are deduplicated); ids with no backing
 *   message object are skipped. kind === 'request' renders a UserMessage,
 *   anything else renders an AssistantMessage, in path order.
 *
 * - Streaming: only the assistant message whose message_id equals the
 *   chat's currently-streaming response id (from activeGenerationChats)
 *   gets isStreaming = true; streaming in ANOTHER chat never marks this
 *   chat's messages as streaming.
 *
 * - Wiring: ChatHeader always renders; ChatInput receives the effective
 *   chatId and the onChatChange callback verbatim; DocumentSidebar receives
 *   the effective chatId and the chat's documents from the store
 *   (empty array when none).
 *
 * - Input height: the message column reserves a 120px bottom margin until
 *   the input is measured (~100ms later), then adopts the measured height.
 *
 * - Render logging: rendering is silent on the console in EVERY build,
 *   including development — Chat re-renders once per streamed token.
 */

import React from 'react';
import { render, screen, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';

// ---------------------------------------------------------------------------
// Boundary mocks
// ---------------------------------------------------------------------------

// zustand message store — the store is the boundary for component tests.
// Real selectors (useChatDocuments/useIsChatStreaming/useStreamingMessageId)
// run against this mocked state.
let storeState: Record<string, any>;
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: Object.assign(
    jest.fn((selector?: (s: any) => any) =>
      typeof selector === 'function' ? selector(storeState) : storeState,
    ),
    { getState: jest.fn(() => storeState) },
  ),
}));

// SDK client boundary
const fakeClient = { __tag: 'fake-client' };
jest.mock('@fangorn/react', () => ({
  useFangorn: () => fakeClient,
}));

// Heavyweight child components: Chat is a pure container; its children each
// pull in large dependency trees (input store stack, auth, dropzone, event
// registry). Stub them to lightweight prop recorders so the tests constrain
// Chat's own orchestration contract.
jest.mock('@/components/chat/chat-header', () => ({
  ChatHeader: () => <div data-testid="chat-header" />,
}));

jest.mock('@/components/chat/input/chat-input', () => ({
  ChatInput: ({
    chatId,
    onChatChange,
  }: {
    chatId?: string;
    onChatChange?: (id: string) => void;
  }) => (
    <div data-testid="chat-input" data-chat-id={chatId ?? ''}>
      <button
        data-testid="trigger-chat-change"
        onClick={() => onChatChange?.('changed-chat-id')}
      >
        change
      </button>
    </div>
  ),
}));

jest.mock('@/components/chat/message', () => ({
  UserMessage: ({
    messageId,
    getMessageSiblings,
  }: {
    messageId: string;
    getMessageSiblings: unknown;
  }) => (
    <div
      data-testid={`user-message-${messageId}`}
      data-has-siblings-fn={String(typeof getMessageSiblings === 'function')}
    />
  ),
  AssistantMessage: ({
    messageId,
    isStreaming,
    getMessageSiblings,
  }: {
    messageId: string;
    isStreaming: boolean;
    getMessageSiblings: unknown;
  }) => (
    <div
      data-testid={`assistant-message-${messageId}`}
      data-streaming={String(isStreaming)}
      data-has-siblings-fn={String(typeof getMessageSiblings === 'function')}
    />
  ),
}));

jest.mock('@/components/chat/document-sidebar', () => ({
  DocumentSidebar: ({
    chatId,
    documents,
  }: {
    chatId?: string;
    documents: unknown[];
  }) => (
    <div
      data-testid="document-sidebar"
      data-chat-id={chatId ?? ''}
      data-doc-count={documents.length}
    />
  ),
}));

// Browser API boundaries missing from jsdom
beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
  (window as any).ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

import { Chat } from '@/components/chat/chat';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function makeMessage(
  id: string,
  chatId: string,
  kind: 'request' | 'response',
  timestamp = '2026-01-01T00:00:00Z',
) {
  return {
    message_id: id,
    chat_id: chatId,
    kind,
    timestamp,
    parts: [],
    status: 'complete',
  };
}

let fetchMessages: jest.Mock;
let checkAndResumeActiveGenerations: jest.Mock;
let getMessageSiblings: jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  fetchMessages = jest.fn().mockResolvedValue(undefined);
  checkAndResumeActiveGenerations = jest.fn();
  getMessageSiblings = jest.fn().mockReturnValue([]);
  storeState = {
    messages: {},
    activeMessagePath: {},
    activeGenerationChats: {},
    chatDocuments: {},
    fetchMessages,
    checkAndResumeActiveGenerations,
    getMessageSiblings,
  };
});

const renderedMessageIds = () =>
  Array.from(
    document.querySelectorAll(
      '[data-testid^="user-message-"], [data-testid^="assistant-message-"]',
    ),
  ).map((el) => el.getAttribute('data-testid'));

const inputChatId = () =>
  screen.getByTestId('chat-input').getAttribute('data-chat-id');

const sidebar = () => screen.getByTestId('document-sidebar');

// ---------------------------------------------------------------------------
// Rendering the active message path
// ---------------------------------------------------------------------------

describe('message rendering for an explicit chatId', () => {
  it('renders user messages as UserMessage and others as AssistantMessage in path order', () => {
    storeState.messages = {
      m1: makeMessage('m1', 'chat-1', 'request'),
      m2: makeMessage('m2', 'chat-1', 'response'),
      m3: makeMessage('m3', 'chat-1', 'request'),
    };
    storeState.activeMessagePath = { 'chat-1': ['m1', 'm2', 'm3'] };

    render(<Chat chatId="chat-1" />);

    expect(renderedMessageIds()).toEqual([
      'user-message-m1',
      'assistant-message-m2',
      'user-message-m3',
    ]);
    // Both message kinds receive the store's sibling accessor.
    expect(
      screen.getByTestId('user-message-m1').getAttribute('data-has-siblings-fn'),
    ).toBe('true');
    expect(
      screen
        .getByTestId('assistant-message-m2')
        .getAttribute('data-has-siblings-fn'),
    ).toBe('true');
    // Layout chrome is always present.
    expect(screen.getByTestId('chat-header')).toBeInTheDocument();
    expect(inputChatId()).toBe('chat-1');
    expect(sidebar().getAttribute('data-chat-id')).toBe('chat-1');
  });

  it('deduplicates repeated ids in the active path (each message renders once)', () => {
    storeState.messages = {
      m1: makeMessage('m1', 'chat-1', 'request'),
      m2: makeMessage('m2', 'chat-1', 'response'),
    };
    storeState.activeMessagePath = { 'chat-1': ['m1', 'm2', 'm1', 'm2', 'm2'] };

    render(<Chat chatId="chat-1" />);

    expect(renderedMessageIds()).toEqual([
      'user-message-m1',
      'assistant-message-m2',
    ]);
  });

  it('skips path ids that have no backing message object', () => {
    storeState.messages = {
      m2: makeMessage('m2', 'chat-1', 'response'),
    };
    storeState.activeMessagePath = { 'chat-1': ['ghost', 'm2'] };

    render(<Chat chatId="chat-1" />);

    expect(renderedMessageIds()).toEqual(['assistant-message-m2']);
  });

  it('renders no messages for a chat with an empty path, and only for the requested chat', () => {
    storeState.messages = {
      other1: makeMessage('other1', 'chat-other', 'request'),
    };
    storeState.activeMessagePath = {
      'chat-empty': [],
      'chat-other': ['other1'],
    };

    render(<Chat chatId="chat-empty" />);

    expect(renderedMessageIds()).toEqual([]);
    expect(inputChatId()).toBe('chat-empty');
  });
});

// ---------------------------------------------------------------------------
// Streaming state
// ---------------------------------------------------------------------------

describe('per-chat streaming state', () => {
  it('marks only the currently streaming response of THIS chat as streaming', () => {
    storeState.messages = {
      m1: makeMessage('m1', 'chat-1', 'request'),
      m2: makeMessage('m2', 'chat-1', 'response'),
      m3: makeMessage('m3', 'chat-1', 'response'),
    };
    storeState.activeMessagePath = { 'chat-1': ['m1', 'm2', 'm3'] };
    storeState.activeGenerationChats = { m3: 'chat-1' };

    render(<Chat chatId="chat-1" />);

    expect(
      screen.getByTestId('assistant-message-m2').getAttribute('data-streaming'),
    ).toBe('false');
    expect(
      screen.getByTestId('assistant-message-m3').getAttribute('data-streaming'),
    ).toBe('true');
  });

  it('a generation running in a different chat does not mark this chat streaming', () => {
    storeState.messages = {
      m2: makeMessage('m2', 'chat-1', 'response'),
    };
    storeState.activeMessagePath = { 'chat-1': ['m2'] };
    // Same response id, but the generation belongs to another chat.
    storeState.activeGenerationChats = { m2: 'chat-elsewhere' };

    render(<Chat chatId="chat-1" />);

    expect(
      screen.getByTestId('assistant-message-m2').getAttribute('data-streaming'),
    ).toBe('false');
  });
});

// ---------------------------------------------------------------------------
// Effective chat selection when no chatId prop is given
// ---------------------------------------------------------------------------

describe('effective chat selection without a chatId prop', () => {
  it('picks the chat whose last path message has the most recent timestamp', () => {
    storeState.messages = {
      a1: makeMessage('a1', 'chat-a', 'request', '2026-01-01T00:00:00Z'),
      a2: makeMessage('a2', 'chat-a', 'response', '2026-01-05T00:00:00Z'),
      b1: makeMessage('b1', 'chat-b', 'request', '2026-01-03T00:00:00Z'),
    };
    storeState.activeMessagePath = {
      'chat-a': ['a1', 'a2'],
      'chat-b': ['b1'],
    };
    storeState.chatDocuments = { 'chat-a': [{ id: 'd1' }, { id: 'd2' }] };

    render(<Chat />);

    // chat-a's last message (Jan 5) is newer than chat-b's (Jan 3).
    expect(renderedMessageIds()).toEqual([
      'user-message-a1',
      'assistant-message-a2',
    ]);
    expect(inputChatId()).toBe('chat-a');
    expect(sidebar().getAttribute('data-chat-id')).toBe('chat-a');
    expect(sidebar().getAttribute('data-doc-count')).toBe('2');
  });

  it('picks the later chat regardless of key insertion order', () => {
    storeState.messages = {
      a1: makeMessage('a1', 'chat-a', 'request', '2026-02-10T00:00:00Z'),
      b1: makeMessage('b1', 'chat-b', 'request', '2026-02-01T00:00:00Z'),
    };
    // chat-b listed first; chat-a is still more recent.
    storeState.activeMessagePath = {
      'chat-b': ['b1'],
      'chat-a': ['a1'],
    };

    render(<Chat />);

    expect(renderedMessageIds()).toEqual(['user-message-a1']);
    expect(inputChatId()).toBe('chat-a');
  });

  it('ignores chats with empty paths when picking the most recent chat', () => {
    storeState.messages = {
      b1: makeMessage('b1', 'chat-b', 'request', '2026-01-02T00:00:00Z'),
    };
    storeState.activeMessagePath = {
      'chat-empty': [],
      'chat-b': ['b1'],
    };

    render(<Chat />);

    expect(renderedMessageIds()).toEqual(['user-message-b1']);
    expect(inputChatId()).toBe('chat-b');
  });

  it('a chat whose last message is missing from the store loses the recency contest', () => {
    storeState.messages = {
      // chat-a's path exists but its message was evicted; only chat-b's is real.
      b1: makeMessage('b1', 'chat-b', 'request', '2026-01-01T00:00:00Z'),
    };
    storeState.activeMessagePath = {
      'chat-a': ['gone'],
      'chat-b': ['b1'],
    };

    render(<Chat />);

    expect(inputChatId()).toBe('chat-b');
    expect(renderedMessageIds()).toEqual(['user-message-b1']);
  });

  it('the missing-message chat also loses when it is compared second (either reduce order)', () => {
    // Same eviction scenario, but the healthy chat comes FIRST in key order,
    // so the evicted chat is evaluated as the reduce's *current* candidate
    // rather than the initial accumulator. It must still lose.
    storeState.messages = {
      b1: makeMessage('b1', 'chat-b', 'request', '2026-01-01T00:00:00Z'),
    };
    storeState.activeMessagePath = {
      'chat-b': ['b1'],
      'chat-a': ['gone'],
    };

    render(<Chat />);

    expect(inputChatId()).toBe('chat-b');
    expect(renderedMessageIds()).toEqual(['user-message-b1']);
    expect(sidebar().getAttribute('data-chat-id')).toBe('chat-b');
  });

  it('with no chats at all, renders empty state and passes no chatId to children', () => {
    render(<Chat />);

    expect(renderedMessageIds()).toEqual([]);
    expect(inputChatId()).toBe('');
    expect(sidebar().getAttribute('data-chat-id')).toBe('');
    expect(sidebar().getAttribute('data-doc-count')).toBe('0');
    expect(screen.getByTestId('chat-header')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Fetch / resume lifecycle
// ---------------------------------------------------------------------------

describe('message fetch and generation resume', () => {
  it('fetches messages for a real chatId and resumes generations after the fetch resolves', async () => {
    let resolveFetch!: () => void;
    fetchMessages.mockImplementation(
      () => new Promise<void>((res) => (resolveFetch = res)),
    );
    storeState.messages = { m1: makeMessage('m1', 'chat-1', 'request') };
    storeState.activeMessagePath = { 'chat-1': ['m1'] };

    render(<Chat chatId="chat-1" />);

    expect(fetchMessages).toHaveBeenCalledWith(fakeClient, 'chat-1');
    // Resume must wait for the fetch to complete.
    expect(checkAndResumeActiveGenerations).not.toHaveBeenCalled();

    await act(async () => {
      resolveFetch();
    });
    await waitFor(() =>
      expect(checkAndResumeActiveGenerations).toHaveBeenCalledWith(
        fakeClient,
        'chat-1',
      ),
    );
    expect(renderedMessageIds()).toEqual(['user-message-m1']);
  });

  it('does not fetch for the pseudo chat id "new" or when chatId is undefined', () => {
    const first = render(<Chat chatId="new" />);
    expect(fetchMessages).not.toHaveBeenCalled();
    first.unmount();

    render(<Chat />);
    expect(fetchMessages).not.toHaveBeenCalled();
    expect(checkAndResumeActiveGenerations).not.toHaveBeenCalled();
  });

  it('does not resume generations if the component unmounts before the fetch resolves', async () => {
    let resolveFetch!: () => void;
    fetchMessages.mockImplementation(
      () => new Promise<void>((res) => (resolveFetch = res)),
    );

    const { unmount } = render(<Chat chatId="chat-1" />);
    unmount();
    await act(async () => {
      resolveFetch();
    });

    expect(checkAndResumeActiveGenerations).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// onChatChange wiring and input height
// ---------------------------------------------------------------------------

describe('child wiring', () => {
  it('passes onChatChange through to the ChatInput', async () => {
    const onChatChange = jest.fn();
    render(<Chat chatId="chat-1" onChatChange={onChatChange} />);

    screen.getByTestId('trigger-chat-change').click();

    expect(onChatChange).toHaveBeenCalledWith('changed-chat-id');
    // The wiring goes to the input for the same effective chat.
    expect(inputChatId()).toBe('chat-1');
  });

  it('reserves a 120px bottom margin before measurement, then adopts the measured input height', async () => {
    jest.useFakeTimers();
    try {
      storeState.messages = { m1: makeMessage('m1', 'chat-1', 'request') };
      storeState.activeMessagePath = { 'chat-1': ['m1'] };

      render(<Chat chatId="chat-1" />);

      const column = screen
        .getByTestId('user-message-m1')
        .parentElement as HTMLElement;
      expect(column.style.marginBottom).toBe('120px');

      await act(async () => {
        jest.advanceTimersByTime(150);
      });
      expect(column.style.marginBottom).toBe('25px');
    } finally {
      jest.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// Render logging
// ---------------------------------------------------------------------------

describe('render logging', () => {
  it('never logs render diagnostics, in any build, including re-renders', () => {
    const logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    const originalEnv = process.env.NODE_ENV;
    try {
      storeState.messages = { m1: makeMessage('m1', 'chat-1', 'request') };
      storeState.activeMessagePath = { 'chat-1': ['m1'] };

      const { rerender } = render(<Chat chatId="chat-1" />);
      expect(logSpy).not.toHaveBeenCalled();

      // A dev build must be just as quiet: Chat re-renders once per streamed
      // token, so a per-render log line floods the console.
      (process.env as any).NODE_ENV = 'development';
      storeState.messages = {
        ...storeState.messages,
        m2: makeMessage('m2', 'chat-1', 'response'),
      };
      storeState.activeMessagePath = { 'chat-1': ['m1', 'm2'] };
      rerender(<Chat chatId="chat-1" />);

      expect(logSpy).not.toHaveBeenCalled();
    } finally {
      (process.env as any).NODE_ENV = originalEnv;
      logSpy.mockRestore();
    }
  });
});
