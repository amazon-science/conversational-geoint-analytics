/**
 * Contract of useQueuedSubmission(chatId) — the thin selector/dispatch layer
 * over the message store's per-chat queued submission (#491).
 *
 * Deviation from the pre-#491 tests: the old useQueuedMessage hook owned a
 * component-local string queue released from an isStreaming transition. The
 * queue now lives in the message store keyed by chat ID (it survives
 * unmount/remount) and is released by the followed execution's terminal
 * response_end (covered by __tests__/store/message/queued-submission.test.ts).
 *
 * - queued selects the store's item for the chat (undefined for none/new).
 * - enqueue(parts, parentId) stores one full submission with status 'queued'
 *   and followsExecutionId bound from the chat's live stream control (null
 *   when queued during the submit race).
 * - A second enqueue over a queued item returns false, fires a destructive
 *   toast, and leaves the first item untouched.
 * - beginEdit() flips queued/failed → editing and returns the item; it
 *   returns null for sending/absent items.
 * - dequeue() removes the item.
 * - The queue survives hook unmount/remount (store-owned state).
 */

import { renderHook, act } from '@testing-library/react';

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
const mockToast = jest.fn();
jest.mock('@/components/ui/use-toast', () => ({
  toast: (...args: unknown[]) => mockToast(...args),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));

import { useQueuedSubmission } from '@/hooks/use-queued-message';
import { useMessageStore } from '@/lib/store/message/message-slice';
import {
  setStreamControl,
  clearStreamState,
} from '@/lib/store/message/sse-abort';
import type { MessagePart } from '@/lib/types';

const textParts = (content: string): MessagePart[] =>
  [{ part_kind: 'text', content } as unknown as MessagePart];

beforeEach(() => {
  clearStreamState();
  mockToast.mockClear();
  useMessageStore.setState({
    queuedSubmissions: {},
    activeGenerationChats: {},
    messages: {},
    activeMessagePath: {},
  });
});

describe('useQueuedSubmission', () => {
  it('starts with no queued submission', () => {
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));
    expect(result.current.queued).toBeUndefined();
  });

  it('returns undefined queued state for undefined and "new" chat ids', () => {
    const { result: r1 } = renderHook(() => useQueuedSubmission(undefined));
    const { result: r2 } = renderHook(() => useQueuedSubmission('new'));
    expect(r1.current.queued).toBeUndefined();
    expect(r2.current.queued).toBeUndefined();

    let ok = true;
    act(() => {
      ok = r2.current.enqueue(textParts('nope'), null);
    });
    expect(ok).toBe(false);
    expect(useMessageStore.getState().queuedSubmissions).toEqual({});
  });

  it('enqueue stores one full submission with status queued', () => {
    // Submit race: a control exists but the execution id is not yet known —
    // followsExecutionId stays null (message-core binds it on acceptance).
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: null,
      phase: 'submitting',
    });
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));

    let ok = false;
    act(() => {
      ok = result.current.enqueue(textParts('hello'), 'parent-1');
    });

    expect(ok).toBe(true);
    expect(result.current.queued).toMatchObject({
      parts: [{ part_kind: 'text', content: 'hello' }],
      parentId: 'parent-1',
      status: 'queued',
      followsExecutionId: null,
    });
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('binds followsExecutionId from the live stream control when known', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-42',
      phase: 'streaming',
    });
    // Mark the chat as actively generating so reconcile does not release.
    useMessageStore.setState({
      activeGenerationChats: { 'resp-1': 'chat-1' },
    });

    const { result } = renderHook(() => useQueuedSubmission('chat-1'));
    act(() => {
      result.current.enqueue(textParts('follow-up'), null);
    });

    expect(result.current.queued?.followsExecutionId).toBe('exec-42');
    expect(result.current.queued?.status).toBe('queued');
  });

  it('rejects a second enqueue with a toast and never replaces the first', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-1',
      phase: 'streaming',
    });
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));

    act(() => {
      result.current.enqueue(textParts('first'), null);
    });
    let second = true;
    act(() => {
      second = result.current.enqueue(textParts('second'), null);
    });

    expect(second).toBe(false);
    expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'A message is already queued',
        variant: 'destructive',
      }),
    );
    expect(result.current.queued?.parts[0].content).toBe('first');
  });

  it('beginEdit flips queued → editing and returns the item', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-1',
      phase: 'streaming',
    });
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));
    act(() => {
      result.current.enqueue(textParts('edit me'), 'p-1');
    });

    let item: any = null;
    act(() => {
      item = result.current.beginEdit();
    });

    expect(item).toMatchObject({
      parts: [{ part_kind: 'text', content: 'edit me' }],
      parentId: 'p-1',
    });
    expect(result.current.queued?.status).toBe('editing');
  });

  it('beginEdit works on failed items (retry path) but not sending ones', () => {
    useMessageStore.setState({
      queuedSubmissions: {
        'chat-1': {
          parts: textParts('failed one'),
          parentId: null,
          followsExecutionId: 'x',
          status: 'failed',
          error: 'boom',
        },
      },
    });
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));
    let item: any = null;
    act(() => {
      item = result.current.beginEdit();
    });
    expect(item?.parts[0].content).toBe('failed one');
    expect(result.current.queued?.status).toBe('editing');

    act(() => {
      useMessageStore.setState({
        queuedSubmissions: {
          'chat-1': {
            parts: textParts('in flight'),
            parentId: null,
            followsExecutionId: 'x',
            status: 'sending',
          },
        },
      });
    });
    act(() => {
      item = result.current.beginEdit();
    });
    expect(item).toBeNull();
    expect(result.current.queued?.status).toBe('sending');
  });

  it('dequeue removes the item', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-1',
      phase: 'streaming',
    });
    const { result } = renderHook(() => useQueuedSubmission('chat-1'));
    act(() => {
      result.current.enqueue(textParts('drop me'), null);
    });
    expect(result.current.queued).toBeDefined();

    act(() => {
      result.current.dequeue();
    });
    expect(result.current.queued).toBeUndefined();
    expect(useMessageStore.getState().queuedSubmissions['chat-1']).toBeUndefined();
  });

  it('the queue survives hook unmount and remount (store-owned)', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-1',
      phase: 'streaming',
    });
    const first = renderHook(() => useQueuedSubmission('chat-1'));
    act(() => {
      first.result.current.enqueue(textParts('survivor'), null);
    });
    first.unmount();

    const second = renderHook(() => useQueuedSubmission('chat-1'));
    expect(second.result.current.queued).toMatchObject({
      parts: [{ part_kind: 'text', content: 'survivor' }],
      status: 'queued',
    });
  });

  it('queues are independent per chat', () => {
    setStreamControl('chat-1', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-1',
      phase: 'streaming',
    });
    setStreamControl('chat-2', {
      client: {} as any,
      abortController: new AbortController(),
      executionId: 'exec-2',
      phase: 'streaming',
    });
    const h1 = renderHook(() => useQueuedSubmission('chat-1'));
    const h2 = renderHook(() => useQueuedSubmission('chat-2'));

    act(() => {
      h1.result.current.enqueue(textParts('for one'), null);
    });
    expect(h1.result.current.queued?.parts[0].content).toBe('for one');
    expect(h2.result.current.queued).toBeUndefined();

    let ok = false;
    act(() => {
      ok = h2.result.current.enqueue(textParts('for two'), null);
    });
    expect(ok).toBe(true);
    expect(h2.result.current.queued?.parts[0].content).toBe('for two');
  });
});
