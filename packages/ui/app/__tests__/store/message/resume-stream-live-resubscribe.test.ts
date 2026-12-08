/**
 * resumeStream live re-subscribe.
 *
 * The JSON replay endpoint returns a snapshot. For an execution that is
 * still running (no response_end in the snapshot), resumeStream must
 * re-attach to the live SSE stream from the snapshot's last sequence — or
 * the resumed view silently stalls. A terminal snapshot must NOT open a
 * live stream. A failing live stream reconnects like startMessageGeneration's.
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
jest.mock('@/lib/store/workspace-slice', () => ({
  useWorkspaceStore: {
    getState: () => ({ activeWorkspaceId: null }),
  },
}));

let resumeStream: any;

beforeAll(async () => {
  const mod = await import('@/lib/store/message/message-handlers');
  resumeStream = mod.resumeStream;
});

function makeGetSet() {
  let state: any = {
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    lastEventSequence: {},
    eventTimeline: {},
    messageMetadata: {},
    researchProgress: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { bufferedEvents: 0 },
    activeGenerations: new Set(),
    activeGenerationChats: {},
    isStreaming: false,
    currentStreamingId: null,
    notifications: [],
  };
  const get = () => state;
  const set = (updater: any) => {
    const patch = typeof updater === 'function' ? updater(state) : updater;
    state = { ...state, ...patch };
  };
  return { get, set, state: () => state };
}

async function* fakeStream(frames: any[]) {
  for (const f of frames) yield f;
}

describe('resumeStream live re-subscribe', () => {
  it('re-attaches to the live stream when the snapshot has no terminal event', async () => {
    const { get, set } = makeGetSet();
    const streamSpy = jest.fn((_id: string, _signal: any, _after?: number) =>
      fakeStream([
        {
          data: {
            type: 'response_end',
            response_id: 'resp-live-1',
            sequence: 9,
            status: 'complete',
            metadata: {},
          },
        },
      ]),
    );
    const client = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([
          { type: 'status', response_id: 'resp-live-1', sequence: 4, status: 'working' },
        ]),
        streamExecutionEvents: streamSpy,
      },
    };

    resumeStream(client, 'resp-live-1', get, set);
    await new Promise((r) => setTimeout(r, 50));

    expect(streamSpy).toHaveBeenCalledTimes(1);
    // Resumes from the snapshot's max sequence, not from scratch.
    expect(streamSpy.mock.calls[0][2]).toBe(4);
  });

  it('does not open a live stream when the snapshot ends with response_end', async () => {
    const { get, set } = makeGetSet();
    const streamSpy = jest.fn();
    const client = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([
          {
            type: 'response_end',
            response_id: 'resp-done-1',
            sequence: 7,
            status: 'complete',
            metadata: {},
          },
        ]),
        streamExecutionEvents: streamSpy,
      },
    };

    resumeStream(client, 'resp-done-1', get, set);
    await new Promise((r) => setTimeout(r, 50));

    expect(streamSpy).not.toHaveBeenCalled();
  });

  it('does not open a live stream when the snapshot ends with error', async () => {
    const { get, set } = makeGetSet();
    const streamSpy = jest.fn();
    const client = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockResolvedValue([
          {
            type: 'error',
            response_id: 'resp-err-1',
            sequence: 3,
            error_type: 'Boom',
            message: 'failed',
          },
        ]),
        streamExecutionEvents: streamSpy,
      },
    };

    resumeStream(client, 'resp-err-1', get, set);
    await new Promise((r) => setTimeout(r, 50));

    expect(streamSpy).not.toHaveBeenCalled();
  });

  it('a failing live stream is retried, not thrown, and the final tail replayed', async () => {
    const { get, set } = makeGetSet();
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    const resumeSpy = jest
      .fn()
      .mockResolvedValueOnce([
        { type: 'status', response_id: 'resp-fail-1', sequence: 1, status: 'working' },
      ])
      .mockResolvedValueOnce([]);
    const client = {
      entmoot: {
        resumeExecutionEvents: resumeSpy,
        streamExecutionEvents: jest.fn(() => {
          return (async function* () {
            throw new Error('network');
          })();
        }),
        // The execution finished while the stream was down.
        getExecutionStatus: jest.fn().mockResolvedValue({ status: 'completed' }),
      },
    };

    resumeStream(client, 'resp-fail-1', get, set);
    await new Promise((r) => setTimeout(r, 50));

    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('errored mid-stream'),
      expect.any(Error),
    );
    // Snapshot, then the terminal-tail replay from the last sequence.
    expect(resumeSpy).toHaveBeenCalledTimes(2);
    expect(resumeSpy.mock.calls[1]).toEqual(['resp-fail-1', 1]);
    warnSpy.mockRestore();
  });
});
