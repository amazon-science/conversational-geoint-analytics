/**
 * Contract (from exports/types/call sites):
 * - `ScrollArea` renders a Radix scroll-area root wrapping its children in a
 *   scrollable viewport; the children remain rendered/visible content.
 * - A caller-supplied className is merged with the base
 *   'relative overflow-hidden' classes on the root element.
 * - Remaining props (e.g. `type`, data-* attributes) are forwarded to the
 *   Radix root; `ref` points at the root element.
 * - The extra `viewportRef` prop is attached to the inner viewport element
 *   (the scrollable div), not the root — callers use it to drive
 *   programmatic scrolling.
 * - A vertical scrollbar (`ScrollBar`) is composed in by default; with
 *   `type="always"` it is present in the DOM with
 *   data-orientation="vertical" and vertical sizing classes.
 * - `ScrollBar` (exported separately) defaults to vertical orientation,
 *   applies orientation-specific classes (vertical: h-full w-2.5;
 *   horizontal: h-2.5 flex-col), merges caller className, forwards ref, and
 *   contains a thumb element.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import * as ScrollAreaPrimitive from '@radix-ui/react-scroll-area';
import { ScrollArea, ScrollBar } from '@/components/ui/scroll-area';

describe('ScrollArea', () => {
  it('renders children inside a scrollable viewport', () => {
    const { container } = render(
      <ScrollArea>
        <p>Scrollable content</p>
      </ScrollArea>,
    );

    const content = screen.getByText('Scrollable content');
    const viewport = container.querySelector(
      '[data-radix-scroll-area-viewport]',
    );
    expect(viewport).not.toBeNull();
    // the children must live inside the viewport, not beside it
    expect(viewport).toContainElement(content);
    expect(viewport).toHaveClass('h-full', 'w-full');
  });

  it('merges a caller className with the base root classes', () => {
    const { container } = render(
      <ScrollArea className="custom-scroll">content</ScrollArea>,
    );

    const root = container.firstElementChild as HTMLElement;
    expect(root).toHaveClass('custom-scroll');
    expect(root).toHaveClass('relative', 'overflow-hidden');
  });

  it('forwards ref to the root and arbitrary props through', () => {
    const ref = React.createRef<HTMLDivElement>();
    const { container } = render(
      <ScrollArea ref={ref} data-testid="sa-root">
        content
      </ScrollArea>,
    );

    expect(ref.current).toBe(container.firstElementChild);
    expect(screen.getByTestId('sa-root')).toBe(container.firstElementChild);
  });

  it('attaches viewportRef to the viewport element, not the root', () => {
    const viewportRef = React.createRef<HTMLDivElement>();
    const { container } = render(
      <ScrollArea viewportRef={viewportRef}>content</ScrollArea>,
    );

    expect(viewportRef.current).not.toBeNull();
    expect(viewportRef.current).toBe(
      container.querySelector('[data-radix-scroll-area-viewport]'),
    );
    expect(viewportRef.current).not.toBe(container.firstElementChild);
  });

  it('composes a vertical scrollbar when type="always"', () => {
    const { container } = render(
      <ScrollArea type="always">content</ScrollArea>,
    );

    const scrollbar = container.querySelector(
      '[data-orientation="vertical"]',
    );
    expect(scrollbar).not.toBeNull();
    // vertical variant classes from ScrollBar
    expect(scrollbar).toHaveClass('h-full', 'w-2.5');
  });
});

describe('ScrollBar', () => {
  // ScrollBar needs a Radix scroll-area root for context; using the real
  // primitive here exercises the exported ScrollBar in isolation from our
  // ScrollArea wrapper.
  const renderInRoot = (ui: React.ReactElement) =>
    render(
      <ScrollAreaPrimitive.Root type="always">
        <ScrollAreaPrimitive.Viewport>content</ScrollAreaPrimitive.Viewport>
        {ui}
      </ScrollAreaPrimitive.Root>,
    );

  it('defaults to vertical orientation with vertical sizing classes', () => {
    renderInRoot(<ScrollBar data-testid="bar" />);

    const bar = screen.getByTestId('bar');
    expect(bar).toHaveAttribute('data-orientation', 'vertical');
    expect(bar).toHaveClass('h-full', 'w-2.5', 'border-l');
    expect(bar).not.toHaveClass('flex-col');
    // base classes shared by both orientations
    expect(bar).toHaveClass('touch-none', 'select-none');
    // NOTE: the thumb element only mounts after Radix measures real sizes
    // via ResizeObserver, which jsdom cannot provide — not asserted here.
  });

  it('applies horizontal classes when orientation="horizontal"', () => {
    renderInRoot(<ScrollBar data-testid="bar" orientation="horizontal" />);

    const bar = screen.getByTestId('bar');
    expect(bar).toHaveAttribute('data-orientation', 'horizontal');
    expect(bar).toHaveClass('h-2.5', 'flex-col', 'border-t');
    expect(bar).not.toHaveClass('w-2.5');
  });

  it('merges caller className and forwards ref', () => {
    const ref = React.createRef<HTMLDivElement>();
    renderInRoot(
      <ScrollBar data-testid="bar" ref={ref} className="custom-bar" />,
    );

    const bar = screen.getByTestId('bar');
    expect(bar).toHaveClass('custom-bar');
    expect(bar).toHaveClass('transition-colors');
    expect(ref.current).toBe(bar);
  });
});
