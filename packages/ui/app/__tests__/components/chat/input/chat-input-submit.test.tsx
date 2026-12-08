/**
 * Complementary coverage for ChatInput (chat-input.tsx) — submit,
 * queued-message release, and workspace-object chips.
 * (chat-input-streaming.test.tsx already covers streaming enable/stop/Escape.)
 *
 * CONTRACT under test (derived from exports/props/call sites):
 * - <ChatInput chatId onChatChange> renders a textarea, a mode switcher, and a submit IconButton labelled "Send message".
 * - Submitting with text and no chatId (or chatId==='new'):
 *   creates a chat via useMessageStore.getState().createChat(client, title,
 *   userId) where title is the trimmed input truncated to 50 chars + '...',
 *   notifies onChatChange(newChatId), then calls startMessageGeneration
 *   (client, newChatId, [{part_kind:'text', content}], parentId) and clears
 *   the input.
 * - parentId is the message_id of the LAST message of kind 'response' along
 *   activeMessagePath[chatId]; null if none.
 * - Without a user profile, submission on a new chat is aborted (no chat
 *   created, input preserved).
 * - Enter (no shift) submits; Shift+Enter does not; Enter with empty input
 *   is a no-op.
 * - If startMessageGeneration rejects, the typed input is restored.
 * - While the chat is streaming, submit builds the parts and stores ONE
 *   queued submission per chat in the message
 *   store (#491). Release happens from the followed execution's terminal
 *   response_end in message-handlers — NOT from this component's isStreaming
 *   transition. A second enqueue is rejected with a toast. Clicking the
 *   "Queued" pill flips the item to 'editing' and restores its text to the
 *   composer; the X button explicitly dequeues.
 * - WorkspaceObjectChips: resolves the map-bound dataset ids BY ID (never by
 *   listing the workspace — this component is mounted for the whole session,
 *   so a whole-workspace subscription here kept an unbounded fetch alive from
 *   workspace entry to render at most a few chips). For each resolved object it
 *   renders a chip with its title (falling back to id), a "(N columns)"
 *   tooltip, and spatial/temporal icons per capabilities.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ChatInput } from '@/components/chat/input/chat-input';
import { useViewportStore } from '@/lib/store/viewport-slice';
import type { LayoutNode } from '@/lib/types/viewport-types';
import { useCapabilityStore } from '@/lib/store/capability-slice';
import { toast } from '@/components/ui/use-toast';

// ---------------------------------------------------------------------------
// Boundary mocks (network hooks, store, browser APIs, child widgets)
// ---------------------------------------------------------------------------

const mockStartMessageGeneration = jest.fn().mockResolvedValue(undefined);
const mockInterruptChat = jest.fn();
const mockCreateChat = jest.fn().mockResolvedValue({ chat_id: 'chat-created' });

// Store-owned queued submission (#491): the mock mirrors the real store
// contract — enqueue writes into queuedSubmissions and rejects (returns
// false) when a queued/sending item exists.
const mockEnqueueQueuedSubmission = jest.fn(
  (chatId: string, submission: any) => {
    const existing = mockStoreState.queuedSubmissions[chatId];
    if (
      existing &&
      (existing.status === 'queued' || existing.status === 'sending')
    ) {
      return false;
    }
    mockStoreState.queuedSubmissions = {
      ...mockStoreState.queuedSubmissions,
      [chatId]: submission,
    };
    return true;
  },
);
const mockUpdateQueuedSubmissionStatus = jest.fn(
  (chatId: string, status: string, error?: string) => {
    const existing = mockStoreState.queuedSubmissions[chatId];
    if (!existing) return;
    mockStoreState.queuedSubmissions = {
      ...mockStoreState.queuedSubmissions,
      [chatId]: { ...existing, status, error },
    };
  },
);
const mockDequeueQueuedSubmission = jest.fn((chatId: string) => {
  const { [chatId]: _dropped, ...rest } = mockStoreState.queuedSubmissions;
  mockStoreState.queuedSubmissions = rest;
});

const mockStoreState: Record<string, any> = {
  startMessageGeneration: mockStartMessageGeneration,
  interruptChat: mockInterruptChat,
  createChat: mockCreateChat,
  messages: {},
  activeMessagePath: {},
  activeGenerationChats: {},
  queuedSubmissions: {},
  enqueueQueuedSubmission: mockEnqueueQueuedSubmission,
  updateQueuedSubmissionStatus: mockUpdateQueuedSubmissionStatus,
  dequeueQueuedSubmission: mockDequeueQueuedSubmission,
};

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: Object.assign(
    jest.fn((selector?: (s: any) => any) =>
      selector ? selector(mockStoreState) : mockStoreState,
    ),
    { getState: jest.fn(() => mockStoreState) },
  ),
}));

jest.mock('@fangorn/react', () => ({
  useFangorn: () => ({}),
}));

let mockUserProfile: { id: string } | null = { id: 'user-1' };
jest.mock('@/hooks/use-user-profile', () => ({
  useUserProfile: () => ({ userProfile: mockUserProfile }),
}));

let mockWorkspaceObjectsData: any = undefined;
// Chips resolve the map-bound ids only — they never list the workspace. The
// mock therefore behaves like a by-id resolver over a catalogue.
jest.mock('@/hooks/use-workspace-objects', () => ({
  useWorkspaceObjectsByIds: (ids: string[]) =>
    (mockWorkspaceObjectsData ?? []).filter((o: { id: string }) =>
      ids.includes(o.id),
    ),
}));

jest.mock('@/components/rendering/rendering-context', () => ({
  useRenderingPreferences: () => ({}),
}));

jest.mock('@/components/ui/use-toast', () => ({
  toast: jest.fn(),
}));

// Global lucide mock lacks some icons used here (ArrowUp, Loader2)
jest.mock('lucide-react', () => {
  const R = require('react');
  const icon = (name: string) => {
    const Icon = R.forwardRef((props: any, ref: any) =>
      R.createElement('svg', { ref, 'data-testid': `icon-${name}`, ...props }),
    );
    Icon.displayName = `Icon${name}`;
    return Icon;
  };
  return new Proxy({}, { get: (_t, prop: string) => icon(prop) });
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function setStreaming(chatId: string | null) {
  mockStoreState.activeGenerationChats = chatId ? { 'resp-1': chatId } : {};
}

function renderChatInput(props: { chatId?: string; onChatChange?: (id: string) => void } = {}) {
  return render(<ChatInput {...props} />);
}

function getTextarea() {
  return screen.getByPlaceholderText(/Ask/) as HTMLTextAreaElement;
}

function getForm(container: HTMLElement) {
  const form = container.querySelector('form');
  if (!form) throw new Error('form not found');
  return form;
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUserProfile = { id: 'user-1' };
  mockWorkspaceObjectsData = undefined;
  mockStoreState.messages = {};
  mockStoreState.activeMessagePath = {};
  mockStoreState.queuedSubmissions = {};
  setStreaming(null);
  mockCreateChat.mockResolvedValue({ chat_id: 'chat-created' });
  mockStartMessageGeneration.mockResolvedValue(undefined);
  // Chips derive from map-bound dataset IDs in the layout tree (#492)
  useViewportStore.setState({
    layout: { type: 'viewport', id: 'chat-vp', viewport: 'chat' },
  });
  useCapabilityStore.setState({ capabilities: {} });
});

/** Put datasets on a map viewport so the chips derive from them (#492). */
function showOnMap(...datasetIds: string[]) {
  const layout: LayoutNode = {
    type: 'split',
    id: 'root',
    direction: 'horizontal',
    ratio: 0.5,
    children: [
      { type: 'viewport', id: 'chat-vp', viewport: 'chat' },
      { type: 'viewport', id: 'map-vp', viewport: 'map' },
    ],
  };
  useViewportStore.setState({ layout });
  for (const id of datasetIds) {
    useViewportStore.getState().addMapLayer('map-vp', id);
  }
}

