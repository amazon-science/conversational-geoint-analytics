/**
 * Contract under test — components/chat/message.tsx
 *
 * UserMessage({ messageId, getMessageSiblings }):
 * - Renders the joined content of all `text` parts inside a bubble, and tags
 *   the root with data-message-id.
 * - Edit: the Edit button swaps the bubble for a textarea prefilled with the
 *   text content. Save (or plain Enter) submits editMessage(client, id,
 *   content) and closes the form; Shift+Enter does not submit; empty/blank
 *   content is not submitted; Cancel closes without calling editMessage.
 * - Copy: writes the text content to the clipboard, swaps the Copy icon for
 *   a Check for 2 seconds, then reverts. Does nothing when there is no text.
 * - Branch navigation: rendered only when the message has a previous or next
 *   sibling. Counter shows `${index + 1}/${count}` from getMessageSiblings.
 *   Prev/Next call navigateMessageBranch(chatId, id, 'previous'|'next') and
 *   are disabled (and inert) when there is no sibling in that direction.
 * - status === 'error' renders a failure notice.
 *
 * AssistantMessage({ messageId, isStreaming, getMessageSiblings }):
 * - Renders the "Fangorn" sender label and the message content through
 *   EventStream (content events render; response_start/response_end are
 *   hidden from the stream).
 * - Branch navigation (#614): regeneration reuses the request and creates
 *   sibling RESPONSES, so the counter/arrows render on the response when it
 *   has a previous or next sibling. Counter shows `${index + 1}/${count}`
 *   from getMessageSiblings; Prev/Next call navigateMessageBranch(chatId,
 *   id, 'previous'|'next') and are disabled without a sibling in that
 *   direction. Hidden entirely while streaming (no action bar).
 * - While streaming, no action bar (no copy / regenerate / info controls).
 * - Copy concatenates text/error/tool-call/tool-return/citation/reasoning
 *   parts ("Tool: <name>\nArguments: <json>", "Result: <json>",
 *   error_message for errors) joined by blank lines.
 * - Regenerate calls regenerateMessage(client, messageId); a rejection is
 *   swallowed (no crash).
 * - Info button appears only when a response_start or response_end event
 *   exists for the message; toggling it shows/hides model id, status,
 *   token usage (localized) and duration (only when a number).
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { UserMessage, AssistantMessage } from '@/components/chat/message';
import { registerEventRenderer, resetEventRegistry } from '@/lib/store/core-registry';
import { handleUIAction } from '@/lib/store/ui-action-handler';

// Reference-chip navigation is dispatched through handleUIAction — mock it so a
// dataset-chip click is observable without touching the real viewport stores.
jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));

// The shared lucide-react manual mock does not export every icon this
// component tree uses (Copy, Pencil, ChevronLeft, DownloadCloud, ...).
// Augment the mapped mock with cached fabricated icons for any missing
// PascalCase export — the real mock's exports are left untouched.
jest.mock('lucide-react', () => {
  const ReactLib = require('react');
  const actual = jest.requireActual('lucide-react');
  const cache: Record<string, unknown> = {};
  const make = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      ReactLib.createElement('svg', {
        'data-testid': `lucide-${name.toLowerCase()}`,
        'aria-label': name,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return new Proxy(actual, {
    get(target, prop) {
      if (typeof prop === 'string' && /^[A-Z]/.test(prop) && !target[prop]) {
        cache[prop] ??= make(prop);
        return cache[prop];
      }
      return target[prop];
    },
  });
});

// --- Boundary mocks: zustand message store + SDK client -------------------

const mockEditMessage = jest.fn().mockResolvedValue(undefined);
const mockRegenerateMessage = jest.fn().mockResolvedValue(undefined);
const mockNavigateMessageBranch = jest.fn();
const mockHasNextSibling = jest.fn().mockReturnValue(false);
const mockHasPreviousSibling = jest.fn().mockReturnValue(false);
const mockGetEventTimeline = jest.fn().mockReturnValue(null);

const mockStoreState: Record<string, any> = {
  messages: {},
  eventTimeline: {},
  editMessage: mockEditMessage,
  regenerateMessage: mockRegenerateMessage,
  navigateMessageBranch: mockNavigateMessageBranch,
  messageHasNextSibling: mockHasNextSibling,
  messageHasPreviousSibling: mockHasPreviousSibling,
  getEventTimeline: mockGetEventTimeline,
};

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: Object.assign(
    jest.fn((selector?: (s: any) => any) =>
      typeof selector === 'function' ? selector(mockStoreState) : mockStoreState,
    ),
    { getState: jest.fn(() => mockStoreState) },
  ),
}));

jest.mock('@fangorn/react', () => ({
  useFangorn: () => ({}),
}));

// --- Helpers ---------------------------------------------------------------

const USER_ID = 'user-msg-1';
const ASSISTANT_ID = 'assistant-msg-1';

function setUserMessage(overrides: Record<string, any> = {}) {
  mockStoreState.messages = {
    [USER_ID]: {
      message_id: USER_ID,
      chat_id: 'chat-1',
      kind: 'request',
      parts: [{ part_kind: 'text', content: 'Hello world' }],
      ...overrides,
    },
  };
}

function setAssistantMessage(
  parts: any[],
  overrides: Record<string, any> = {},
  timeline: Record<string, any> | null = null,
) {
  mockStoreState.messages = {
    [ASSISTANT_ID]: {
      message_id: ASSISTANT_ID,
      chat_id: 'chat-1',
      kind: 'response',
      parts,
      ...overrides,
    },
  };
  mockStoreState.eventTimeline = timeline
    ? { [ASSISTANT_ID]: timeline }
    : {};
}

const getSiblings = jest.fn((id: string) => [id]);

function renderUser() {
  return render(
    <UserMessage messageId={USER_ID} getMessageSiblings={getSiblings} />,
  );
}

let clipboardWriteText: jest.Mock;

beforeAll(() => {
  // Assistant content is rendered by the real EventStream through the real
  // renderer registry — register a minimal content renderer via the public
  // plugin API so text is observable.
  registerEventRenderer('content', ({ event }: any) => (
    <div>{event.content}</div>
  ));
  // Sentinel renderers: if EventStream fails to hide lifecycle events, these
  // make the leak visible instead of silently rendering nothing (there is no
  // default renderer for unregistered types).
  registerEventRenderer('response_start', ({ event }: any) => (
    <div>{`LEAKED-response_start:${event.model_id}`}</div>
  ));
  registerEventRenderer('response_end', ({ event }: any) => (
    <div>{`LEAKED-response_end:${event.status}`}</div>
  ));
  // jsdom lacks these
  (global.URL as any).createObjectURL = jest.fn(() => 'blob:mock-url');
  (global.URL as any).revokeObjectURL = jest.fn();
  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'debug').mockImplementation(() => {});
  jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterAll(() => {
  resetEventRegistry();
  jest.restoreAllMocks();
});

beforeEach(() => {
  jest.clearAllMocks();
  clipboardWriteText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText: clipboardWriteText },
    configurable: true,
  });
  mockHasNextSibling.mockReturnValue(false);
  mockHasPreviousSibling.mockReturnValue(false);
  mockEditMessage.mockResolvedValue(undefined);
  mockRegenerateMessage.mockResolvedValue(undefined);
  getSiblings.mockImplementation((id: string) => [id]);
  mockStoreState.eventTimeline = {};
});

// ===========================================================================
// UserMessage
// ===========================================================================

describe('UserMessage', () => {
  it('renders the text content and tags the root with the message id', () => {
    setUserMessage();
    const { container } = renderUser();

    expect(screen.getByText('Hello world')).toBeInTheDocument();
    expect(
      container.querySelector(`[data-message-id="${USER_ID}"]`),
    ).toBeInTheDocument();
    // No error notice, no branch nav for a plain message
    expect(
      screen.queryByText(/Failed to process message/),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId('branch-nav')).not.toBeInTheDocument();
  });

  it('joins multiple text parts and ignores non-text parts for the bubble', () => {
    setUserMessage({
      parts: [
        { part_kind: 'text', content: 'Hello ' },
        { part_kind: 'tool-call', tool_name: 'x' },
        { part_kind: 'text', content: 'again' },
      ],
    });
    renderUser();
    expect(screen.getByText('Hello again')).toBeInTheDocument();
  });

  it('shows an error notice when the message status is error', () => {
    setUserMessage({ status: 'error' });
    renderUser();
    expect(
      screen.getByText(/Failed to process message\. Please try again\./),
    ).toBeInTheDocument();
  });

  describe('copy to clipboard', () => {
    it('copies the text, shows a check for 2s, then reverts', async () => {
      jest.useFakeTimers();
      try {
        setUserMessage();
        renderUser();

        fireEvent.click(screen.getByTitle('Copy'));
        await act(async () => {
          await Promise.resolve();
        });

        expect(clipboardWriteText).toHaveBeenCalledWith('Hello world');
        expect(screen.getByTestId('lucide-check')).toBeInTheDocument();
        expect(screen.queryByTestId('lucide-copy')).not.toBeInTheDocument();

        act(() => {
          jest.advanceTimersByTime(2000);
        });
        expect(screen.queryByTestId('lucide-check')).not.toBeInTheDocument();
        expect(screen.getByTestId('lucide-copy')).toBeInTheDocument();
      } finally {
        jest.useRealTimers();
      }
    });

    it('does nothing when the message has no text content', async () => {
      setUserMessage({ parts: [] });
      renderUser();

      fireEvent.click(screen.getByTitle('Copy'));
      await act(async () => {
        await Promise.resolve();
      });

      expect(clipboardWriteText).not.toHaveBeenCalled();
      expect(screen.queryByTestId('lucide-check')).not.toBeInTheDocument();
    });

    it('stays on the copy icon when the clipboard write fails', async () => {
      clipboardWriteText.mockRejectedValueOnce(new Error('denied'));
      const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
      try {
        setUserMessage();
        renderUser();

        fireEvent.click(screen.getByTitle('Copy'));
        await act(async () => {
          await Promise.resolve();
        });

        expect(screen.queryByTestId('lucide-check')).not.toBeInTheDocument();
        expect(screen.getByTestId('lucide-copy')).toBeInTheDocument();
      } finally {
        errSpy.mockRestore();
      }
    });
  });

  describe('editing', () => {
    it('gives the edit textarea an accessible name', () => {
      setUserMessage();
      renderUser();

      fireEvent.click(screen.getByTitle('Edit'));

      expect(
        screen.getByRole('textbox', { name: 'Edit message' }),
      ).toBeInTheDocument();
    });

    it('opens a prefilled edit form and submits the changed content', async () => {
      setUserMessage();
      renderUser();

      fireEvent.click(screen.getByTitle('Edit'));
      const textarea = screen.getByRole('textbox') as HTMLTextAreaElement;
      expect(textarea.value).toBe('Hello world');
      // Bubble is replaced by the form
      expect(screen.queryByTitle('Copy')).not.toBeInTheDocument();

      fireEvent.change(textarea, { target: { value: 'Edited text' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      await waitFor(() =>
        expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
      );
      expect(mockEditMessage).toHaveBeenCalledWith(
        expect.anything(),
        USER_ID,
        'Edited text',
      );
    });

    it('does not submit blank content', async () => {
      setUserMessage();
      renderUser();

      fireEvent.click(screen.getByTitle('Edit'));
      fireEvent.change(screen.getByRole('textbox'), {
        target: { value: '   ' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      await act(async () => {
        await Promise.resolve();
      });
      expect(mockEditMessage).not.toHaveBeenCalled();
      // Still editing
      expect(screen.getByRole('textbox')).toBeInTheDocument();
    });

    it('submits on plain Enter but not on Shift+Enter', async () => {
      setUserMessage();
      renderUser();

      fireEvent.click(screen.getByTitle('Edit'));
      const textarea = screen.getByRole('textbox');

      fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: true });
      expect(mockEditMessage).not.toHaveBeenCalled();

      fireEvent.keyDown(textarea, { key: 'Enter' });
      await waitFor(() =>
        expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
      );
      expect(mockEditMessage).toHaveBeenCalledWith(
        expect.anything(),
        USER_ID,
        'Hello world',
      );
    });

    it('cancel closes the form without submitting', () => {
      setUserMessage();
      renderUser();

      fireEvent.click(screen.getByTitle('Edit'));
      fireEvent.change(screen.getByRole('textbox'), {
        target: { value: 'discard me' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

      expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
      expect(mockEditMessage).not.toHaveBeenCalled();
      // Original content is back
      expect(screen.getByText('Hello world')).toBeInTheDocument();
    });
  });

  describe('branch navigation', () => {
    it('shows the 1-based position among siblings and navigates both ways', () => {
      setUserMessage();
      mockHasNextSibling.mockReturnValue(true);
      mockHasPreviousSibling.mockReturnValue(true);
      getSiblings.mockReturnValue(['sib-0', USER_ID, 'sib-2']);
      renderUser();

      expect(screen.getByTestId('branch-counter')).toHaveTextContent('2/3');

      fireEvent.click(screen.getByTestId('branch-prev'));
      expect(mockNavigateMessageBranch).toHaveBeenCalledWith(
        'chat-1',
        USER_ID,
        'previous',
      );

      fireEvent.click(screen.getByTestId('branch-next'));
      expect(mockNavigateMessageBranch).toHaveBeenLastCalledWith(
        'chat-1',
        USER_ID,
        'next',
      );
      expect(mockNavigateMessageBranch).toHaveBeenCalledTimes(2);
    });

    it('disables the prev button on the first branch and does not navigate', () => {
      setUserMessage();
      mockHasNextSibling.mockReturnValue(true);
      mockHasPreviousSibling.mockReturnValue(false);
      getSiblings.mockReturnValue([USER_ID, 'sib-1']);
      renderUser();

      expect(screen.getByTestId('branch-counter')).toHaveTextContent('1/2');
      const prev = screen.getByTestId('branch-prev');
      expect(prev).toBeDisabled();
      fireEvent.click(prev);
      expect(mockNavigateMessageBranch).not.toHaveBeenCalled();

      expect(screen.getByTestId('branch-next')).toBeEnabled();
    });

    it('hides branch navigation entirely when there are no siblings', () => {
      setUserMessage();
      renderUser();
      expect(screen.queryByTestId('branch-nav')).not.toBeInTheDocument();
      expect(screen.queryByTestId('branch-counter')).not.toBeInTheDocument();
    });
  });

});

// ===========================================================================
// AssistantMessage
// ===========================================================================

function makeTimeline(events: any[]) {
  const eventsByType: Record<string, any[]> = {};
  const latestEventByType: Record<string, any> = {};
  for (const e of events) {
    (eventsByType[e.type] ??= []).push(e);
    latestEventByType[e.type] = e;
  }
  return { events, eventsByType, latestEventByType };
}

const contentEvent = {
  type: 'content',
  response_id: ASSISTANT_ID,
  content: 'The answer is 42.',
  sequence: 1,
  timestamp: '2026-07-07T00:00:01Z',
};

const responseStartEvent = {
  type: 'response_start',
  response_id: ASSISTANT_ID,
  model_id: 'anthropic.claude-test',
  sequence: 0,
  timestamp: '2026-07-07T00:00:00Z',
};

const responseEndEvent = {
  type: 'response_end',
  response_id: ASSISTANT_ID,
  status: 'success',
  metadata: {
    usage: { input_tokens: 1234, output_tokens: 567 },
    duration_ms: 890,
  },
  sequence: 2,
  timestamp: '2026-07-07T00:00:02Z',
};

describe('AssistantMessage', () => {
  it('renders the sender label and the content via EventStream, hiding lifecycle events', () => {
    setAssistantMessage(
      [{ part_kind: 'text', content: 'The answer is 42.' }],
      {},
      makeTimeline([responseStartEvent, contentEvent, responseEndEvent]),
    );
    render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

    expect(screen.getByText('Fangorn')).toBeInTheDocument();
    expect(screen.getByText('The answer is 42.')).toBeInTheDocument();
    // response_start/response_end must not leak into the stream — sentinel
    // renderers registered for those types would print LEAKED-* if EventStream
    // stopped hiding them.
    expect(screen.queryByText(/LEAKED-response_start/)).not.toBeInTheDocument();
    expect(screen.queryByText(/LEAKED-response_end/)).not.toBeInTheDocument();
    expect(screen.queryByText(/anthropic\.claude-test/)).not.toBeInTheDocument();
  });

  it('hides the action bar while streaming and shows it after', () => {
    setAssistantMessage(
      [{ part_kind: 'text', content: 'The answer is 42.' }],
      {},
      makeTimeline([contentEvent]),
    );
    const { rerender } = render(
      <AssistantMessage
        messageId={ASSISTANT_ID}
        isStreaming={true}
        getMessageSiblings={getSiblings}
      />,
    );

    expect(screen.queryByTitle('Copy')).not.toBeInTheDocument();
    expect(screen.queryByTestId('regenerate')).not.toBeInTheDocument();

    rerender(
      <AssistantMessage
        messageId={ASSISTANT_ID}
        isStreaming={false}
        getMessageSiblings={getSiblings}
      />,
    );
    expect(screen.getByTitle('Copy')).toBeInTheDocument();
    expect(screen.getByTestId('regenerate')).toBeInTheDocument();
  });

  it('copies a formatted transcript of text, tool and error parts', async () => {
    setAssistantMessage([
      { part_kind: 'text', content: 'Intro' },
      { part_kind: 'tool-call', tool_name: 'search', tool_args: { q: 'x' } },
      { part_kind: 'tool-return', result: { hits: 3 } },
      { part_kind: 'error', error_message: 'boom' },
      { part_kind: 'citation', text: 'cited text' },
      { part_kind: 'reasoning', content: 'thinking...' },
    ]);
    render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

    fireEvent.click(screen.getByTitle('Copy'));
    await act(async () => {
      await Promise.resolve();
    });

    const copiedText = clipboardWriteText.mock.calls[0][0] as string;
    const expectedSegments = [
      'Intro',
      `Tool: search\nArguments: ${JSON.stringify({ q: 'x' }, null, 2)}`,
      `Result: ${JSON.stringify({ hits: 3 }, null, 2)}`,
      'boom',
      'cited text',
      'thinking...',
    ];
    expect(copiedText).toBe(expectedSegments.join('\n\n'));
    expect(screen.getByTestId('lucide-check')).toBeInTheDocument();
  });

  it('does not copy when there is nothing to copy', async () => {
    setAssistantMessage([]);
    render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

    fireEvent.click(screen.getByTitle('Copy'));
    await act(async () => {
      await Promise.resolve();
    });

    expect(clipboardWriteText).not.toHaveBeenCalled();
    expect(screen.queryByTestId('lucide-check')).not.toBeInTheDocument();
  });

  it('regenerates the message and survives a regeneration failure', async () => {
    const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      setAssistantMessage([{ part_kind: 'text', content: 'old answer' }]);
      render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

      fireEvent.click(screen.getByTestId('regenerate'));
      await act(async () => {
        await Promise.resolve();
      });
      expect(mockRegenerateMessage).toHaveBeenCalledWith(
        expect.anything(),
        ASSISTANT_ID,
      );

      // A rejected regeneration must not blow up the component
      mockRegenerateMessage.mockRejectedValueOnce(new Error('nope'));
      fireEvent.click(screen.getByTestId('regenerate'));
      await act(async () => {
        await Promise.resolve();
      });
      expect(screen.getByTestId('regenerate')).toBeInTheDocument();
      expect(mockRegenerateMessage).toHaveBeenCalledTimes(2);
    } finally {
      errSpy.mockRestore();
    }
  });

  describe('branch navigation (#614 — sibling responses)', () => {
    it('shows the 1-based position among response siblings and navigates both ways', () => {
      setAssistantMessage([{ part_kind: 'text', content: 'answer v2' }]);
      mockHasNextSibling.mockReturnValue(true);
      mockHasPreviousSibling.mockReturnValue(true);
      getSiblings.mockReturnValue(['resp-0', ASSISTANT_ID, 'resp-2']);
      render(
        <AssistantMessage
          messageId={ASSISTANT_ID}
          getMessageSiblings={getSiblings}
        />,
      );

      expect(screen.getByTestId('branch-counter')).toHaveTextContent('2/3');

      fireEvent.click(screen.getByTestId('branch-prev'));
      expect(mockNavigateMessageBranch).toHaveBeenCalledWith(
        'chat-1',
        ASSISTANT_ID,
        'previous',
      );

      fireEvent.click(screen.getByTestId('branch-next'));
      expect(mockNavigateMessageBranch).toHaveBeenLastCalledWith(
        'chat-1',
        ASSISTANT_ID,
        'next',
      );
      expect(mockNavigateMessageBranch).toHaveBeenCalledTimes(2);
    });

    it('disables the prev button on the first branch and does not navigate', () => {
      setAssistantMessage([{ part_kind: 'text', content: 'answer v1' }]);
      mockHasNextSibling.mockReturnValue(true);
      mockHasPreviousSibling.mockReturnValue(false);
      getSiblings.mockReturnValue([ASSISTANT_ID, 'resp-1']);
      render(
        <AssistantMessage
          messageId={ASSISTANT_ID}
          getMessageSiblings={getSiblings}
        />,
      );

      expect(screen.getByTestId('branch-counter')).toHaveTextContent('1/2');
      const prev = screen.getByTestId('branch-prev');
      expect(prev).toBeDisabled();
      fireEvent.click(prev);
      expect(mockNavigateMessageBranch).not.toHaveBeenCalled();

      expect(screen.getByTestId('branch-next')).toBeEnabled();
    });

    it('hides branch navigation when the response has no siblings', () => {
      setAssistantMessage([{ part_kind: 'text', content: 'only answer' }]);
      render(
        <AssistantMessage
          messageId={ASSISTANT_ID}
          getMessageSiblings={getSiblings}
        />,
      );
      expect(screen.queryByTestId('branch-nav')).not.toBeInTheDocument();
      expect(screen.queryByTestId('branch-counter')).not.toBeInTheDocument();
    });

    it('hides branch navigation while streaming even with siblings', () => {
      setAssistantMessage([{ part_kind: 'text', content: 'streaming...' }]);
      mockHasNextSibling.mockReturnValue(true);
      mockHasPreviousSibling.mockReturnValue(true);
      getSiblings.mockReturnValue(['resp-0', ASSISTANT_ID]);
      render(
        <AssistantMessage
          messageId={ASSISTANT_ID}
          isStreaming={true}
          getMessageSiblings={getSiblings}
        />,
      );
      expect(screen.queryByTestId('branch-nav')).not.toBeInTheDocument();
    });
  });

  describe('response info disclosure', () => {
    it('is absent when there are no response lifecycle events', () => {
      setAssistantMessage([{ part_kind: 'text', content: 'plain' }]);
      render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);
      expect(screen.queryByTitle('Response info')).not.toBeInTheDocument();
    });

    it('toggles a panel with model, status, tokens and duration', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'The answer is 42.' }],
        {},
        makeTimeline([responseStartEvent, contentEvent, responseEndEvent]),
      );
      render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

      const infoButton = screen.getByTitle('Response info');
      // Collapsed by default
      expect(screen.queryByText(/^model:/)).not.toBeInTheDocument();

      fireEvent.click(infoButton);
      expect(
        screen.getByText('model: anthropic.claude-test'),
      ).toBeInTheDocument();
      expect(screen.getByText('status: success')).toBeInTheDocument();
      expect(
        screen.getByText(
          `tokens: ${(1234).toLocaleString()} in / ${(567).toLocaleString()} out`,
        ),
      ).toBeInTheDocument();
      expect(screen.getByText('duration: 890ms')).toBeInTheDocument();

      fireEvent.click(infoButton);
      expect(screen.queryByText(/^model:/)).not.toBeInTheDocument();
    });

    it('omits token and duration rows when metadata lacks them, and shows ? for partial usage', () => {
      const endNoMeta = {
        ...responseEndEvent,
        metadata: { usage: { input_tokens: 10 } },
      };
      setAssistantMessage(
        [{ part_kind: 'text', content: 'x' }],
        {},
        makeTimeline([contentEvent, endNoMeta]),
      );
      render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

      fireEvent.click(screen.getByTitle('Response info'));
      // No response_start → no model row
      expect(screen.queryByText(/^model:/)).not.toBeInTheDocument();
      expect(screen.getByText('status: success')).toBeInTheDocument();
      expect(screen.getByText('tokens: 10 in / ? out')).toBeInTheDocument();
      expect(screen.queryByText(/^duration:/)).not.toBeInTheDocument();
    });
  });

  it('renders without crashing for an error-status message and still offers actions', () => {
    setAssistantMessage([], { status: 'error', eventType: 'error' });
    render(<AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />);

    expect(screen.getByText('Fangorn')).toBeInTheDocument();
    expect(screen.getByTitle('Copy')).toBeInTheDocument();
    expect(screen.getByTestId('regenerate')).toBeInTheDocument();
  });

  describe('reference chips (metadata.references)', () => {
    const references = [
      { kind: 'dataset', label: 'boston earthquakes', ref: 'ds-1' },
      { kind: 'capability', label: 'Quake Classifier', ref: 'quake_classifier' },
      { kind: 'mlflow_run', label: 'run 42', ref: 'http://mlflow/#/runs/42' },
      { kind: 'endpoint', label: 'quake-endpoint', ref: 'ep-1' },
    ];

    it('renders a chip per reference; the endpoint is info-only (not a button)', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'done' }],
        {},
        makeTimeline([{ ...responseEndEvent, metadata: { references } }]),
      );
      render(
        <AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />,
      );

      expect(screen.getByTestId('reference-chips')).toBeInTheDocument();
      expect(screen.getByText('boston earthquakes')).toBeInTheDocument();
      expect(screen.getByText('Quake Classifier')).toBeInTheDocument();
      expect(screen.getByText('run 42')).toBeInTheDocument();
      // Clickable references are buttons; the endpoint is a plain info chip.
      expect(
        screen.getByText('boston earthquakes').closest('button'),
      ).not.toBeNull();
      expect(screen.getByText('quake-endpoint').closest('button')).toBeNull();
    });

    it('renders nothing when there are no references', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'done' }],
        {},
        makeTimeline([responseEndEvent]),
      );
      render(
        <AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />,
      );
      expect(screen.queryByTestId('reference-chips')).not.toBeInTheDocument();
    });

    it('opens the dataset explorer when a dataset chip is clicked', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'done' }],
        {},
        makeTimeline([{ ...responseEndEvent, metadata: { references } }]),
      );
      render(
        <AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />,
      );

      fireEvent.click(screen.getByText('boston earthquakes'));
      expect(handleUIAction).toHaveBeenCalledWith({
        action: 'open_dataset',
        params: { dataset_id: 'ds-1' },
      });
    });
  });

  describe('call log disclosure (metadata.call_log)', () => {
    const callLog = [
      {
        id: 'c1',
        tool_name: 'roots-geospatial-esri_Query',
        arguments: { q: 'x' },
        result: 'ok',
        duration_ms: 12,
      },
      { id: 'c2', tool_name: 'ml_Train', result: 'boom', is_error: true },
    ];

    it('is collapsed by default and expands to list the entries', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'done' }],
        {},
        makeTimeline([{ ...responseEndEvent, metadata: { call_log: callLog } }]),
      );
      render(
        <AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />,
      );

      const toggle = screen.getByRole('button', { name: /what ran/i });
      expect(toggle).toHaveAttribute('aria-expanded', 'false');
      expect(screen.queryByText('roots-geospatial-esri_Query')).not.toBeInTheDocument();

      fireEvent.click(toggle);
      expect(toggle).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getByText('roots-geospatial-esri_Query')).toBeInTheDocument();
      expect(screen.getByText('ml_Train')).toBeInTheDocument();
    });

    it('renders nothing when there is no call log', () => {
      setAssistantMessage(
        [{ part_kind: 'text', content: 'done' }],
        {},
        makeTimeline([responseEndEvent]),
      );
      render(
        <AssistantMessage messageId={ASSISTANT_ID} getMessageSiblings={getSiblings} />,
      );
      expect(
        screen.queryByRole('button', { name: /what ran/i }),
      ).not.toBeInTheDocument();
    });
  });
});
