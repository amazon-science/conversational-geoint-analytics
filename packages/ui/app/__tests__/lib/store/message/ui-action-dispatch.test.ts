/**
 * #529 — a ui_action StreamingEvent must be dispatched to the validated
 * application queue EXACTLY ONCE per event. The old code dispatched twice:
 * once inline in handleStreamingEvent and once via the registered
 * onUiActionEvent handler. Only the registered handler path remains.
 *
 * Also verifies terminal events (response_end / error) drop the execution's
 * UI-action promise queue.
 */

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/ui-action-apply', () => ({
  enqueueUIAction: jest.fn(() => Promise.resolve()),
  clearUIActionQueue: jest.fn(),
}));

import { MessageState } from '@/lib/store/message/message-types';
import {
  enqueueUIAction,
  clearUIActionQueue,
} from '@/lib/store/ui-action-apply';
import {
  handleStreamingEvent,
  onResponseEndEvent,
  onErrorEvent,
  withReplay,
} from '@/lib/store/message/message-handlers';

const mockEnqueue = enqueueUIAction as jest.Mock;
const mockClear = clearUIActionQueue as jest.Mock;

let uniq = 0;
const uid = (prefix: string) => `${prefix}-${Date.now()}-${uniq++}`;

function makeStore(initial: Partial<MessageState> = {}) {
  const state: any = {
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    messageStatus: {},
    messageMetadata: {},
    usageStats: {},
    contentEventBuffer: {},
    documentEventBuffer: {},
    bufferTimeouts: {},
    bufferStats: { totalEvents: 0, bufferedEvents: 0, immediateEvents: 0 },
    researchProgress: {},
    eventTimeline: {},
    lastEventSequence: {},
    activeGenerations: new Set<string>(),
    activeGenerationChats: {},
    chatDocuments: {},
    chatCitations: {},
    chatMetadata: {},
    notifications: [],
    animatingTitles: {},
    chats: [],
    error: null,
    isStreaming: false,
    currentStreamingId: null,
    pendingChatId: null,
    pendingContent: null,
    pendingParentId: null,
    pendingOptimisticId: null,
    handlersInitialized: false,
    ...initial,
  };
  state.updateMessageStatus = jest.fn();
  const get = () => state as MessageState;
  const set = (
    updater:
      | Partial<MessageState>
      | ((s: MessageState) => Partial<MessageState>),
  ) => {
    const partial =
      typeof updater === 'function' ? updater(state as MessageState) : updater;
    Object.assign(state, partial);
  };
  return { get, set, state };
}

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
});

describe('ui_action dispatch through handleStreamingEvent', () => {
  it('enqueues one ui_action event exactly once and keeps it off the timeline', () => {
    const { get, set, state } = makeStore();
    const respId = uid('resp');

    handleStreamingEvent(get, set, {
      type: 'ui_action',
      response_id: respId,
      timestamp: `ts-${uid('t')}`,
      action: 'set_active_dataset',
      params: { dataset_id: 'ds-1' },
    } as any);

    expect(mockEnqueue).toHaveBeenCalledTimes(1);
    expect(mockEnqueue).toHaveBeenCalledWith(
      respId,
      'set_active_dataset',
      { dataset_id: 'ds-1' },
      expect.objectContaining({ client: null, assumeValidated: true }),
    );
    expect(state.eventTimeline[respId]).toBeUndefined();
  });

  // The `validated` wire field is the single hinge carrying #529's
  // server→browser validation contract: Xylem/the SDK decide, and this
  // translation tells the applicator whether it may skip its own re-check.
  // Inverting or defaulting it wrong silently reintroduces the veto-on-a-
  // just-created-dataset bug while every other test stays green, so pin all
  // three input shapes here rather than only in the applicator.
  describe('validated → assumeValidated translation', () => {
    const dispatch = (validated?: boolean) => {
      const { get, set } = makeStore();
      const respId = uid('resp');
      handleStreamingEvent(get, set, {
        type: 'ui_action',
        response_id: respId,
        timestamp: `ts-${uid('t')}`,
        action: 'set_active_dataset',
        params: { dataset_id: 'ds-1' },
        ...(validated === undefined ? {} : { validated }),
      } as any);
      return mockEnqueue.mock.calls[0][3];
    };

    it('treats an event with no validated field as validated', () => {
      // Forward/backward compatibility: a server that predates the field must
      // not push every action down the permissive re-check branch.
      expect(dispatch(undefined)).toEqual(
        expect.objectContaining({ assumeValidated: true }),
      );
    });

    it('forwards validated: true as assumeValidated: true', () => {
      expect(dispatch(true)).toEqual(
        expect.objectContaining({ assumeValidated: true }),
      );
    });

    it('forwards validated: false as assumeValidated: false', () => {
      // Only the auto-surface net (and the legacy native path) sets this, and
      // it is the sole trigger for the browser's permissive spatial check.
      expect(dispatch(false)).toEqual(
        expect.objectContaining({ assumeValidated: false }),
      );
    });
  });

  it('drops an exact duplicate ui_action event (no second enqueue)', () => {
    const { get, set } = makeStore();
    const event = {
      type: 'ui_action',
      response_id: uid('resp'),
      timestamp: `ts-${uid('t')}`,
      action: 'clear_selection',
      params: {},
    } as any;

    handleStreamingEvent(get, set, event);
    handleStreamingEvent(get, set, { ...event });

    expect(mockEnqueue).toHaveBeenCalledTimes(1);
  });
});

describe('UI-action queue lifecycle on execution termination', () => {
  it('response_end clears the execution queue', () => {
    const { get, set } = makeStore();
    const respId = uid('resp');

    onResponseEndEvent(get, set, {
      type: 'response_end',
      response_id: respId,
      status: 'completed',
      timestamp: `ts-${uid('t')}`,
      sequence: 1,
    } as any);

    expect(mockClear).toHaveBeenCalledWith(respId);
  });

  it('error event clears the execution queue', () => {
    const { get, set } = makeStore();
    const respId = uid('resp');

    onErrorEvent(get, set, {
      type: 'error',
      response_id: respId,
      error_type: 'runtime',
      message: 'boom',
      timestamp: `ts-${uid('t')}`,
      sequence: 1,
    } as any);

    expect(mockClear).toHaveBeenCalledWith(respId);
  });
});

describe('workspace object refresh on turn end', () => {
  function endEvent(respId: string) {
    return {
      type: 'response_end',
      response_id: respId,
      status: 'completed',
      timestamp: `ts-${uid('t')}`,
      sequence: 1,
    } as any;
  }

  function countRefreshes(run: () => void): number {
    let count = 0;
    const listener = () => {
      count++;
    };
    window.addEventListener('fangorn:refresh-datasets', listener);
    try {
      run();
    } finally {
      window.removeEventListener('fangorn:refresh-datasets', listener);
    }
    return count;
  }

  it('response_end refreshes the object lists', () => {
    const { get, set } = makeStore();

    expect(
      countRefreshes(() => onResponseEndEvent(get, set, endEvent(uid('resp')))),
    ).toBe(1);
  });

  it('a replayed response_end does not refresh', () => {
    const { get, set } = makeStore();

    expect(
      countRefreshes(() =>
        withReplay(() => onResponseEndEvent(get, set, endEvent(uid('resp')))),
      ),
    ).toBe(0);
  });
});
