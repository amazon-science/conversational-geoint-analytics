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

/**
 * Regression: stale localStorage resume state duplicating chat content.
 *
 * A tab closed mid-generation leaves the response in activeGenerations with
 * a mid-stream lastEventSequence. On the next chat load, fetchMessages has
 * already restored the COMPLETE persisted message (full text, timeline from
 * parts). Replaying the tail of the event buffer on top of that appends the
 * same tokens again — duplicated/garbled content until a hard refresh.
 * A message the store already holds in a terminal state must never resume.
 */
describe('resumeStream terminal-message guard', () => {
  const flush = () => new Promise((r) => setTimeout(r, 20));

  const makeClient = () => ({
    entmoot: {
      resumeExecutionEvents: jest.fn().mockResolvedValue([]),
    },
  });

  // resumeStream dedupes by responseId within 1s (resumeCallTracker), so
  // every test uses its own id.
  const makeState = (respId: string, status: string) => ({
    messages: {
      [respId]: {
        message_id: respId,
        chat_id: 'chat-1',
        kind: 'response',
        status,
        parts: [{ part_kind: 'text', content: 'complete text' }],
      },
    },
    lastEventSequence: { [respId]: 17 },
    activeGenerations: new Set([respId]),
    activeGenerationChats: { [respId]: 'chat-1' },
  });

  it.each(['complete', 'error', 'cancelled', 'incomplete'])(
    'does not replay the buffer for a message already %s in the store',
    async (status) => {
      const respId = `resp-${status}`;
      const client = makeClient();
      const state = makeState(respId, status);
      const set = jest.fn();

      resumeStream(client, respId, () => state, set);
      await flush();

      expect(client.entmoot.resumeExecutionEvents).not.toHaveBeenCalled();
    },
  );

  it('cleans the terminal message out of active generation tracking', async () => {
    const client = makeClient();
    const state = makeState('resp-cleanup', 'complete');

    let captured: any = null;
    const set = jest.fn((updater: any) => {
      captured = typeof updater === 'function' ? updater(state) : updater;
    });

    resumeStream(client, 'resp-cleanup', () => state, set);
    await flush();

    expect(captured).not.toBeNull();
    expect(Array.from(captured.activeGenerations)).not.toContain('resp-cleanup');
    expect(captured.activeGenerationChats).not.toHaveProperty('resp-cleanup');
  });

  it('still resumes a message that is mid-stream (non-terminal)', async () => {
    const client = makeClient();
    const state = makeState('resp-live', 'streaming');
    const set = jest.fn();

    resumeStream(client, 'resp-live', () => state, set);
    await flush();

    expect(client.entmoot.resumeExecutionEvents).toHaveBeenCalledWith(
      'resp-live',
      17,
    );
  });
});
