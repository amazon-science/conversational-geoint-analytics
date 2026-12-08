/**
 * Mid-generation stream reconnect.
 *
 * The reported bug: the chat stops following the agent mid-turn and a
 * browser refresh "pulls in" the missing conversation. Cause: a dropped SSE
 * connection ends the client's async generator CLEANLY — indistinguishable
 * from completion — while the agent keeps producing server-side. The stream
 * loop must reconnect from the last seen sequence until it sees a terminal
 * event (response_end/error), an abort, or exhausts its reconnect budget.
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));
jest.mock('@/lib/store/settings-slice', () => ({
  useSettingsStore: {
    getState: () => ({ selectedAgentId: 'chat' }),
  },
}));

let startMessageGeneration: any;

beforeAll(async () => {
  const core = await import('@/lib/store/message/message-core');
  startMessageGeneration = core.startMessageGeneration;
});

function makeStore() {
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
  };
  const get = () => state;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

const frame = (data: any) => ({ event: data.type, data });

describe('startMessageGeneration stream reconnect', () => {
  let warnSpy: jest.SpyInstance;
  beforeEach(() => {
    warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  });
  afterEach(() => warnSpy.mockRestore());

  it('reconnects after a clean drop and resumes from the last sequence', async () => {
    const { get, set } = makeStore();
    const streamCalls: Array<number | undefined> = [];

    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-r1' }),
        streamExecutionEvents: jest.fn((id: string, _sig: any, after?: number) => {
          streamCalls.push(after);
          if (streamCalls.length === 1) {
            // First connection: delivers a couple of events, then drops
            // cleanly with NO terminal event.
            return (async function* () {
              yield frame({
                type: 'response_start',
                response_id: 'exec-r1',
                request_id: 'req-r1',
                chat_id: 'chat-r',
                sequence: 2,
              });
              yield frame({
                type: 'content',
                response_id: 'exec-r1',
                sequence: 3,
                content: 'partial…',
              });
            })();
          }
          // Reconnect: finishes the generation.
          return (async function* () {
            yield frame({
              type: 'content',
              response_id: 'exec-r1',
              sequence: 4,
              content: ' done',
            });
            yield frame({
              type: 'response_end',
              response_id: 'exec-r1',
              sequence: 5,
              status: 'complete',
              metadata: {},
            });
          })();
        }),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-r', 'hello', null);

    expect(streamCalls.length).toBe(2);
    // Second connection resumed from the last delivered sequence.
    expect(streamCalls[1]).toBe(3);
    expect(get().isStreaming).toBe(false);
  });

  it('does not reconnect after a terminal event', async () => {
    const { get, set } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-r2' }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_start',
              response_id: 'exec-r2',
              request_id: 'req-r2',
              chat_id: 'chat-r',
              sequence: 1,
            });
            yield frame({
              type: 'response_end',
              response_id: 'exec-r2',
              sequence: 2,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-r', 'hi', null);

    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledTimes(1);
  });

  it('gives up after repeated drops with no progress', async () => {
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    const { get, set } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-r3' }),
        // Every connection dies immediately with no events.
        streamExecutionEvents: jest.fn(() => (async function* () {})()),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-r', 'void', null);

    // 1 initial + 5 reconnects, then gives up rather than looping forever.
    expect(client.entmoot.streamExecutionEvents.mock.calls.length).toBe(6);
    expect(get().isStreaming).toBe(false);
    errorSpy.mockRestore();
  }, 30_000);

  it('a mid-stream network error triggers reconnect, not failure', async () => {
    const { get, set } = makeStore();
    let call = 0;
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-r4' }),
        streamExecutionEvents: jest.fn(() => {
          call += 1;
          if (call === 1) {
            return (async function* () {
              yield frame({
                type: 'response_start',
                response_id: 'exec-r4',
                request_id: 'req-r4',
                chat_id: 'chat-r',
                sequence: 1,
              });
              throw new TypeError('network error');
            })();
          }
          return (async function* () {
            yield frame({
              type: 'response_end',
              response_id: 'exec-r4',
              sequence: 2,
              status: 'complete',
              metadata: {},
            });
          })();
        }),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-r', 'flaky', null);

    expect(call).toBe(2);
    expect(get().error).toBeNull();
    expect(get().isStreaming).toBe(false);
  });
});
