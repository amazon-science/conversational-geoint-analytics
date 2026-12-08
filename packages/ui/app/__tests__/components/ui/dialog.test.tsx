/**
 * Contract for components/ui/dialog.tsx
 *
 * A shadcn-style composition over @radix-ui/react-dialog:
 * - Dialog / DialogTrigger / DialogContent compose into a modal dialog:
 *   nothing renders until opened; clicking the trigger opens an element with
 *   role="dialog"; Escape closes it.
 * - DialogContent renders inside a portal, automatically renders an overlay
 *   behind it (DialogOverlay) and an X close button labelled "Close"
 *   (sr-only text) that closes the dialog when clicked — consumers never
 *   mount overlay or close button themselves.
 * - DialogContent wraps its children in React.Suspense with a
 *   "Loading content..." fallback, so lazily-loaded children show the
 *   fallback until resolved.
 * - DialogContent assigns itself a stable, unique id prefixed with
 *   "dialog-content-".
 * - DialogTitle / DialogDescription label the dialog (aria-labelledby /
 *   aria-describedby via radix) and forward refs.
 * - DialogHeader / DialogFooter are plain layout divs that render children
 *   and pass through arbitrary HTML attributes.
 * - Every styled part merges a caller-supplied className with its base
 *   classes; forwardRef parts (Overlay, Content, Title, Description)
 *   forward refs to the underlying DOM node.
 * - DialogClose closes the dialog when clicked.
 * - DialogPortal renders children into document.body (or a custom
 *   `container`), and is memoized on children + container so unrelated
 *   parent re-renders do not re-mount portal contents.
 * - The dialog is controllable via `open` / `onOpenChange` on the root.
 */

