'use client';

import React from 'react';
import { X } from 'lucide-react';
import { UniversalAccessIcon } from './universal-access-icon';
import {
  ACCESSIBILITY_ON_SETTINGS,
  DEFAULT_ACCESSIBILITY_SETTINGS,
  isDefaultSettings,
} from '@/lib/accessibility/settings';
import { useUIStore } from '@/lib/store/ui-slice';
import { useIsMounted } from '@/hooks/use-is-mounted';

/**
 * Floating accessibility control, fixed to the lower right. One click turns
 * every accessibility option on (larger text, high contrast, link highlights,
 * readable font, extra spacing, reduced motion); clicking again turns them all
 * off. The X hides the button until the next page load.
 *
 * State lives in the UI store (which persists it and applies it to <html>), so
 * the options keep applying after the button is hidden. The button's name and
 * tooltip describe the action the next click performs.
 */
export function AccessibilityWidget() {
  const settings = useUIStore((s) => s.accessibility);
  const setAccessibility = useUIStore((s) => s.setAccessibility);
  const [dismissed, setDismissed] = React.useState(false);
  const mounted = useIsMounted();

  if (dismissed) return null;

  // The store reads saved settings from localStorage in the browser but not on
  // the server, so the label (and the tooltip) must wait until after hydration
  // or the first client render would not match the server HTML.
  const isOn = mounted && !isDefaultSettings(settings);
  const label = isOn ? 'Disable accessibility' : 'Enable accessibility';

  const toggle = () =>
    setAccessibility(
      isOn
        ? { ...DEFAULT_ACCESSIBILITY_SETTINGS }
        : { ...ACCESSIBILITY_ON_SETTINGS },
    );

  return (
    <div
      data-testid="accessibility-widget"
      className="fixed bottom-10 right-4 z-50"
    >
      <div className="flex items-center rounded-full border border-border bg-popover text-popover-foreground shadow-md">
        <div className="group relative">
          <button
            type="button"
            onClick={toggle}
            className={`flex items-center rounded-l-full py-2 pl-3 pr-2 hover:bg-secondary focus-visible:bg-secondary ${
              isOn ? 'bg-primary/10 text-primary-text' : ''
            }`}
          >
            <UniversalAccessIcon className="h-6 w-6" />
            {/* The accessible name; the visible tooltip below is decorative. */}
            <span className="sr-only">{label}</span>
          </button>
          <span
            aria-hidden="true"
            className="pointer-events-none absolute bottom-full right-0 mb-2 whitespace-nowrap rounded-md bg-foreground px-2 py-1 text-xs font-medium text-background opacity-0 shadow-md transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100"
          >
            {label}
          </span>
        </div>
        <button
          type="button"
          aria-label="Hide accessibility button"
          onClick={() => setDismissed(true)}
          className="rounded-r-full py-2 pl-1 pr-2.5 text-muted-foreground hover:bg-secondary hover:text-foreground"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
