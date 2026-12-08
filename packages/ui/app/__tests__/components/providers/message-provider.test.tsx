/**
 * Contract for components/providers/message-provider.tsx
 *
 * Exports <MessageProvider> which:
 *  1. Renders its children unchanged (no extra wrapper element).
 *  2. Synchronously (during first render, not in an effect) calls the message
 *     store's initializeHandlers() so SSE streaming handlers are ready before
 *     any child can start a generation. Observable effects of initialization:
 *     handlerRegistry.isInitialized() becomes true and the store's
 *     handlersInitialized flag becomes true.
 *  3. Initializes exactly ONCE per component instance — re-renders must not
 *     call initializeHandlers again (ref guard).
 *
 * Boundaries mocked: jose (ESM crypto pulled in transitively by the API
 * client) and toast side effects. The zustand message store is real; its
 * initializeHandlers action is wrapped (allowed store boundary for component
 * tests) only where call-count semantics are asserted.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

import { MessageProvider } from '@/components/providers/message-provider';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { handlerRegistry } from '@/lib/store/core-registry';

describe('MessageProvider', () => {
  it('renders children and initializes SSE handlers during first render', () => {
    // Precondition: nothing has initialized handlers yet in this module registry
    expect(handlerRegistry.isInitialized()).toBe(false);
    expect(useMessageStore.getState().handlersInitialized).toBe(false);

    render(
      <MessageProvider>
        <div data-testid="child">chat ui</div>
      </MessageProvider>,
    );

    expect(screen.getByTestId('child')).toHaveTextContent('chat ui');
    expect(handlerRegistry.isInitialized()).toBe(true);
    expect(useMessageStore.getState().handlersInitialized).toBe(true);
    expect(handlerRegistry.getInitCount()).toBe(1);
  });

  it('initializes exactly once across re-renders (ref guard)', () => {
    const original = useMessageStore.getState().initializeHandlers;
    let calls = 0;
    useMessageStore.setState({
      initializeHandlers: () => {
        calls += 1;
        original();
      },
    });

    try {
      const { rerender } = render(
        <MessageProvider>
          <div data-testid="child">v1</div>
        </MessageProvider>,
      );
      expect(calls).toBe(1);

      rerender(
        <MessageProvider>
          <div data-testid="child">v2</div>
        </MessageProvider>,
      );
      rerender(
        <MessageProvider>
          <div data-testid="child">v3</div>
        </MessageProvider>,
      );

      // Children update, but initialization ran exactly once
      expect(screen.getByTestId('child')).toHaveTextContent('v3');
      expect(calls).toBe(1);
    } finally {
      useMessageStore.setState({ initializeHandlers: original });
    }
  });

  it('renders multiple children without adding wrapper semantics', () => {
    render(
      <MessageProvider>
        <span data-testid="a">a</span>
        <span data-testid="b">b</span>
      </MessageProvider>,
    );
    expect(screen.getByTestId('a')).toBeInTheDocument();
    expect(screen.getByTestId('b')).toBeInTheDocument();
  });
});
