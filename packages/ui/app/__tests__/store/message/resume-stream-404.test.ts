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

describe('resumeStream 404 handling', () => {
  let consoleSpy: jest.SpyInstance;

  beforeEach(() => {
    consoleSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    consoleSpy.mockRestore();
  });

  it('silently ignores 404 errors', async () => {
    const client = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockRejectedValue({ status: 404 }),
      },
    };
    const get = () => ({
      messages: {},
      lastEventSequence: {},
    });

    resumeStream(client, 'resp-404', get, undefined);
    await new Promise((r) => setTimeout(r, 50));

    expect(consoleSpy).not.toHaveBeenCalled();
  });

  it('logs non-404 errors', async () => {
    const client = {
      entmoot: {
        resumeExecutionEvents: jest.fn().mockRejectedValue({ status: 500 }),
      },
    };
    const get = () => ({
      messages: {},
      lastEventSequence: {},
    });

    resumeStream(client, 'resp-500', get, undefined);
    await new Promise((r) => setTimeout(r, 50));

    expect(consoleSpy).toHaveBeenCalled();
  });
});
