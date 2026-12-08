/**
 * Contract under test (hooks/use-auto-scroll.ts):
 *
 * useAutoScroll({ scrollContainerRef, messagesEndRef, isStreaming,
 *   currentStreamingId, messages, activeMessagePath, chatId })
 * returns { isLockedToBottom, scrollToBottomSmart }.
 *
 * - scrollToBottomSmart(behavior): scrolls messagesEndRef into view;
 *   'instant' maps to scrollIntoView({ behavior: 'auto' }), 'smooth'
 *   (the default) maps to { behavior: 'smooth' }.
 * - Starts locked to bottom (isLockedToBottom === true).
 * - When a NEW streaming message id appears (and exists in `messages`),
 *   it re-locks to bottom and performs an instant scroll immediately.
 * - While streaming the SAME message and locked to bottom, message updates
 *   trigger a debounced (50ms) smooth scroll via requestAnimationFrame;
 *   rapid updates coalesce into one scroll.
 * - If the user is NOT locked to bottom, streaming updates do not scroll.
 * - Scroll listener on the container: scrolling more than 150px from the
 *   bottom unlocks (isLockedToBottom -> false); returning within 100px of
 *   the bottom re-locks and smooth-scrolls. Scroll events fired within
 *   100ms of a wheel/touchmove user-scroll signal are ignored.
 * - On mount with a chatId whose activeMessagePath is non-empty, it
 *   performs an initial smooth scroll.
 * - Pending debounced scrolls are cancelled on unmount (no scroll fires
 *   after unmount).
 */

import { renderHook, act } from '@testing-library/react';
import { useAutoScroll } from '@/hooks/use-auto-scroll';

type HookProps = Parameters<typeof useAutoScroll>[0];

function makeContainer({
  scrollTop = 0,
  scrollHeight = 1000,
  clientHeight = 500,
} = {}): HTMLDivElement {
  const container = document.createElement('div');
  Object.defineProperty(container, 'scrollHeight', {
    value: scrollHeight,
    configurable: true,
    writable: true,
  });
  Object.defineProperty(container, 'clientHeight', {
    value: clientHeight,
    configurable: true,
    writable: true,
  });
  container.scrollTop = scrollTop;
  return container;
}

function makeEnd(): { el: HTMLDivElement; scrollIntoView: jest.Mock } {
  const el = document.createElement('div');
  const scrollIntoView = jest.fn();
  el.scrollIntoView = scrollIntoView;
  return { el, scrollIntoView };
}

function baseProps(overrides: Partial<HookProps> = {}): HookProps {
  return {
    scrollContainerRef: { current: makeContainer() },
    messagesEndRef: { current: makeEnd().el },
    isStreaming: false,
    currentStreamingId: null,
    messages: {},
    activeMessagePath: {},
    chatId: undefined,
    ...overrides,
  };
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('scrollToBottomSmart', () => {
  it('maps instant to behavior "auto" and default/smooth to "smooth"', () => {
    const end = makeEnd();
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ messagesEndRef: { current: end.el } })),
    );

    act(() => result.current.scrollToBottomSmart('instant'));
    expect(end.scrollIntoView).toHaveBeenLastCalledWith({ behavior: 'auto' });

    act(() => result.current.scrollToBottomSmart());
    expect(end.scrollIntoView).toHaveBeenLastCalledWith({
      behavior: 'smooth',
    });

    act(() => result.current.scrollToBottomSmart('smooth'));
    expect(end.scrollIntoView).toHaveBeenLastCalledWith({
      behavior: 'smooth',
    });
  });

  it('is a no-op when messagesEndRef is empty', () => {
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ messagesEndRef: { current: null } })),
    );
    expect(() =>
      act(() => result.current.scrollToBottomSmart('instant')),
    ).not.toThrow();
  });
});