import React, { createRef, useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// The shared __mocks__/@radix-ui/react-slot.js (wired via moduleNameMapper)
// predates radix's `createSlottable` export, which @radix-ui/react-dialog
// requires at import time. Extend the shared mock with a pass-through
// Slottable factory; everything else is unchanged.
jest.mock('@radix-ui/react-slot', () => {
  const actual = jest.requireActual('@radix-ui/react-slot');
  const createSlottable = () => {
    const Slottable = ({ children }: { children: React.ReactNode }) =>
      children;
    Slottable.displayName = 'Slottable';
    Slottable.__radixId = 'radix.slottable';
    return Slottable;
  };
  return { ...actual, createSlottable };
});

import {
  Dialog,
  DialogPortal,
  DialogOverlay,
  DialogTrigger,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogFooter,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog';

function DemoDialog({
  defaultOpen = false,
  contentClassName,
}: {
  defaultOpen?: boolean;
  contentClassName?: string;
}) {
  return (
    <Dialog defaultOpen={defaultOpen}>
      <DialogTrigger>Open settings</DialogTrigger>
      <DialogContent className={contentClassName}>
        <DialogHeader data-testid="header">
          <DialogTitle>Settings</DialogTitle>
          <DialogDescription>Adjust your preferences.</DialogDescription>
        </DialogHeader>
        <DialogFooter data-testid="footer">
          <DialogClose>Dismiss</DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

describe('Dialog composition', () => {
  it('renders nothing until the trigger is clicked, then shows a dialog', async () => {
    const user = userEvent.setup();
    render(<DemoDialog />);

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText('Adjust your preferences.')).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Open settings' }));

    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Adjust your preferences.');
  });

  it('labels the dialog with the title and description', () => {
    render(<DemoDialog defaultOpen />);

    const dialog = screen.getByRole('dialog', { name: 'Settings' });
    expect(dialog).toHaveAccessibleDescription('Adjust your preferences.');
  });

  it('closes when a DialogClose child is clicked', async () => {
    const user = userEvent.setup();
    render(<DemoDialog defaultOpen />);

    await user.click(screen.getByRole('button', { name: 'Dismiss' }));

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('closes when Escape is pressed', async () => {
    const user = userEvent.setup();
    render(<DemoDialog defaultOpen />);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('supports controlled open state via open/onOpenChange', async () => {
    const user = userEvent.setup();

    function Controlled() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button onClick={() => setOpen(true)}>external open</button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent>
              <DialogTitle>Controlled</DialogTitle>
              <DialogDescription>desc</DialogDescription>
            </DialogContent>
          </Dialog>
        </>
      );
    }

    render(<Controlled />);
    expect(screen.queryByRole('dialog')).toBeNull();

    await user.click(screen.getByRole('button', { name: 'external open' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('DialogContent', () => {
  it('automatically renders an overlay behind the content in a portal', () => {
    const { container } = render(<DemoDialog defaultOpen />);

    const dialog = screen.getByRole('dialog');
    // Portalled: content is NOT inside the component's own container
    expect(container).not.toContainElement(dialog);

    // The overlay sibling rendered automatically by DialogContent
    const overlay = document.querySelector('.fixed.inset-0');
    expect(overlay).not.toBeNull();
    expect(overlay!.className).toContain('bg-black/80');
    expect(overlay).not.toBe(dialog);
  });

  it('automatically renders a close button that closes the dialog', async () => {
    const user = userEvent.setup();
    render(
      <Dialog defaultOpen>
        <DialogContent>
          <DialogTitle>T</DialogTitle>
          <DialogDescription>D</DialogDescription>
          body text
        </DialogContent>
      </Dialog>,
    );

    // Only the auto-injected close button exists (sr-only "Close" label;
    // the mocked lucide X icon also contributes to the accessible name)
    const closeButton = screen.getByRole('button', { name: /Close/ });
    expect(closeButton).toBeInTheDocument();
    expect(closeButton).toHaveTextContent('Close');

    await user.click(closeButton);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('merges a custom className with base classes, forwards its ref, and gets a unique dialog-content id', () => {
    const ref = createRef<HTMLDivElement>();
    render(
      <Dialog defaultOpen>
        <DialogContent ref={ref} className="my-content">
          <DialogTitle>T</DialogTitle>
          <DialogDescription>D</DialogDescription>
        </DialogContent>
      </Dialog>,
    );

    const dialog = screen.getByRole('dialog');
    expect(ref.current).toBe(dialog);
    expect(dialog).toHaveClass('my-content');
    expect(dialog.className).toContain('max-w-lg');
    expect(dialog.id).toMatch(/^dialog-content-/);
  });

  it('renders lazily-suspending children with the Loading fallback until they resolve', async () => {
    let resolveChild!: (mod: {
      default: React.ComponentType;
    }) => void;
    const LazyChild = React.lazy(
      () =>
        new Promise<{ default: React.ComponentType }>((resolve) => {
          resolveChild = resolve;
        }),
    );

    render(
      <Dialog defaultOpen>
        <DialogContent>
          <DialogTitle>T</DialogTitle>
          <DialogDescription>D</DialogDescription>
          <LazyChild />
        </DialogContent>
      </Dialog>,
    );

    // Suspense fallback is shown while the child is loading
    expect(screen.getByText('Loading content...')).toBeInTheDocument();

    resolveChild({ default: () => <p>lazy body</p> });

    expect(await screen.findByText('lazy body')).toBeInTheDocument();
    expect(screen.queryByText('Loading content...')).toBeNull();
  });
});

describe('DialogOverlay', () => {
  it('merges a custom className with base classes and forwards its ref', () => {
    const ref = createRef<HTMLDivElement>();
    render(
      <Dialog defaultOpen>
        <DialogPortal>
          <DialogOverlay ref={ref} className="my-overlay" data-testid="ovl" />
        </DialogPortal>
      </Dialog>,
    );

    const overlay = screen.getByTestId('ovl');
    expect(ref.current).toBe(overlay);
    expect(overlay).toHaveClass('my-overlay');
    expect(overlay.className).toContain('bg-black/80');
    expect(overlay.className).toContain('inset-0');
  });
});

describe('DialogPortal', () => {
  it('renders children into a custom container element', () => {
    const target = document.createElement('div');
    document.body.appendChild(target);
    try {
      render(
        <Dialog defaultOpen>
          <DialogPortal container={target}>
            <span data-testid="ported">ported content</span>
          </DialogPortal>
        </Dialog>,
      );

      const ported = screen.getByTestId('ported');
      expect(target).toContainElement(ported);
    } finally {
      document.body.removeChild(target);
    }
  });

  it('re-renders when children change but not when only unrelated parent state changes', () => {
    const stableChildren = <span data-testid="stable">stable</span>;

    function Harness({
      tick,
      label,
    }: {
      tick: number;
      label?: string;
    }) {
      return (
        <Dialog defaultOpen>
          <span data-tick={tick} />
          <DialogPortal>
            {label ? (
              <span data-testid="stable">{label}</span>
            ) : (
              stableChildren
            )}
          </DialogPortal>
        </Dialog>
      );
    }

    const { rerender } = render(<Harness tick={1} />);
    const first = screen.getByTestId('stable');
    expect(first).toHaveTextContent('stable');

    // Same children reference, unrelated parent update: memo comparator
    // skips the portal re-render and the exact same DOM node survives.
    rerender(<Harness tick={2} />);
    expect(screen.getByTestId('stable')).toBe(first);
    expect(screen.getByTestId('stable')).toHaveTextContent('stable');

    // New children DO propagate through the memo boundary — the portal
    // must not swallow real content updates.
    rerender(<Harness tick={2} label="changed" />);
    expect(screen.getByTestId('stable')).toHaveTextContent('changed');
  });
});

describe('DialogHeader and DialogFooter', () => {
  it('render layout divs with children, merged className, and passthrough attributes', () => {
    render(
      <>
        <DialogHeader className="hdr-extra" data-testid="hdr" id="h1">
          head content
        </DialogHeader>
        <DialogFooter className="ftr-extra" data-testid="ftr">
          foot content
        </DialogFooter>
      </>,
    );

    const header = screen.getByTestId('hdr');
    expect(header.tagName).toBe('DIV');
    expect(header).toHaveTextContent('head content');
    expect(header).toHaveClass('hdr-extra');
    expect(header.className).toContain('flex-col');
    expect(header).toHaveAttribute('id', 'h1');

    const footer = screen.getByTestId('ftr');
    expect(footer.tagName).toBe('DIV');
    expect(footer).toHaveTextContent('foot content');
    expect(footer).toHaveClass('ftr-extra');
    expect(footer.className).toContain('flex-col-reverse');
  });
});

describe('DialogTitle and DialogDescription', () => {
  it('merge custom classNames with base styling and forward refs', () => {
    const titleRef = createRef<HTMLHeadingElement>();
    const descRef = createRef<HTMLParagraphElement>();

    render(
      <Dialog defaultOpen>
        <DialogContent>
          <DialogTitle ref={titleRef} className="ttl-extra">
            My Title
          </DialogTitle>
          <DialogDescription ref={descRef} className="dsc-extra">
            My description
          </DialogDescription>
        </DialogContent>
      </Dialog>,
    );

    expect(titleRef.current).toHaveTextContent('My Title');
    expect(titleRef.current).toHaveClass('ttl-extra');
    expect(titleRef.current!.className).toContain('font-semibold');

    expect(descRef.current).toHaveTextContent('My description');
    expect(descRef.current).toHaveClass('dsc-extra');
    expect(descRef.current!.className).toContain('text-muted-foreground');
  });
});
