/**
 * SaveArtifact tool returns surface as artifacts in the chat UI store.
 *
 * SaveArtifact runs through the sandbox SDK, so its result arrives as a
 * compact tool_return (WorkspaceRef fields), not a dedicated artifact event.
 * onToolReturnEvent must map it to a persisted artifact stub (content lazy-
 * loads from xylem), auto-open the artifacts viewport on the live path only,
 * and stay idempotent under replay.
 */

import { MessageState } from '@/lib/store/message/message-types';
import {
  onToolReturnEvent,
  withReplay,
} from '@/lib/store/message/message-handlers';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { useViewportStore } from '@/lib/store/viewport-slice';
import { handleUIAction } from '@/lib/store/ui-action-handler';
import type { LayoutNode } from '@/lib/types/viewport-types';

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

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

jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));

/** The layout the open conversation is read from (lib/store/open-chat.ts). */
function seedOpenChat(chatId?: string) {
  useViewportStore.setState({
    layout: {
      type: 'viewport',
      id: 'vp-chat',
      viewport: 'chat',
      state: chatId ? { chatId } : undefined,
    } as LayoutNode,
    layoutHydrated: true,
    floatingViewport: null,
  });
}

function makeToolReturn(overrides: Record<string, unknown> = {}) {
  return {
    type: 'tool_return',
    response_id: 'resp-1',
    sequence: 5,
    tool_name: 'roots-platform-artifacts_SaveArtifact',
    tool_id: 'tool-1',
    result: {
      id: 'art-42',
      title: 'Threat Report',
      mime_type: 'text/html',
      size: 1024,
      structure: 'unstructured',
    },
    ...overrides,
  };
}

describe('onToolReturnEvent → artifact surfacing', () => {
  let mockState: Partial<MessageState>;
  const getMock = jest.fn(() => mockState as MessageState);
  const setMock = jest.fn((updater) => {
    if (typeof updater === 'function') {
      mockState = { ...mockState, ...updater(mockState) };
    } else {
      mockState = { ...mockState, ...updater };
    }
  });

  beforeEach(() => {
    mockState = { messageMetadata: {} };
    getMock.mockClear();
    setMock.mockClear();
    (handleUIAction as jest.Mock).mockClear();
    useChatUIStore.setState({
      artifacts: [],
      activeArtifactId: null,
    });
    seedOpenChat('chat-9');
  });

  it('creates a persisted artifact stub from a SaveArtifact return', () => {
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts).toHaveLength(1);
    expect(artifacts[0]).toMatchObject({
      id: 'art-42',
      title: 'Threat Report',
      content: '',
      type: 'html',
      persisted: true,
      chatId: 'chat-9',
      messageId: 'resp-1',
    });
  });

  it('tags the artifact with the conversation the chat viewport has open', () => {
    // The tag used to come from a chat-ui store field nothing ever wrote, so
    // EVERY agent artifact was stored untagged and the pane's filter could not
    // discriminate. It is read from the open chat surface instead.
    seedOpenChat('chat-live');
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    expect(useChatUIStore.getState().artifacts[0].chatId).toBe('chat-live');
  });

  it('leaves the artifact untagged when no conversation is open', () => {
    // Untagged is what keeps it visible from every conversation — better than
    // binding it to a chat that was never open.
    seedOpenChat();
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    expect(useChatUIStore.getState().artifacts[0].chatId).toBeUndefined();
  });

  it('does not tag with an unsent conversation, which has no id yet', () => {
    seedOpenChat('new');
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    expect(useChatUIStore.getState().artifacts[0].chatId).toBeUndefined();
  });

  it('auto-opens the artifacts viewport on the live path', () => {
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    expect(handleUIAction).toHaveBeenCalledWith({
      action: 'ensure_viewport',
      params: { viewport_type: 'artifacts' },
    });
  });

  it('does not open the viewport under replay', () => {
    withReplay(() => {
      onToolReturnEvent(getMock, setMock, makeToolReturn() as any);
    });

    expect(useChatUIStore.getState().artifacts).toHaveLength(1);
    expect(handleUIAction).not.toHaveBeenCalled();
  });

  it('ignores non-SaveArtifact tool returns', () => {
    onToolReturnEvent(
      getMock,
      setMock,
      makeToolReturn({ tool_name: 'xylem-data_Query' }) as any,
    );

    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
  });

  it('ignores results without a string id', () => {
    onToolReturnEvent(
      getMock,
      setMock,
      makeToolReturn({ result: { text: 'Executed UI actions.' } }) as any,
    );
    onToolReturnEvent(
      getMock,
      setMock,
      makeToolReturn({ result: 'plain text' }) as any,
    );
    onToolReturnEvent(getMock, setMock, makeToolReturn({ result: null }) as any);

    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
  });

  it('falls back to markdown for unknown mime types', () => {
    onToolReturnEvent(
      getMock,
      setMock,
      makeToolReturn({
        result: { id: 'art-1', title: 'R', mime_type: 'application/x-unknown' },
      }) as any,
    );

    expect(useChatUIStore.getState().artifacts[0].type).toBe('markdown');
  });

  it('is idempotent — repeat delivery neither duplicates nor clobbers', () => {
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);
    useChatUIStore.getState().updateArtifact('art-42', { content: '<h1>hi</h1>' });

    // Same event replayed (e.g. fetchMessages on chat navigation).
    withReplay(() => {
      onToolReturnEvent(getMock, setMock, makeToolReturn() as any);
    });

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts).toHaveLength(1);
    expect(artifacts[0].content).toBe('<h1>hi</h1>');
  });

  it('dedupes toolReturns metadata by tool_id', () => {
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);
    onToolReturnEvent(getMock, setMock, makeToolReturn() as any);

    const returns = mockState.messageMetadata?.['resp-1']?.toolReturns ?? [];
    expect(returns).toHaveLength(1);
  });
});