// ---------------------------------------------------------------------------
// Submit — new chat creation
// ---------------------------------------------------------------------------

describe('submitting on a new chat', () => {
  it('creates a chat, notifies onChatChange, sends the text part, and clears input', async () => {
    const onChatChange = jest.fn();
    const { container } = renderChatInput({ chatId: 'new', onChatChange });

    fireEvent.change(getTextarea(), { target: { value: 'hello world' } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(getTextarea()).toHaveValue(''));

    expect(mockCreateChat).toHaveBeenCalledWith(
      expect.anything(),
      'hello world',
      'user-1',
    );
    expect(onChatChange).toHaveBeenCalledWith('chat-created');
    expect(mockStartMessageGeneration).toHaveBeenCalledWith(
      expect.anything(),
      'chat-created',
      [{ part_kind: 'text', content: 'hello world' }],
      null,
    );
  });

  it('truncates the chat title preview to 50 chars + ellipsis', async () => {
    const longMsg = 'a'.repeat(60);
    const { container } = renderChatInput({ chatId: undefined });

    fireEvent.change(getTextarea(), { target: { value: longMsg } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(mockCreateChat).toHaveBeenCalled());
    expect(mockCreateChat).toHaveBeenCalledWith(
      expect.anything(),
      'a'.repeat(50) + '...',
      'user-1',
    );
  });

  it('does not truncate a title at exactly 50 chars', async () => {
    const msg = 'b'.repeat(50);
    const { container } = renderChatInput({});

    fireEvent.change(getTextarea(), { target: { value: msg } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(mockCreateChat).toHaveBeenCalled());
    expect(mockCreateChat).toHaveBeenCalledWith(expect.anything(), msg, 'user-1');
  });

  it('aborts (keeps input, creates nothing) when there is no user profile', async () => {
    mockUserProfile = null;
    const { container } = renderChatInput({ chatId: 'new' });

    fireEvent.change(getTextarea(), { target: { value: 'orphan message' } });
    fireEvent.submit(getForm(container));

    // isSending resets synchronously in the guard; give effects a beat
    await waitFor(() =>
      expect(screen.getByLabelText('Send message')).toBeInTheDocument(),
    );
    expect(mockCreateChat).not.toHaveBeenCalled();
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
    expect(getTextarea()).toHaveValue('orphan message');
  });

  it('does nothing when input is empty', async () => {
    const { container } = renderChatInput({ chatId: 'new' });
    fireEvent.submit(getForm(container));

    await waitFor(() =>
      expect(screen.getByLabelText('Send message')).toBeInTheDocument(),
    );
    expect(mockCreateChat).not.toHaveBeenCalled();
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Double submit: one press-burst sends one message
// ---------------------------------------------------------------------------

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function pressEnter(textarea: HTMLTextAreaElement) {
  fireEvent.keyDown(textarea, { key: 'Enter' });
}

describe('double submit guard', () => {
  it('two synchronous Enter presses send one message', async () => {
    const generation = deferred<void>();
    mockStartMessageGeneration.mockReturnValue(generation.promise);
    renderChatInput({ chatId: 'chat-1' });
    const textarea = getTextarea();
    fireEvent.change(textarea, { target: { value: 'once only' } });

    // Same tick, no re-render between: the deferred submit has not run and
    // the draft is still in the composer.
    act(() => {
      textarea.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
      );
      textarea.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
      );
    });

    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    await act(async () => {
      generation.resolve();
    });
    expect(mockStartMessageGeneration).toHaveBeenCalledTimes(1);
    expect(mockCreateChat).not.toHaveBeenCalled();
  });

  it('Enter pressed twice before the deferred submit runs sends one message', async () => {
    renderChatInput({ chatId: 'chat-1' });
    const textarea = getTextarea();
    fireEvent.change(textarea, { target: { value: 'once only' } });

    pressEnter(textarea);
    pressEnter(textarea);
    expect(textarea).toHaveValue('once only');

    await waitFor(() => expect(getTextarea()).toHaveValue(''));
    expect(mockStartMessageGeneration).toHaveBeenCalledTimes(1);
  });

  it('Send clicked twice sends one message', async () => {
    const generation = deferred<void>();
    mockStartMessageGeneration.mockReturnValue(generation.promise);
    renderChatInput({ chatId: 'chat-1' });
    fireEvent.change(getTextarea(), { target: { value: 'once only' } });

    const send = screen.getByLabelText('Send message');
    fireEvent.click(send);
    fireEvent.click(send);

    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    await act(async () => {
      generation.resolve();
    });
    expect(mockStartMessageGeneration).toHaveBeenCalledTimes(1);
  });

  it('a new chat creates exactly one chat when Enter and Send race', async () => {
    const created = deferred<{ chat_id: string }>();
    mockCreateChat.mockReturnValue(created.promise);
    const onChatChange = jest.fn();
    renderChatInput({ chatId: 'new', onChatChange });
    const textarea = getTextarea();
    fireEvent.change(textarea, { target: { value: 'first message' } });

    pressEnter(textarea);
    pressEnter(textarea);
    fireEvent.click(screen.getByLabelText('Send message'));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    // Chat-create is held open; more presses still must not start another.
    pressEnter(textarea);
    fireEvent.click(screen.getByLabelText('Send message'));
    expect(mockCreateChat).toHaveBeenCalledTimes(1);

    await act(async () => {
      created.resolve({ chat_id: 'chat-created' });
    });
    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    expect(mockCreateChat).toHaveBeenCalledTimes(1);
    expect(mockStartMessageGeneration).toHaveBeenCalledTimes(1);
    expect(onChatChange).toHaveBeenCalledTimes(1);
  });

  it('sequential sends still work once the first settles', async () => {
    renderChatInput({ chatId: 'chat-1' });
    const textarea = getTextarea();

    fireEvent.change(textarea, { target: { value: 'first' } });
    pressEnter(textarea);
    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(getTextarea()).toHaveValue(''));

    fireEvent.change(getTextarea(), { target: { value: 'second' } });
    pressEnter(getTextarea());
    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalledTimes(2));
    expect(mockStartMessageGeneration).toHaveBeenLastCalledWith(
      expect.anything(),
      'chat-1',
      [{ part_kind: 'text', content: 'second' }],
      null,
    );
  });

  it('a failed send releases the guard so the user can retry', async () => {
    mockStartMessageGeneration.mockRejectedValueOnce(new Error('boom'));
    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'retry me' } });
    pressEnter(getTextarea());
    await waitFor(() => expect(getTextarea()).toHaveValue('retry me'));
    await waitFor(() =>
      expect(screen.getByTestId('icon-ArrowUp')).toBeInTheDocument(),
    );

    pressEnter(getTextarea());
    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalledTimes(2));
    consoleSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Submit — existing chat and parent derivation
// ---------------------------------------------------------------------------

describe('submitting on an existing chat', () => {
  it('derives parentId from the LAST response message on the active path', async () => {
    mockStoreState.activeMessagePath = { 'chat-1': ['m1', 'm2', 'm3', 'm4'] };
    mockStoreState.messages = {
      m1: { kind: 'response', message_id: 'm1-id' },
      m2: { kind: 'request', message_id: 'm2-id' },
      m3: { kind: 'response', message_id: 'm3-id' },
      m4: { kind: 'request', message_id: 'm4-id' },
    };
    const { container } = renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'follow up' } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    expect(mockCreateChat).not.toHaveBeenCalled();
    expect(mockStartMessageGeneration).toHaveBeenCalledWith(
      expect.anything(),
      'chat-1',
      [{ part_kind: 'text', content: 'follow up' }],
      'm3-id',
    );
    expect(getTextarea()).toHaveValue('');
  });

  it('uses a null parent when the path has no response messages', async () => {
    mockStoreState.activeMessagePath = { 'chat-1': ['m1'] };
    mockStoreState.messages = { m1: { kind: 'request', message_id: 'm1-id' } };
    const { container } = renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'first' } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    expect(mockStartMessageGeneration).toHaveBeenCalledWith(
      expect.anything(),
      'chat-1',
      expect.anything(),
      null,
    );
  });

  it('restores the typed input if message generation fails', async () => {
    mockStartMessageGeneration.mockRejectedValueOnce(new Error('boom'));
    const consoleError = jest.spyOn(console, 'error').mockImplementation(() => {});
    const { container } = renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'precious text' } });
    fireEvent.submit(getForm(container));

    await waitFor(() => expect(getTextarea()).toHaveValue('precious text'));
    consoleError.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Keyboard handling
// ---------------------------------------------------------------------------

describe('keyboard handling', () => {
  it('Enter (no shift) submits the message', async () => {
    renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'enter msg' } });
    fireEvent.keyDown(getTextarea(), { key: 'Enter' });

    await waitFor(() => expect(mockStartMessageGeneration).toHaveBeenCalled());
    expect(mockStartMessageGeneration).toHaveBeenCalledWith(
      expect.anything(),
      'chat-1',
      [{ part_kind: 'text', content: 'enter msg' }],
      null,
    );
    expect(getTextarea()).toHaveValue('');
  });

  it('Shift+Enter does NOT submit', async () => {
    renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'multiline' } });
    fireEvent.keyDown(getTextarea(), { key: 'Enter', shiftKey: true });

    // flush any queued microtasks/timeouts
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
    expect(getTextarea()).toHaveValue('multiline');
  });

  it('Enter with empty input is a no-op', async () => {
    renderChatInput({ chatId: 'chat-1' });

    fireEvent.keyDown(getTextarea(), { key: 'Enter' });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });

  it('send button is disabled with empty input and enabled once text is typed', () => {
    renderChatInput({ chatId: 'chat-1' });

    const send = screen.getByLabelText('Send message');
    expect(send).toBeDisabled();

    fireEvent.change(getTextarea(), { target: { value: 'x' } });
    expect(screen.getByLabelText('Send message')).not.toBeDisabled();
  });
});

