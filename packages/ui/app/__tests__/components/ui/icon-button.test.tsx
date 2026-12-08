/**
 * Contract (from IconButtonProps and call sites):
 * - `IconButton` renders a native <button> with its children as content and
 *   forwards all standard button props (onClick, disabled, type, ...) and ref.
 * - `label` provides accessibility: it becomes the aria-label AND a visually
 *   hidden (sr-only) text node. Without `label`, neither is rendered.
 * - `isLoading`:
 *   - disables the button even if `disabled` is not set;
 *   - swaps children for `loadingIcon` when one is provided;
 *   - keeps showing children when no `loadingIcon` is provided.
 * - When not loading, `loadingIcon` is ignored and children render.
 * - `disabled` alone also disables the button; a disabled button does not
 *   fire clicks.
 * - `className` is merged with the variant classes on the button.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { IconButton } from '@/components/ui/icon-button';

describe('IconButton', () => {
  it('renders children inside a button and fires clicks', () => {
    const onClick = jest.fn();
    render(
      <IconButton onClick={onClick}>
        <svg data-testid="gear-icon" />
      </IconButton>,
    );

    const button = screen.getByRole('button');
    expect(screen.getByTestId('gear-icon')).toBeInTheDocument();
    expect(button).toBeEnabled();

    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('exposes label as the accessible name and as sr-only text', () => {
    render(<IconButton label="Delete item">x</IconButton>);

    const button = screen.getByRole('button', { name: 'Delete item' });
    expect(button).toHaveAttribute('aria-label', 'Delete item');
    // hidden duplicate for screen readers that ignore aria-label
    const srText = screen.getByText('Delete item');
    expect(srText).toHaveClass('sr-only');
  });

  it('renders no aria-label or sr-only span when label is omitted', () => {
    render(<IconButton>x</IconButton>);

    const button = screen.getByRole('button');
    expect(button).not.toHaveAttribute('aria-label');
    expect(button.querySelector('.sr-only')).toBeNull();
  });

  it('disables the button while loading even without disabled prop', () => {
    const onClick = jest.fn();
    render(
      <IconButton isLoading onClick={onClick}>
        x
      </IconButton>,
    );

    const button = screen.getByRole('button');
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('shows loadingIcon instead of children while loading', () => {
    render(
      <IconButton
        isLoading
        loadingIcon={<span data-testid="spinner">...</span>}
      >
        <span data-testid="normal-icon" />
      </IconButton>,
    );

    expect(screen.getByTestId('spinner')).toBeInTheDocument();
    expect(screen.queryByTestId('normal-icon')).not.toBeInTheDocument();
  });

  it('keeps showing children when loading without a loadingIcon', () => {
    render(
      <IconButton isLoading>
        <span data-testid="normal-icon" />
      </IconButton>,
    );

    expect(screen.getByTestId('normal-icon')).toBeInTheDocument();
  });

  it('ignores loadingIcon when not loading', () => {
    render(
      <IconButton loadingIcon={<span data-testid="spinner" />}>
        <span data-testid="normal-icon" />
      </IconButton>,
    );

    expect(screen.getByTestId('normal-icon')).toBeInTheDocument();
    expect(screen.queryByTestId('spinner')).not.toBeInTheDocument();
    expect(screen.getByRole('button')).toBeEnabled();
  });

  it('respects an explicit disabled prop', () => {
    render(<IconButton disabled>x</IconButton>);
    expect(screen.getByRole('button')).toBeDisabled();
  });

  it('merges a caller-supplied className and forwards the ref', () => {
    const ref = React.createRef<HTMLButtonElement>();
    render(
      <IconButton ref={ref} className="my-custom-class">
        x
      </IconButton>,
    );

    const button = screen.getByRole('button');
    expect(button).toHaveClass('my-custom-class');
    expect(ref.current).toBe(button);
  });
});
