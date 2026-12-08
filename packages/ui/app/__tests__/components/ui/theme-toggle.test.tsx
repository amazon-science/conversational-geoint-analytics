/**
 * ThemeToggle must key off resolvedTheme, not the raw theme: with
 * defaultTheme="system" the raw theme is "system", which mislabeled the
 * button and made the first click a no-op when the OS preference was dark.
 */

import { render, screen, fireEvent, act } from '@testing-library/react';
import { ThemeToggle } from '@/components/ui/theme-toggle';

const setTheme = jest.fn();
let mockResolvedTheme: string | undefined = 'light';

jest.mock('next-themes', () => ({
  useTheme: () => ({
    setTheme,
    theme: 'system',
    resolvedTheme: mockResolvedTheme,
  }),
}));

describe('ThemeToggle', () => {
  beforeEach(() => {
    setTheme.mockClear();
  });

  it('labels from the resolved theme, not the raw "system" value', async () => {
    mockResolvedTheme = 'dark';
    await act(async () => {
      render(<ThemeToggle />);
    });

    expect(screen.getByText('Dark')).toBeInTheDocument();
  });

  it('first click switches away from the resolved system theme', async () => {
    mockResolvedTheme = 'dark';
    await act(async () => {
      render(<ThemeToggle />);
    });

    fireEvent.click(screen.getByTitle('Toggle theme'));
    expect(setTheme).toHaveBeenCalledWith('light');
  });

  it('toggles light to dark', async () => {
    mockResolvedTheme = 'light';
    await act(async () => {
      render(<ThemeToggle />);
    });

    expect(screen.getByText('Light')).toBeInTheDocument();
    fireEvent.click(screen.getByTitle('Toggle theme'));
    expect(setTheme).toHaveBeenCalledWith('dark');
  });
});
