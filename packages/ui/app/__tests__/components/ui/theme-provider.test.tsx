/**
 * Contract (from exports/types/call sites):
 * - `ThemeProvider` wraps next-themes' provider: it renders its children and
 *   forwards all next-themes props (attribute, defaultTheme, enableSystem,
 *   ...), so descendants can call `useTheme()` and the chosen theme is
 *   applied to the document element.
 * - It exists (vs. using next-themes directly) to suppress the hydration
 *   warning from the theme bootstrap script; children rendering and prop
 *   forwarding are the observable contract in jsdom.
 */

import React from 'react';
import { render, screen, act } from '@testing-library/react';
import { useTheme } from 'next-themes';
import { ThemeProvider } from '@/components/ui/theme-provider';

function ThemeProbe() {
  const { theme } = useTheme();
  return <span data-testid="theme-probe">{theme ?? 'none'}</span>;
}

// jsdom has no matchMedia; next-themes requires it to resolve the system
// theme. Stub the browser API boundary.
beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: jest.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: jest.fn(),
      removeListener: jest.fn(),
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      dispatchEvent: jest.fn(),
    })),
  });
});

describe('ThemeProvider', () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.removeAttribute('class');
    document.documentElement.removeAttribute('data-theme');
  });

  it('renders its children', async () => {
    await act(async () => {
      render(
        <ThemeProvider>
          <div data-testid="child">hello</div>
        </ThemeProvider>,
      );
    });

    expect(screen.getByTestId('child')).toHaveTextContent('hello');
  });

  it('forwards props so descendants see the configured default theme', async () => {
    await act(async () => {
      render(
        <ThemeProvider defaultTheme="dark" enableSystem={false}>
          <ThemeProbe />
        </ThemeProvider>,
      );
    });

    expect(screen.getByTestId('theme-probe')).toHaveTextContent('dark');
  });

  it('applies the theme to the document element via the attribute prop', async () => {
    await act(async () => {
      render(
        <ThemeProvider
          attribute="class"
          defaultTheme="dark"
          enableSystem={false}
        >
          <div>content</div>
        </ThemeProvider>,
      );
    });

    expect(document.documentElement.classList.contains('dark')).toBe(true);
  });
});
