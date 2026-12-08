/**
 * Contract for useAutoScroll({ scrollContainerRef, messagesEndRef, isStreaming,
 * currentStreamingId, messages, activeMessagePath, chatId })
 *   -> { isLockedToBottom, scrollToBottomSmart }:
 *
 * - isLockedToBottom starts true.
 * - scrollToBottomSmart(behavior?) scrolls messagesEndRef into view:
 *   'instant' maps to scrollIntoView({ behavior: 'auto' }), 'smooth' (and the
 *   default, no arg) maps to { behavior: 'smooth' }. It is a safe no-op when
 *   messagesEndRef.current is null.
 * - Streaming:
 *   - When currentStreamingId is null, or the id has no entry in `messages`,
 *     no auto-scroll happens.
 *   - When a NEW streaming id appears (different from the last seen one), the
 *     hook re-locks to bottom (isLockedToBottom -> true) and scrolls
 *     immediately with instant behavior — even if the user had unlocked.
 *   - While the SAME id keeps streaming (messages updates) and the user is
 *     locked to bottom, scrolls are debounced: nothing happens immediately;
 *     after ~50ms + an animation frame a single smooth scroll fires. Rapid
 *     successive updates collapse into one scroll.
 *   - While streaming with the same id but UNLOCKED, no auto-scroll happens.
 * - Lock/unlock via scroll events on the container:
 *   - distanceFromBottom = scrollHeight - scrollTop - clientHeight.
 *   - Scrolling so distanceFromBottom > 150 while locked unlocks
 *     (isLockedToBottom -> false). Exactly 150 does NOT unlock.
 *   - Scrolling back so distanceFromBottom <= 100 while unlocked re-locks and
 *     triggers a smooth scroll to bottom. A distance in (100, 150] while
 *     unlocked stays unlocked.
 *   - Scroll events arriving within 100ms of a user wheel/touchmove event are
 *     ignored (no lock state change); after 100ms they are processed.
 * - Initial load: when chatId is set and activeMessagePath[chatId] is
 *   non-empty, a smooth scroll fires. No chatId or an empty path -> no scroll.
 * - Unmount cancels any pending debounced streaming scroll.
 */

import { renderHook, act } from '@testing-library/react';
import { useAutoScroll } from '@/hooks/use-auto-scroll';

type HookProps = Parameters<typeof useAutoScroll>[0];

function makeContainer({
  scrollHeight = 1000,
  clientHeight = 400,
  scrollTop = 600,
}: { scrollHeight?: number; clientHeight?: number; scrollTop?: number } = {}) {
  const el = document.createElement('div');
  Object.defineProperty(el, 'scrollHeight', {
    value: scrollHeight,
    writable: true,
    configurable: true,
  });
  Object.defineProperty(el, 'clientHeight', {
    value: clientHeight,
    writable: true,
    configurable: true,
  });
  el.scrollTop = scrollTop;
  return el;
}

function makeEnd() {
  const el = document.createElement('div');
  const scrollIntoView = jest.fn();
  el.scrollIntoView = scrollIntoView;
  return { el, scrollIntoView };
}

function setup(overrides: Partial<HookProps> = {}) {
  const container = makeContainer();
  const { el: endEl, scrollIntoView } = makeEnd();

  const baseProps: HookProps = {
    scrollContainerRef: { current: container },
    messagesEndRef: { current: endEl },
    isStreaming: false,
    currentStreamingId: null,
    messages: {},
    activeMessagePath: {},
    chatId: undefined,
    ...overrides,
  };

  const view = renderHook((props: HookProps) => useAutoScroll(props), {
    initialProps: baseProps,
  });

  return { ...view, container, scrollIntoView, baseProps };
}

