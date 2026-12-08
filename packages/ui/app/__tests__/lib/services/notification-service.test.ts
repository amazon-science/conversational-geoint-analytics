/**
 * Contract under test: lib/services/notification-service.ts
 *
 * Exposes two fire-and-forget helpers usable outside React components:
 *
 * - showResponseCompletedToast(chatId, chatTitle):
 *     Enqueues a default-variant toast titled "Response completed" whose
 *     description embeds the chat title and whose duration is 5000ms. The
 *     toast itself is clickable: activating its onClick navigates (via the
 *     shared routerService) to `/chat/<chatId>`.
 *     Never throws — failures are logged to console.error.
 *
 * - showErrorToast(message):
 *     Enqueues a destructive-variant toast titled "Error" whose description
 *     is the given message, duration 5000ms. Never throws.
 *
 * Verification strategy (no mocking of sibling lib modules):
 * - Toast state is observed through the real components/ui/use-toast store
 *   via renderHook(useToast) — the same store the <Toaster/> renders from.
 * - Navigation is observed by initializing the real routerService singleton
 *   with a fake Next.js AppRouterInstance (the framework boundary) and
 *   asserting router.push receives the expected URL when the toast's
 *   onClick fires.
 */

import { act, renderHook } from '@testing-library/react';
import type { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime';

import { useToast } from '@/components/ui/use-toast';
import {
  showResponseCompletedToast,
  showErrorToast,
} from '@/lib/services/notification-service';
import { routerService } from '@/lib/services/router-service';

// The routerService is a process-wide singleton whose first initialize()
// wins, so bind it once for the whole file to this fake router.
const push = jest.fn();
const fakeRouter = {
  push,
  replace: jest.fn(),
  refresh: jest.fn(),
  back: jest.fn(),
  forward: jest.fn(),
  prefetch: jest.fn(),
} as unknown as AppRouterInstance;

beforeAll(() => {
  routerService.initialize(fakeRouter);
});

let errorSpy: jest.SpyInstance;
let logSpy: jest.SpyInstance;

beforeEach(() => {
  push.mockClear();
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
});

afterEach(() => {
  errorSpy.mockRestore();
  logSpy.mockRestore();
});

// The toast store is module-level state shared across tests; toasts prepend,
// so index 0 is always the toast the current test just created.
function newestToast() {
  const { result, unmount } = renderHook(() => useToast());
  const toastState = result.current.toasts[0];
  unmount();
  return toastState;
}

describe('showResponseCompletedToast', () => {
  it('enqueues an open, default-variant completion toast describing the chat', () => {
    act(() => {
      showResponseCompletedToast('chat-123', 'Vessel loitering analysis');
    });

    const t = newestToast() as ReturnType<typeof newestToast> & {
      onClick?: () => void;
    };

    expect(t).toBeDefined();
    expect(t.open).toBe(true);
    expect(t.title).toBe('Response completed');
    expect(String(t.description)).toContain('Vessel loitering analysis');
    expect(String(t.description)).toContain('finished generating a response');
    expect(t.variant).toBe('default');
    expect(t.duration).toBe(5000);
    // Nothing navigated yet — navigation only happens on click.
    expect(push).not.toHaveBeenCalled();
  });

  it('clicking the toast navigates to the chat page for that chat id', () => {
    act(() => {
      showResponseCompletedToast('chat-777', 'Some chat');
    });

    const t = newestToast() as { onClick?: () => void };
    expect(typeof t.onClick).toBe('function');

    act(() => {
      t.onClick!();
    });

    expect(push).toHaveBeenCalledTimes(1);
    expect(push).toHaveBeenCalledWith('/chat/chat-777');
  });

  it('each toast navigates to its own chat, not a shared/stale one', () => {
    act(() => {
      showResponseCompletedToast('chat-a', 'Chat A');
    });
    const toastA = newestToast() as { onClick?: () => void };

    act(() => {
      showResponseCompletedToast('chat-b', 'Chat B');
    });
    const toastB = newestToast() as { onClick?: () => void };

    act(() => {
      toastA.onClick!();
      toastB.onClick!();
    });

    expect(push.mock.calls).toEqual([['/chat/chat-a'], ['/chat/chat-b']]);
  });

  it('swallows internal failures instead of throwing (logs to console.error)', () => {
    // A "title" whose stringification explodes makes building the toast
    // description throw inside the try block.
    const bomb = {
      toString() {
        throw new Error('boom');
      },
    } as unknown as string;

    expect(() => {
      act(() => {
        showResponseCompletedToast('chat-err', bomb);
      });
    }).not.toThrow();

    expect(
      errorSpy.mock.calls.some((call) =>
        call.map(String).join(' ').includes('Failed to show completion toast'),
      ),
    ).toBe(true);
  });
});

describe('showErrorToast', () => {
  it('enqueues an open, destructive toast with the given message', () => {
    act(() => {
      showErrorToast('Workspace quota exceeded');
    });

    const t = newestToast();

    expect(t).toBeDefined();
    expect(t.open).toBe(true);
    expect(t.title).toBe('Error');
    expect(t.description).toBe('Workspace quota exceeded');
    expect(t.variant).toBe('destructive');
    expect(t.duration).toBe(5000);
  });

  it('does not navigate anywhere', () => {
    act(() => {
      showErrorToast('nope');
    });

    expect(push).not.toHaveBeenCalled();
  });
});
