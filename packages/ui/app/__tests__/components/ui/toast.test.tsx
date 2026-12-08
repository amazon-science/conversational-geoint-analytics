/**
 * Contract for components/ui/toast.tsx — shadcn-style wrappers around
 * @radix-ui/react-toast:
 *
 * - ToastProvider/ToastViewport establish the toast region; the viewport is
 *   an ordered list (role="list"-ish <ol>) that merges caller className with
 *   its fixed-positioning base classes and forwards its ref.
 * - Toast renders a Radix Root (role="status" list item when open) and
 *   supports a `variant` prop ("default" | "destructive"). The destructive
 *   variant applies destructive styling tokens the default does not; omitting
 *   variant behaves like "default". Caller className is merged, ref
 *   forwarded, and remaining props (open, onOpenChange, data-*) pass through.
 * - ToastTitle / ToastDescription render their children with base typography
 *   classes, merge className, and forward refs.
 * - ToastClose renders a button carrying the `toast-close` attribute;
 *   clicking it closes the toast (Radix fires onOpenChange(false)).
 * - ToastAction renders a button (requires altText); clicking it also closes
 *   the toast after invoking its onClick.
 */

import { createRef } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import {
  Toast,
  ToastAction,
  ToastClose,
  ToastDescription,
  ToastProvider,
  ToastTitle,
  ToastViewport,
} from '@/components/ui/toast';

function renderToast(
  toastProps: React.ComponentProps<typeof Toast> = {},
  children?: React.ReactNode,
) {
  return render(
    <ToastProvider>
      <Toast open duration={Infinity} {...toastProps}>
        {children ?? (
          <>
            <ToastTitle>Saved</ToastTitle>
            <ToastDescription>Your workspace was saved.</ToastDescription>
          </>
        )}
      </Toast>
      <ToastViewport />
    </ToastProvider>,
  );
}

describe('Toast', () => {
  it('renders title and description content inside a list-item toast', () => {
    renderToast({ 'data-testid': 'toast' } as never);

    const toast = screen.getByTestId('toast');
    expect(toast.tagName).toBe('LI');
    expect(toast).toHaveTextContent('Saved');
    expect(toast).toHaveTextContent('Your workspace was saved.');
  });

  it('does not render content when closed', () => {
    renderToast({ open: false });

    expect(screen.queryByText('Saved')).not.toBeInTheDocument();
  });

  it('applies destructive styling only for the destructive variant', () => {
    const { unmount } = renderToast({ 'data-testid': 'toast' } as never);
    expect(screen.getByTestId('toast').className).not.toContain('destructive');
    unmount();

    renderToast({
      variant: 'destructive',
      'data-testid': 'toast',
    } as never);
    expect(screen.getByTestId('toast').className).toContain(
      'bg-destructive',
    );
  });

  it('treats an explicit default variant like the implicit default', () => {
    const { unmount } = renderToast({
      variant: 'default',
      'data-testid': 'toast',
    } as never);
    const explicit = screen.getByTestId('toast').className;
    unmount();

    renderToast({ 'data-testid': 'toast' } as never);
    expect(screen.getByTestId('toast').className).toBe(explicit);
  });

  it('merges caller className with base classes and forwards its ref', () => {
    const ref = createRef<HTMLLIElement>();
    renderToast({
      className: 'my-toast',
      'data-testid': 'toast',
      ref,
    } as never);

    const toast = screen.getByTestId('toast');
    expect(toast).toHaveClass('my-toast');
    expect(toast.className).toContain('pointer-events-auto');
    expect(ref.current).toBe(toast);
  });

  it('names the icon-only close button for assistive tech', () => {
    renderToast(
      { open: true },
      <>
        <ToastTitle>Saved</ToastTitle>
        <ToastClose />
      </>,
    );

    expect(
      screen.getByRole('button', { name: 'Close notification' }),
    ).toBeInTheDocument();
  });

  it('fires onOpenChange(false) when the close button is clicked', async () => {
    const user = userEvent.setup();
    const onOpenChange = jest.fn();
    renderToast(
      // uncontrolled (defaultOpen) so closing actually unmounts the toast
      { open: undefined, defaultOpen: true, onOpenChange },
      <>
        <ToastTitle>Saved</ToastTitle>
        <ToastClose data-testid="close" />
      </>,
    );

    const close = screen.getByTestId('close');
    // close buttons are tagged so Radix swipe logic can identify them
    expect(close).toHaveAttribute('toast-close');
    await user.click(close);

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(screen.queryByText('Saved')).not.toBeInTheDocument();
  });

  it('invokes the action handler and then closes the toast on click', async () => {
    const user = userEvent.setup();
    const onOpenChange = jest.fn();
    const onAction = jest.fn();
    renderToast(
      { onOpenChange },
      <ToastAction altText="Retry the save" onClick={onAction}>
        Retry
      </ToastAction>,
    );

    await user.click(screen.getByRole('button', { name: 'Retry' }));

    expect(onAction).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});

describe('ToastViewport', () => {
  it('merges className, keeps positioning base classes and forwards ref', () => {
    const ref = createRef<HTMLOListElement>();
    render(
      <ToastProvider>
        <ToastViewport className="custom-vp" data-testid="vp" ref={ref} />
      </ToastProvider>,
    );

    const vp = screen.getByTestId('vp');
    expect(vp.tagName).toBe('OL');
    expect(vp).toHaveClass('custom-vp');
    expect(vp.className).toContain('fixed');
    expect(ref.current).toBe(vp);
  });
});

describe('ToastTitle and ToastDescription', () => {
  it('render children with merged classNames and forwarded refs', () => {
    const titleRef = createRef<HTMLDivElement>();
    const descRef = createRef<HTMLDivElement>();
    renderToast(
      {},
      <>
        <ToastTitle ref={titleRef} className="t-extra" data-testid="title">
          Heads up
        </ToastTitle>
        <ToastDescription ref={descRef} className="d-extra" data-testid="desc">
          Details here
        </ToastDescription>
      </>,
    );

    const title = screen.getByTestId('title');
    expect(title).toHaveTextContent('Heads up');
    expect(title).toHaveClass('t-extra');
    expect(title.className).toContain('font-semibold');
    expect(titleRef.current).toBe(title);

    const desc = screen.getByTestId('desc');
    expect(desc).toHaveTextContent('Details here');
    expect(desc).toHaveClass('d-extra');
    expect(desc.className).toContain('text-sm');
    expect(descRef.current).toBe(desc);
  });
});

describe('ToastAction and ToastClose styling', () => {
  it('merge caller className with base classes and forward refs', () => {
    const actionRef = createRef<HTMLButtonElement>();
    const closeRef = createRef<HTMLButtonElement>();
    renderToast(
      {},
      <>
        <ToastAction
          altText="Undo the change"
          ref={actionRef}
          className="a-extra"
          data-testid="action"
        >
          Undo
        </ToastAction>
        <ToastClose ref={closeRef} className="c-extra" data-testid="close" />
      </>,
    );

    const action = screen.getByTestId('action');
    expect(action).toHaveClass('a-extra');
    expect(action.className).toContain('inline-flex');
    expect(actionRef.current).toBe(action);

    const close = screen.getByTestId('close');
    expect(close).toHaveClass('c-extra');
    expect(close.className).toContain('absolute');
    expect(closeRef.current).toBe(close);
  });
});