/** Dispatch a scroll event after positioning the container's scrollTop. */
function scrollTo(container: HTMLDivElement, scrollTop: number) {
  container.scrollTop = scrollTop;
  act(() => {
    container.dispatchEvent(new Event('scroll'));
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('useAutoScroll', () => {
  describe('scrollToBottomSmart', () => {
    it('starts locked to bottom and exposes a scroll function', () => {
      const { result, scrollIntoView } = setup();

      expect(result.current.isLockedToBottom).toBe(true);
      expect(scrollIntoView).not.toHaveBeenCalled();

      act(() => result.current.scrollToBottomSmart('smooth'));
      expect(scrollIntoView).toHaveBeenLastCalledWith({ behavior: 'smooth' });

      act(() => result.current.scrollToBottomSmart('instant'));
      expect(scrollIntoView).toHaveBeenLastCalledWith({ behavior: 'auto' });

      act(() => result.current.scrollToBottomSmart());
      expect(scrollIntoView).toHaveBeenLastCalledWith({ behavior: 'smooth' });
      expect(scrollIntoView).toHaveBeenCalledTimes(3);
    });

    it('is a no-op when messagesEndRef is null', () => {
      const { result } = setup({ messagesEndRef: { current: null } });
      expect(() => {
        act(() => result.current.scrollToBottomSmart('smooth'));
      }).not.toThrow();
    });
  });

  describe('streaming auto-scroll', () => {
    it('does nothing when there is no streaming id', () => {
      const { scrollIntoView } = setup({ isStreaming: true });
      act(() => {
        jest.runOnlyPendingTimers();
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });

    it('does nothing when the streaming id has no message yet', () => {
      const { scrollIntoView } = setup({
        isStreaming: true,
        currentStreamingId: 'm1',
        messages: {},
      });
      act(() => {
        jest.runOnlyPendingTimers();
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });

    it('instantly scrolls when a new streaming message appears', () => {
      const { scrollIntoView } = setup({
        isStreaming: true,
        currentStreamingId: 'm1',
        messages: { m1: { content: 'hi' } },
      });
      // Immediate, not debounced
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'auto' });
    });

    it('re-locks to bottom when a new streaming message starts after the user unlocked', () => {
      const { result, rerender, container, baseProps } = setup();

      // Unlock: distanceFromBottom = 1000 - 200 - 400 = 400 > 150
      scrollTo(container, 200);
      expect(result.current.isLockedToBottom).toBe(false);

      rerender({
        ...baseProps,
        isStreaming: true,
        currentStreamingId: 'm2',
        messages: { m2: { content: 'new' } },
      });
      expect(result.current.isLockedToBottom).toBe(true);
    });

    it('debounces smooth scrolls while the same message keeps streaming and locked', () => {
      const streaming = {
        isStreaming: true,
        currentStreamingId: 'm1',
        messages: { m1: { content: 'a' } },
      };
      const { rerender, scrollIntoView, baseProps } = setup(streaming);
      scrollIntoView.mockClear(); // discard the initial instant scroll

      // Two rapid content updates for the same message
      rerender({ ...baseProps, ...streaming, messages: { m1: { content: 'ab' } } });
      rerender({ ...baseProps, ...streaming, messages: { m1: { content: 'abc' } } });

      // Nothing fires synchronously
      expect(scrollIntoView).not.toHaveBeenCalled();

      // Not yet at the 50ms debounce boundary
      act(() => {
        jest.advanceTimersByTime(49);
      });
      expect(scrollIntoView).not.toHaveBeenCalled();

      // 50ms debounce + animation frame -> exactly one smooth scroll
      act(() => {
        jest.advanceTimersByTime(1); // fires setTimeout, schedules rAF
        jest.advanceTimersByTime(20); // fires rAF
      });
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
    });

    it('does not auto-scroll during streaming when the user has unlocked', () => {
      const streaming = {
        isStreaming: true,
        currentStreamingId: 'm1',
        messages: { m1: { content: 'a' } },
      };
      const { result, rerender, scrollIntoView, container, baseProps } =
        setup(streaming);
      scrollIntoView.mockClear();

      // Unlock by scrolling up
      scrollTo(container, 100);
      expect(result.current.isLockedToBottom).toBe(false);

      rerender({ ...baseProps, ...streaming, messages: { m1: { content: 'ab' } } });
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });

    it('cancels a pending debounced scroll on unmount', () => {
      const streaming = {
        isStreaming: true,
        currentStreamingId: 'm1',
        messages: { m1: { content: 'a' } },
      };
      const { rerender, unmount, scrollIntoView, baseProps } = setup(streaming);
      scrollIntoView.mockClear();

      rerender({ ...baseProps, ...streaming, messages: { m1: { content: 'ab' } } });
      unmount();
      act(() => {
        jest.advanceTimersByTime(500);
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });
  });

  describe('lock/unlock via container scroll', () => {
    it('unlocks when the user scrolls more than 150px from the bottom', () => {
      const { result, container } = setup();

      // distance = 1000 - 449 - 400 = 151 > 150 -> unlock
      scrollTo(container, 449);
      expect(result.current.isLockedToBottom).toBe(false);
    });

    it('does not unlock at exactly 150px from the bottom', () => {
      const { result, container } = setup();

      // distance = 1000 - 450 - 400 = 150 -> stays locked
      scrollTo(container, 450);
      expect(result.current.isLockedToBottom).toBe(true);
    });

    it('re-locks and smooth-scrolls when the user returns within 100px of the bottom', () => {
      const { result, container, scrollIntoView } = setup();

      scrollTo(container, 200); // unlock (distance 400)
      expect(result.current.isLockedToBottom).toBe(false);
      scrollIntoView.mockClear();

      // distance = 1000 - 500 - 400 = 100 (boundary: <= 100 re-locks)
      scrollTo(container, 500);
      expect(result.current.isLockedToBottom).toBe(true);
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
    });

    it('stays unlocked in the hysteresis zone between 100 and 150px', () => {
      const { result, container, scrollIntoView } = setup();

      scrollTo(container, 200); // unlock
      expect(result.current.isLockedToBottom).toBe(false);
      scrollIntoView.mockClear();

      // distance = 1000 - 499 - 400 = 101 -> neither unlock nor re-lock
      scrollTo(container, 499);
      expect(result.current.isLockedToBottom).toBe(false);
      expect(scrollIntoView).not.toHaveBeenCalled();
    });

    it('ignores scroll events within 100ms of a wheel event, then processes later ones', () => {
      const { result, container } = setup();

      act(() => {
        container.dispatchEvent(new Event('wheel'));
      });
      // Scroll far from bottom immediately after the wheel event -> ignored
      scrollTo(container, 100);
      expect(result.current.isLockedToBottom).toBe(true);

      // Still inside the guard window at 99ms -> still ignored
      act(() => {
        jest.advanceTimersByTime(99);
      });
      scrollTo(container, 100);
      expect(result.current.isLockedToBottom).toBe(true);

      // At exactly 100ms since the wheel event the scroll is processed
      act(() => {
        jest.advanceTimersByTime(1);
      });
      scrollTo(container, 100);
      expect(result.current.isLockedToBottom).toBe(false);
    });

    it('ignores scroll events within 100ms of a touchmove event', () => {
      const { result, container } = setup();

      act(() => {
        container.dispatchEvent(new Event('touchmove'));
      });
      scrollTo(container, 100);
      expect(result.current.isLockedToBottom).toBe(true);
    });

    it('stops reacting to scroll events after unmount', () => {
      const { result, container, unmount } = setup();
      unmount();
      expect(() => scrollTo(container, 100)).not.toThrow();
      expect(result.current.isLockedToBottom).toBe(true);
    });

    it('handles a null scroll container without attaching listeners', () => {
      const { result } = setup({ scrollContainerRef: { current: null } });
      expect(result.current.isLockedToBottom).toBe(true);
    });
  });

  describe('initial scroll on load', () => {
    it('smooth-scrolls when a chat with messages loads', () => {
      const { scrollIntoView } = setup({
        chatId: 'c1',
        activeMessagePath: { c1: ['msg-1'] },
      });
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });
    });

    it('does not scroll when the active path is empty', () => {
      const { scrollIntoView } = setup({
        chatId: 'c1',
        activeMessagePath: { c1: [] },
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });

    it('does not scroll when there is no chatId', () => {
      const { scrollIntoView } = setup({
        chatId: undefined,
        activeMessagePath: { c1: ['msg-1'] },
      });
      expect(scrollIntoView).not.toHaveBeenCalled();
    });
  });
});
