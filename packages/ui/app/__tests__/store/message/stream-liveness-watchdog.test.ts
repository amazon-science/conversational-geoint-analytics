/**
 * Liveness-aware stream reconnect.
 *
 * The frozen-UI failure mode: during a long silent tool call, every
 * reconnect delivers zero new events (there are none yet), so a
 * progress-only reconnect budget exhausts in ~a minute and the client gives
 * up while the agent is still working. The fix checks
 * /executions/{id}/status on every drop:
 *   - execution alive  → reset the budget, keep re-attaching from lastSeq
 *   - execution dead   → replay the buffer tail once (terminal event
 *                        included), then stop
 *   - status unreachable → fall back to the plain budget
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
    isMessageResearching: () => false,
    getResearchPhase: () => null,
  };
  const get = () => state;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

const frame = (data: any) => ({ event: data.type, data });

describe('startMessageGeneration liveness watchdog', () => {
  let warnSpy: jest.SpyInstance;
  let errorSpy: jest.SpyInstance;
  beforeEach(() => {
    warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  });
  afterEach(() => {
    warnSpy.mockRestore();
    errorSpy.mockRestore();
  });

  it('passes the idle watchdog option to the stream', async () => {
    const { get, set } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-w0' }),
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_end',
              response_id: 'exec-w0',
              sequence: 1,
              status: 'complete',
              metadata: {},
            });
          })(),
        ),
        getExecutionStatus: jest.fn(),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-w', 'hi', null);

    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledWith(
      'exec-w0',
      expect.anything(),
      undefined,
      expect.objectContaining({ idleTimeoutMs: expect.any(Number) }),
    );
  });

  it('never exhausts the reconnect budget while the execution is alive', async () => {
    const { get, set } = makeStore();
    // 8 consecutive drops with ZERO events (> MAX_RECONNECTS of 5) — the
    // pre-fix loop gave up after 6 attempts. Status says "running"
    // throughout, so the loop must keep re-attaching until the terminal
    // event on attempt 9.
    let calls = 0;
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-w1' }),
        streamExecutionEvents: jest.fn(() => {
          calls += 1;
          if (calls <= 8) {
            return (async function* () {})();
          }
          return (async function* () {
            yield frame({
              type: 'response_end',
              response_id: 'exec-w1',
              sequence: 1,
              status: 'complete',
              metadata: {},
            });
          })();
        }),
        getExecutionStatus: jest
          .fn()
          .mockResolvedValue({ execution_id: 'exec-w1', status: 'running' }),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-w', 'silent tool', null);

    expect(calls).toBe(9);
    expect(client.entmoot.getExecutionStatus).toHaveBeenCalledTimes(8);
    expect(get().isStreaming).toBe(false);
  }, 30_000);

  it('replays the buffer tail and stops when the execution is dead', async () => {
    const { get, set } = makeStore();
    const replayed = [
      {
        type: 'content',
        response_id: 'exec-w2',
        sequence: 4,
        content: 'finale',
      },
      {
        type: 'response_end',
        response_id: 'exec-w2',
        sequence: 5,
        status: 'complete',
        metadata: {},
      },
    ];
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-w2' }),
        // Stream delivers some progress then drops; execution completed
        // while we were disconnected.
        streamExecutionEvents: jest.fn(() =>
          (async function* () {
            yield frame({
              type: 'response_start',
              response_id: 'exec-w2',
              request_id: 'req-w2',
              chat_id: 'chat-w',
              sequence: 3,
            });
          })(),
        ),
        getExecutionStatus: jest
          .fn()
          .mockResolvedValue({ execution_id: 'exec-w2', status: 'completed' }),
        resumeExecutionEvents: jest.fn().mockResolvedValue(replayed),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-w', 'finish offline', null);

    // Exactly one live attempt — a terminal execution is not reconnected to.
    expect(client.entmoot.streamExecutionEvents).toHaveBeenCalledTimes(1);
    expect(client.entmoot.getExecutionStatus).toHaveBeenCalledTimes(1);
    // Replay resumed from the last live sequence, so the terminal events
    // reached the handler pipeline instead of being lost with the connection.
    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith('exec-w2', 3);
    expect(get().isStreaming).toBe(false);
  });

  it('falls back to the reconnect budget when the status check fails', async () => {
    const { get, set } = makeStore();
    const client: any = {
      entmoot: {
        submitExecution: jest.fn().mockResolvedValue({ execution_id: 'exec-w3' }),
        // Every connection dies immediately with no events.
        streamExecutionEvents: jest.fn(() => (async function* () {})()),
        getExecutionStatus: jest.fn().mockRejectedValue(new Error('503')),
      },
    };

    await startMessageGeneration(client, get, set, 'chat-w', 'void', null);

    // 1 initial + 5 budgeted reconnects, then gives up.
    expect(client.entmoot.streamExecutionEvents.mock.calls.length).toBe(6);
    expect(get().isStreaming).toBe(false);
  }, 40_000);
});
