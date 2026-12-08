import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { AccessibilityWidget } from '@/components/accessibility/accessibility-widget';
import {
  DEFAULT_ACCESSIBILITY_SETTINGS,
  SETTINGS_STORAGE_KEY,
} from '@/lib/accessibility/settings';
import { useUIStore } from '@/lib/store/ui-slice';

function resetRoot() {
  const root = document.documentElement;
  root.removeAttribute('style');
  for (const a of Array.from(root.attributes)) {
    if (a.name.startsWith('data-a11y')) root.removeAttribute(a.name);
  }
}

beforeEach(() => {
  window.localStorage.clear();
  resetRoot();
  useUIStore.setState({ accessibility: { ...DEFAULT_ACCESSIBILITY_SETTINGS } });
});

const ENABLE = { name: /^enable accessibility$/i };
const DISABLE = { name: /^disable accessibility$/i };

describe('AccessibilityWidget', () => {
  it('turns every option on with one click', () => {
    render(<AccessibilityWidget />);
    fireEvent.click(screen.getByRole('button', ENABLE));

    const root = document.documentElement;
    expect(root.style.fontSize).toBe('125%');
    for (const attr of [
      'data-a11y-contrast',
      'data-a11y-links',
      'data-a11y-font',
      'data-a11y-spacing',
      'data-a11y-motion',
    ]) {
      expect(root).toHaveAttribute(attr, 'on');
    }
    const saved = JSON.parse(window.localStorage.getItem(SETTINGS_STORAGE_KEY)!);
    expect(saved).toMatchObject({ textSize: 125, highContrast: true, reduceMotion: true });
  });

  it('turns every option off with the next click', () => {
    render(<AccessibilityWidget />);
    fireEvent.click(screen.getByRole('button', ENABLE));
    fireEvent.click(screen.getByRole('button', DISABLE));

    const root = document.documentElement;
    expect(root.style.fontSize).toBe('');
    expect(root.hasAttribute('data-a11y-contrast')).toBe(false);
    expect(root.hasAttribute('data-a11y-motion')).toBe(false);
    expect(screen.getByRole('button', ENABLE)).toBeInTheDocument();
  });

  it('offers to disable when any option is already on (e.g. saved earlier)', () => {
    useUIStore.setState({
      accessibility: { ...DEFAULT_ACCESSIBILITY_SETTINGS, highlightLinks: true },
    });
    render(<AccessibilityWidget />);

    fireEvent.click(screen.getByRole('button', DISABLE));

    expect(document.documentElement.hasAttribute('data-a11y-links')).toBe(false);
    expect(screen.getByRole('button', ENABLE)).toBeInTheDocument();
  });

  it('shows the next action in the tooltip', () => {
    render(<AccessibilityWidget />);
    // Accessible name is the sr-only text; the visible tooltip is aria-hidden.
    expect(screen.getAllByText('Enable accessibility')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', ENABLE));
    expect(screen.getAllByText('Disable accessibility')).toHaveLength(2);
  });

  it('has no settings panel', () => {
    render(<AccessibilityWidget />);
    fireEvent.click(screen.getByRole('button', ENABLE));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('hides the button via X, keeping options applied', () => {
    render(<AccessibilityWidget />);
    fireEvent.click(screen.getByRole('button', ENABLE));

    fireEvent.click(screen.getByRole('button', { name: /hide accessibility button/i }));
    expect(screen.queryByTestId('accessibility-widget')).not.toBeInTheDocument();
    expect(document.documentElement).toHaveAttribute('data-a11y-motion', 'on');
  });

  it('is back after a remount (refresh) with options still applied', () => {
    const first = render(<AccessibilityWidget />);
    fireEvent.click(screen.getByRole('button', ENABLE));
    fireEvent.click(screen.getByRole('button', { name: /hide accessibility button/i }));
    first.unmount();

    render(<AccessibilityWidget />);
    expect(screen.getByTestId('accessibility-widget')).toBeInTheDocument();
    expect(document.documentElement).toHaveAttribute('data-a11y-motion', 'on');
  });
});
