/**
 * Contract for components/ui/toaster.tsx — <Toaster />:
 *
 * - Subscribes to the shared toast store (useToast) and renders one <Toast>
 *   per queued toast inside a ToastProvider + ToastViewport region.
 * - Each toast shows its `title` and `description` when present; either may
 *   be omitted independently and then simply is not rendered.
 * - Each toast renders the caller-provided `action` element (when given) and
 *   always renders a close control (toast-close).
 * - Remaining toast props (variant, open, onOpenChange, ...) are spread onto
 *   the Toast, so closing via the close button dismisses the toast through
 *   the store (it disappears from the DOM once closed and removed).
 * - Renders no toast items when the store is empty (just the viewport).
 */

import { act, fireEvent, render, screen } from '@testing-library/react';

import { Toaster } from '@/components/ui/toaster';
import { toast, useToast } from '@/components/ui/use-toast';
import { ToastAction } from '@/components/ui/toast';
import { renderHook } from '@testing-library/react';

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  // Drain the shared module-level toast store so tests stay independent.
  const { result, unmount } = renderHook(() => useToast());
  act(() => {
    result.current.dismiss();
    jest.runAllTimers();
  });
  unmount();
  jest.useRealTimers();
});

describe('Toaster', () => {
  it('renders no toast items when the store is empty', () => {
    render(<Toaster />);

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('renders a queued toast with its title and description', () => {
    render(<Toaster />);

    act(() => {
      toast({
        title: 'Saved',
        description: 'Workspace saved successfully.',
        duration: Infinity,
      });
    });

    expect(screen.getByText('Saved')).toBeInTheDocument();
    expect(
      screen.getByText('Workspace saved successfully.'),
    ).toBeInTheDocument();
  });

  it('omits the title element when only a description is provided (and vice versa)', () => {
    render(<Toaster />);

    act(() => {
      toast({ description: 'desc only', duration: Infinity });
      toast({ title: 'title only', duration: Infinity });
    });

    const descOnlyToast = screen
      .getByText('desc only')
      .closest('li') as HTMLElement;
    const titleOnlyToast = screen
      .getByText('title only')
      .closest('li') as HTMLElement;

    // The text grid of the description-only toast has exactly one child.
    expect(
      (screen.getByText('desc only').parentElement as HTMLElement).children,
    ).toHaveLength(1);
    expect(
      (screen.getByText('title only').parentElement as HTMLElement).children,
    ).toHaveLength(1);
    expect(descOnlyToast).not.toBe(titleOnlyToast);
  });

  it('renders multiple toasts at once', () => {
    render(<Toaster />);

    act(() => {
      toast({ title: 'first', duration: Infinity });
      toast({ title: 'second', duration: Infinity });
    });

    expect(screen.getByText('first')).toBeInTheDocument();
    expect(screen.getByText('second')).toBeInTheDocument();
  });

  it('renders the caller-provided action element', () => {
    render(<Toaster />);

    act(() => {
      toast({
        title: 'Deleted',
        action: <ToastAction altText="Undo delete">Undo</ToastAction>,
        duration: Infinity,
      });
    });

    expect(screen.getByText('Undo')).toBeInTheDocument();
  });

  it('dismisses a toast via its close button and removes it after the delay', () => {
    render(<Toaster />);

    act(() => {
      toast({ title: 'Closable', duration: Infinity });
    });
    expect(screen.getByText('Closable')).toBeInTheDocument();

    const toastItem = screen.getByText('Closable').closest('li') as HTMLElement;
    const closeButton = toastItem.querySelector(
      '[toast-close]',
    ) as HTMLElement;
    expect(closeButton).not.toBeNull();

    fireEvent.click(closeButton);

    // Store marks it open:false; after the 5s removal delay it is gone.
    act(() => {
      jest.runAllTimers();
    });
    expect(screen.queryByText('Closable')).not.toBeInTheDocument();
  });

  it('passes remaining toast props through to the Toast element', () => {
    render(<Toaster />);

    act(() => {
      toast({
        title: 'Danger',
        variant: 'destructive',
        duration: Infinity,
      });
    });

    const toastItem = screen.getByText('Danger').closest('li') as HTMLElement;
    expect(toastItem.className).toContain('destructive');
  });
});