describe('streaming auto-scroll', () => {
  it('starts locked to bottom', () => {
    const { result } = renderHook(() => useAutoScroll(baseProps()));
    expect(result.current.isLockedToBottom).toBe(true);
  });

  it('instantly scrolls and locks when a new streaming message appears', () => {
    const end = makeEnd();
    const { result, rerender } = renderHook(
      (props: HookProps) => useAutoScroll(props),
      { initialProps: baseProps({ messagesEndRef: { current: end.el } }) },
    );
    end.scrollIntoView.mockClear();

    rerender(
      baseProps({
        messagesEndRef: { current: end.el },
        isStreaming: true,
        currentStreamingId: 'msg-1',
        messages: { 'msg-1': { content: 'hi' } },
      }),
    );

    expect(end.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(end.scrollIntoView).toHaveBeenCalledWith({ behavior: 'auto' });
    expect(result.current.isLockedToBottom).toBe(true);
  });

  it('does not scroll if the streaming message is not yet in messages', () => {
    const end = makeEnd();
    renderHook((props: HookProps) => useAutoScroll(props), {
      initialProps: baseProps({
        messagesEndRef: { current: end.el },
        isStreaming: true,
        currentStreamingId: 'msg-missing',
        messages: {},
      }),
    });
    expect(end.scrollIntoView).not.toHaveBeenCalled();
  });

  it('debounces smooth scrolls for updates to the same streaming message', () => {
    const end = makeEnd();
    const streaming = (content: string) =>
      baseProps({
        messagesEndRef: { current: end.el },
        isStreaming: true,
        currentStreamingId: 'msg-1',
        messages: { 'msg-1': { content } },
      });

    const { rerender } = renderHook(
      (props: HookProps) => useAutoScroll(props),
      { initialProps: streaming('a') },
    );
    // First render took the "new message" branch (instant scroll)
    end.scrollIntoView.mockClear();

    // Three rapid content updates should coalesce into one smooth scroll
    rerender(streaming('ab'));
    rerender(streaming('abc'));
    rerender(streaming('abcd'));

    expect(end.scrollIntoView).not.toHaveBeenCalled();

    act(() => {
      jest.advanceTimersByTime(50); // debounce window
      jest.advanceTimersByTime(20); // requestAnimationFrame tick
    });

    expect(end.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(end.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
  });

  it('does not auto-scroll streaming updates when unlocked from bottom', () => {
    const container = makeContainer();
    const end = makeEnd();
    const streaming = (content: string) =>
      baseProps({
        scrollContainerRef: { current: container },
        messagesEndRef: { current: end.el },
        isStreaming: true,
        currentStreamingId: 'msg-1',
        messages: { 'msg-1': { content } },
      });

    const { result, rerender } = renderHook(
      (props: HookProps) => useAutoScroll(props),
      { initialProps: streaming('a') },
    );

    // User scrolls far from the bottom -> unlock
    act(() => {
      container.scrollTop = 100; // distanceFromBottom = 1000 - 100 - 500 = 400
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(false);
    end.scrollIntoView.mockClear();

    rerender(streaming('ab'));
    act(() => {
      jest.advanceTimersByTime(200);
    });

    expect(end.scrollIntoView).not.toHaveBeenCalled();
  });

  it('cancels a pending debounced scroll on unmount', () => {
    const end = makeEnd();
    const streaming = (content: string) =>
      baseProps({
        messagesEndRef: { current: end.el },
        isStreaming: true,
        currentStreamingId: 'msg-1',
        messages: { 'msg-1': { content } },
      });

    const { rerender, unmount } = renderHook(
      (props: HookProps) => useAutoScroll(props),
      { initialProps: streaming('a') },
    );
    end.scrollIntoView.mockClear();

    rerender(streaming('ab')); // schedules debounced scroll
    unmount();

    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(end.scrollIntoView).not.toHaveBeenCalled();
  });
});

describe('scroll lock/unlock detection', () => {
  it('unlocks when scrolled more than 150px from the bottom', () => {
    const container = makeContainer();
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ scrollContainerRef: { current: container } })),
    );

    act(() => {
      container.scrollTop = 300; // distanceFromBottom = 200 > 150
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(false);
  });

  it('stays locked when scrolled less than the unlock buffer', () => {
    const container = makeContainer();
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ scrollContainerRef: { current: container } })),
    );

    act(() => {
      container.scrollTop = 380; // distanceFromBottom = 120 <= 150
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(true);
  });

  it('re-locks and smooth-scrolls when the user returns near the bottom', () => {
    const container = makeContainer();
    const end = makeEnd();
    const { result } = renderHook(() =>
      useAutoScroll(
        baseProps({
          scrollContainerRef: { current: container },
          messagesEndRef: { current: end.el },
        }),
      ),
    );

    act(() => {
      container.scrollTop = 100; // far from bottom -> unlock
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(false);
    end.scrollIntoView.mockClear();

    act(() => {
      container.scrollTop = 450; // distanceFromBottom = 50 <= 100
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(true);
    expect(end.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
  });

  it('does not stay unlocked in the dead zone between buffers', () => {
    const container = makeContainer();
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ scrollContainerRef: { current: container } })),
    );

    act(() => {
      container.scrollTop = 100; // unlock
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(false);

    act(() => {
      container.scrollTop = 380; // distanceFromBottom = 120 (between 100 and 150)
      container.dispatchEvent(new Event('scroll'));
    });
    // In the dead zone: neither unlock nor re-lock fires
    expect(result.current.isLockedToBottom).toBe(false);
  });

  it('ignores scroll events within 100ms of a wheel user-scroll signal', () => {
    const container = makeContainer();
    const { result } = renderHook(() =>
      useAutoScroll(baseProps({ scrollContainerRef: { current: container } })),
    );

    act(() => {
      container.dispatchEvent(new Event('wheel'));
      container.scrollTop = 100; // would normally unlock
      container.dispatchEvent(new Event('scroll'));
    });
    // Scroll arrived <100ms after the wheel signal -> ignored
    expect(result.current.isLockedToBottom).toBe(true);

    act(() => {
      jest.advanceTimersByTime(150);
      container.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.isLockedToBottom).toBe(false);
  });
});

describe('initial scroll on message load', () => {
  it('smooth-scrolls when the chat has an active message path', () => {
    const end = makeEnd();
    renderHook(() =>
      useAutoScroll(
        baseProps({
          messagesEndRef: { current: end.el },
          chatId: 'chat-1',
          activeMessagePath: { 'chat-1': ['m1', 'm2'] },
        }),
      ),
    );
    expect(end.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
  });

  it('does not scroll when the chat path is empty or chatId is missing', () => {
    const end = makeEnd();
    renderHook(() =>
      useAutoScroll(
        baseProps({
          messagesEndRef: { current: end.el },
          chatId: 'chat-1',
          activeMessagePath: { 'chat-1': [] },
        }),
      ),
    );
    expect(end.scrollIntoView).not.toHaveBeenCalled();

    const end2 = makeEnd();
    renderHook(() =>
      useAutoScroll(
        baseProps({
          messagesEndRef: { current: end2.el },
          chatId: undefined,
          activeMessagePath: { 'chat-1': ['m1'] },
        }),
      ),
    );
    expect(end2.scrollIntoView).not.toHaveBeenCalled();
  });
});