// ---------------------------------------------------------------------------
// Queued message lifecycle
// ---------------------------------------------------------------------------

describe('queued submission (#491, store-owned)', () => {
  // Deviation from the pre-#491 tests: release is no longer driven by this
  // component's isStreaming transition — it is owned by the message store
  // and fired from the followed execution's terminal response_end (covered
  // by __tests__/store/message/queued-submission.test.ts). These tests pin
  // the composer's enqueue/edit/dequeue wiring instead.

  it('submit while streaming enqueues one full submission into the store', async () => {
    setStreaming('chat-1');
    mockStoreState.activeMessagePath = { 'chat-1': ['m1'] };
    mockStoreState.messages = { m1: { kind: 'response', message_id: 'm1-id' } };

    const { container } = renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'queued msg' } });
    fireEvent.submit(getForm(container));

    await waitFor(() =>
      expect(mockEnqueueQueuedSubmission).toHaveBeenCalled(),
    );
    expect(mockEnqueueQueuedSubmission).toHaveBeenCalledWith(
      'chat-1',
      expect.objectContaining({
        parts: [{ part_kind: 'text', content: 'queued msg' }],
        parentId: 'm1-id',
        status: 'queued',
      }),
      expect.anything(),
    );
    // Composer cleared, badge visible, nothing dispatched by the component.
    expect(getTextarea()).toHaveValue('');
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();

    // Streaming ending does NOT make this component dispatch — release is
    // the store's job (terminal response_end), not an isStreaming effect.
    setStreaming(null);
    await act(async () => {});
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });

  it('rejects a second enqueue with a visible toast and keeps the composer text', async () => {
    setStreaming('chat-1');
    mockStoreState.queuedSubmissions = {
      'chat-1': {
        parts: [{ part_kind: 'text', content: 'first' }],
        parentId: null,
        followsExecutionId: 'exec-1',
        status: 'queued',
      },
    };
    const { container } = renderChatInput({ chatId: 'chat-1' });

    fireEvent.change(getTextarea(), { target: { value: 'second' } });
    fireEvent.submit(getForm(container));

    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'A message is already queued',
          variant: 'destructive',
        }),
      ),
    );
    // First item untouched; composer text preserved for the analyst.
    expect(mockStoreState.queuedSubmissions['chat-1'].parts).toEqual([
      { part_kind: 'text', content: 'first' },
    ]);
    expect(getTextarea()).toHaveValue('second');
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });

  it('clicking the Queued badge flips to editing and restores text to the composer', async () => {
    setStreaming('chat-1');
    mockStoreState.queuedSubmissions = {
      'chat-1': {
        parts: [{ part_kind: 'text', content: 'edit me' }],
        parentId: null,
        followsExecutionId: 'exec-1',
        status: 'queued',
      },
    };
    renderChatInput({ chatId: 'chat-1' });

    expect(screen.getByText('Queued')).toBeInTheDocument();
    fireEvent.click(screen.getByTitle('Click to edit queued message'));

    expect(mockUpdateQueuedSubmissionStatus).toHaveBeenCalledWith(
      'chat-1',
      'editing',
    );
    expect(getTextarea()).toHaveValue('edit me');
    // Editing item never auto-sends
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });

  it('the X button explicitly dequeues the item', () => {
    setStreaming('chat-1');
    mockStoreState.queuedSubmissions = {
      'chat-1': {
        parts: [{ part_kind: 'text', content: 'drop me' }],
        parentId: null,
        followsExecutionId: 'exec-1',
        status: 'queued',
      },
    };
    renderChatInput({ chatId: 'chat-1' });

    fireEvent.click(screen.getByLabelText('Cancel queued message'));
    expect(mockDequeueQueuedSubmission).toHaveBeenCalledWith('chat-1');
  });

  it('a failed item is shown as Failed and can be edited for retry', () => {
    mockStoreState.queuedSubmissions = {
      'chat-1': {
        parts: [{ part_kind: 'text', content: 'try again' }],
        parentId: null,
        followsExecutionId: 'exec-1',
        status: 'failed',
        error: 'boom',
      },
    };
    renderChatInput({ chatId: 'chat-1' });

    expect(screen.getByText('Failed')).toBeInTheDocument();
    fireEvent.click(
      screen.getByTitle('Send failed — click to edit and retry'),
    );
    expect(getTextarea()).toHaveValue('try again');
  });

  it("does not queue when chatId is 'new' (no real chat to follow)", async () => {
    setStreaming('new');
    const { container } = renderChatInput({ chatId: 'new' });

    fireEvent.change(getTextarea(), { target: { value: 'draft' } });
    fireEvent.submit(getForm(container));
    await act(async () => {});

    expect(mockEnqueueQueuedSubmission).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// WorkspaceObjectChips
// ---------------------------------------------------------------------------

describe('workspace object chips', () => {
  const wsItems = [
    {
      id: 'ds-1',
      title: 'Ship Tracks',
      dimensions: { tabular: { columns: [{ name: 'a' }, { name: 'b' }] } },
    },
    { id: 'ds-2', title: undefined, dimensions: undefined },
    { id: 'ds-3', title: 'Hidden', dimensions: { tabular: { columns: [] } } },
  ];

  it('renders nothing when no datasets are visible', () => {
    mockWorkspaceObjectsData = wsItems;
    renderChatInput({ chatId: 'chat-1' });
    expect(screen.queryByText('Ship Tracks')).not.toBeInTheDocument();
  });

  it('renders nothing while the bound ids are still resolving', () => {
    showOnMap('ds-1');
    mockWorkspaceObjectsData = undefined;
    renderChatInput({ chatId: 'chat-1' });
    expect(screen.queryByText('Ship Tracks')).not.toBeInTheDocument();
  });

  it('renders a chip per map-bound dataset with title, column tooltip and capability icons', () => {
    showOnMap('ds-1', 'ds-2');
    useCapabilityStore.setState({
      capabilities: {
        'ds-1': { isSpatial: true, isTemporal: true },
        'ds-2': { isSpatial: false, isTemporal: false },
      } as any,
    });
    mockWorkspaceObjectsData = wsItems;
    renderChatInput({ chatId: 'chat-1' });

    // visible dataset with title
    expect(screen.getByText('Ship Tracks')).toBeInTheDocument();
    expect(screen.getByTitle('Ship Tracks (2 columns)')).toBeInTheDocument();
    // dataset without title falls back to id, 0 columns
    expect(screen.getByText('ds-2')).toBeInTheDocument();
    expect(screen.getByTitle('ds-2 (0 columns)')).toBeInTheDocument();
    // non-visible dataset excluded
    expect(screen.queryByText('Hidden')).not.toBeInTheDocument();
    // spatial + temporal icons only for ds-1
    expect(screen.getAllByTestId('icon-Globe')).toHaveLength(1);
    expect(screen.getAllByTestId('icon-Clock')).toHaveLength(1);
  });
});
