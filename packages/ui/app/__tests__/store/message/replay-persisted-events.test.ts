/**
 * replayPersistedEvents repopulates side-effect stores from persisted parts
 * without live-stream effects, and stays idempotent across repeated replays
 * (fetchMessages runs on every chat navigation).
 */

import { MessageState } from '@/lib/store/message/message-types';
import {
  replayPersistedEvents,
  isReplaying,
} from '@/lib/store/message/message-handlers';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { useCitationStore } from '@/lib/store/citation-slice';
import { handleUIAction } from '@/lib/store/ui-action-handler';

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));

function makeState(overrides: Partial<MessageState> = {}): Partial<MessageState> {
  return {
    messageMetadata: {},
    messages: {
      'resp-1': {
        message_id: 'resp-1',
        chat_id: 'chat-1',
        kind: 'response',
        parts: [],
        status: 'complete',
      } as any,
    },
    chatDocuments: {},
    chatCitations: {},
    isStreaming: false,
    notifications: [],
    appendToMessage: jest.fn(),
    ...overrides,
  };
}

const artifactReturn = {
  type: 'tool_return',
  response_id: 'resp-1',
  sequence: 3,
  tool_name: 'roots-platform-artifacts_SaveArtifact',
  tool_id: 'tool-7',
  result: { id: 'art-9', title: 'Summary', mime_type: 'text/markdown' },
};

const citationEvent = {
  type: 'citation',
  response_id: 'resp-1',
  sequence: 4,
  citation_id: 'cit-1',
  document_id: 'doc-1',
  text: 'quoted passage',
  document_title: 'Source Doc',
  document_pointer: 's3://bucket/doc.pdf',
};

const documentEvent = {
  type: 'document',
  response_id: 'resp-1',
  sequence: 5,
  document_id: 'doc-1',
  title: 'Source Doc',
  pointer: 's3://bucket/doc.pdf',
  mime_type: 'application/pdf',
};

describe('replayPersistedEvents', () => {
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
    mockState = makeState();
    getMock.mockClear();
    setMock.mockClear();
    (handleUIAction as jest.Mock).mockClear();
    useChatUIStore.setState({
      artifacts: [],
      activeArtifactId: null,
    });
    useCitationStore.getState().reset();
  });

  it('repopulates the artifact store without opening the viewport', () => {
    replayPersistedEvents(getMock, setMock, [artifactReturn] as any);

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts).toHaveLength(1);
    expect(artifacts[0]).toMatchObject({
      id: 'art-9',
      type: 'markdown',
      persisted: true,
    });
    expect(handleUIAction).not.toHaveBeenCalled();
  });

  it('repopulates the citation store and sidebar maps', () => {
    replayPersistedEvents(
      getMock,
      setMock,
      [citationEvent, documentEvent] as any,
    );

    const citations = useCitationStore.getState();
    expect(citations.citations['cit-1']).toBeDefined();
    expect(citations.citationsByResponse['resp-1']).toEqual(['cit-1']);
    expect(citations.documents['doc-1']).toBeDefined();

    expect(mockState.chatCitations?.['chat-1']).toHaveLength(1);
    expect(mockState.chatDocuments?.['chat-1']).toHaveLength(1);
  });

  it('is idempotent across repeated replays', () => {
    const events = [artifactReturn, citationEvent, documentEvent] as any;
    replayPersistedEvents(getMock, setMock, events);
    replayPersistedEvents(getMock, setMock, events);
    replayPersistedEvents(getMock, setMock, events);

    expect(useChatUIStore.getState().artifacts).toHaveLength(1);
    expect(useCitationStore.getState().citationsByResponse['resp-1']).toEqual([
      'cit-1',
    ]);
    expect(mockState.chatCitations?.['chat-1']).toHaveLength(1);
    expect(mockState.chatDocuments?.['chat-1']).toHaveLength(1);
    expect(
      mockState.messageMetadata?.['resp-1']?.toolReturns,
    ).toHaveLength(1);
  });

  it('does not clobber lazy-loaded artifact content', () => {
    replayPersistedEvents(getMock, setMock, [artifactReturn] as any);
    useChatUIStore.getState().updateArtifact('art-9', { content: '# body' });

    replayPersistedEvents(getMock, setMock, [artifactReturn] as any);

    expect(useChatUIStore.getState().artifacts[0].content).toBe('# body');
  });

  it('does not fire the citation re-render poke on replay', () => {
    replayPersistedEvents(getMock, setMock, [citationEvent] as any);
    expect(mockState.appendToMessage).not.toHaveBeenCalled();
  });

  it('skips content/reasoning/error/tool_call events', () => {
    const before = { ...mockState };
    replayPersistedEvents(
      getMock,
      setMock,
      [
        { type: 'content', response_id: 'resp-1', sequence: 1, content: 'hi' },
        { type: 'reasoning', response_id: 'resp-1', sequence: 2, text: 'hmm' },
        {
          type: 'tool_call',
          response_id: 'resp-1',
          sequence: 3,
          tool_name: 'x',
          tool_id: 't',
          tool_args: {},
        },
        {
          type: 'error',
          response_id: 'resp-1',
          sequence: 4,
          error_type: 'E',
          message: 'boom',
        },
      ] as any,
    );

    // No state mutated, no streaming flags flipped.
    expect(mockState.isStreaming).toBe(before.isStreaming);
    expect(mockState.notifications).toEqual([]);
    expect(mockState.messages?.['resp-1'].parts).toEqual([]);
  });

  it('one bad event does not break the rest of the replay', () => {
    const bad = { type: 'tool_return' } as any; // missing everything
    replayPersistedEvents(getMock, setMock, [bad, artifactReturn] as any);

    expect(useChatUIStore.getState().artifacts).toHaveLength(1);
  });

  it('clears the replay flag even if a handler throws', () => {
    const throwing = {
      type: 'citation',
      response_id: 'resp-1',
      // document_id missing → handler warns and returns; force a throw via
      // a poisoned getter instead.
    } as any;
    Object.defineProperty(throwing, 'document_id', {
      get() {
        throw new Error('poisoned');
      },
    });

    replayPersistedEvents(getMock, setMock, [throwing] as any);
    expect(isReplaying()).toBe(false);
  });
});
