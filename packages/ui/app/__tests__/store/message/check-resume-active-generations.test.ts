jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));
jest.mock('@/lib/store/workspace-slice', () => ({
  useWorkspaceStore: {
    getState: () => ({ activeWorkspaceId: null }),
  },
}));

import {
  setStreamControl,
  clearStreamControl,
} from '@/lib/store/message/sse-abort';

let checkAndResumeActiveGenerations: any;

beforeAll(async () => {
  const mod = await import('@/lib/store/message/message-handlers');
  checkAndResumeActiveGenerations = mod.checkAndResumeActiveGenerations;
});

afterEach(() => {
  clearStreamControl('chat-1');
});

describe('checkAndResumeActiveGenerations double-subscribe guard', () => {
  let mockClient: any;

  beforeEach(() => {
    mockClient = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([]),
      },
    };
  });

  const makeState = (activeResponseId: string, chatId: string) => ({
    messages: {},
    lastEventSequence: {},
    activeGenerations: new Set([activeResponseId]),
    activeGenerationChats: { [activeResponseId]: chatId },
  });

  it('skips resume when an active SSE stream exists for the chat', () => {
    const state = makeState('resp-1', 'chat-1');
    const get = () => state;
    const set = jest.fn();

    // Simulate an active, non-aborted stream control
    const abortController = new AbortController();
    setStreamControl('chat-1', {
      abortController,
      executionId: 'exec-1',
      client: mockClient as any,
    });

    checkAndResumeActiveGenerations(mockClient, 'chat-1', get, set);

    // resumeExecutionEvents should NOT be called — stream is already active
    expect(mockClient.entmoot.resumeExecutionEvents).not.toHaveBeenCalled();
  });

  it('resumes when the existing stream has been aborted', () => {
    const state = makeState('resp-2', 'chat-1');
    const get = () => state;
    const set = jest.fn();

    // Simulate an aborted stream control
    const abortController = new AbortController();
    abortController.abort();
    setStreamControl('chat-1', {
      abortController,
      executionId: 'exec-2',
      client: mockClient as any,
    });

    checkAndResumeActiveGenerations(mockClient, 'chat-1', get, set);

    // Should resume because the existing stream is aborted
    expect(mockClient.entmoot.resumeExecutionEvents).toHaveBeenCalled();
  });

  it('resumes when no stream control exists for the chat', () => {
    const state = makeState('resp-3', 'chat-1');
    const get = () => state;
    const set = jest.fn();

    // No stream control set — cleared in afterEach
    checkAndResumeActiveGenerations(mockClient, 'chat-1', get, set);

    expect(mockClient.entmoot.resumeExecutionEvents).toHaveBeenCalled();
  });

  it('does not resume generations belonging to a different chat', () => {
    const state = makeState('resp-4', 'chat-other');
    const get = () => state;
    const set = jest.fn();

    checkAndResumeActiveGenerations(mockClient, 'chat-1', get, set);

    expect(mockClient.entmoot.resumeExecutionEvents).not.toHaveBeenCalled();
  });
});

describe('checkAndResumeActiveGenerations server-driven discovery', () => {
  const flush = () => new Promise((r) => setTimeout(r, 0));

  const makeEmptyState = () => ({
    messages: {},
    lastEventSequence: {},
    activeGenerations: new Set<string>(),
    activeGenerationChats: {},
  });

  afterEach(() => {
    clearStreamControl('chat-1');
  });

  it('resumes a running execution the server reports for this chat', async () => {
    const client: any = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([]),
        listExecutions: jest.fn().mockResolvedValue({
          items: [
            { id: 'exec-srv-1', session_id: 'chat-1', status: 'running' },
            { id: 'exec-other', session_id: 'chat-9', status: 'running' },
          ],
        }),
      },
    };
    const state = makeEmptyState();

    checkAndResumeActiveGenerations(client, 'chat-1', () => state, jest.fn());
    await flush();

    expect(client.entmoot.listExecutions).toHaveBeenCalledWith({
      status: 'running',
      limit: 50,
    });
    // Only this chat's execution resumed — not the other chat's.
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledTimes(1);
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith(
      'exec-srv-1',
      undefined,
    );
  });

  it('does not double-resume an execution already resumed locally', async () => {
    const client: any = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([]),
        listExecutions: jest.fn().mockResolvedValue({
          items: [{ id: 'resp-local', session_id: 'chat-1', status: 'running' }],
        }),
      },
    };
    const state = {
      messages: {},
      lastEventSequence: {},
      activeGenerations: new Set(['resp-local']),
      activeGenerationChats: { 'resp-local': 'chat-1' },
    };

    checkAndResumeActiveGenerations(client, 'chat-1', () => state, jest.fn());
    await flush();

    // Once from the local fast path; the server sweep must skip it.
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledTimes(1);
  });

  it('survives a failing server query', async () => {
    const client: any = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([]),
        listExecutions: jest.fn().mockRejectedValue(new Error('503')),
      },
    };
    const state = makeEmptyState();

    expect(() =>
      checkAndResumeActiveGenerations(client, 'chat-1', () => state, jest.fn()),
    ).not.toThrow();
    await flush();
  });

  it('survives a client without listExecutions', async () => {
    const client: any = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([]),
      },
    };
    const state = makeEmptyState();

    expect(() =>
      checkAndResumeActiveGenerations(client, 'chat-1', () => state, jest.fn()),
    ).not.toThrow();
    await flush();
  });
});
