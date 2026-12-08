/**
 * Contract for components/ui/memoized.tsx — MemoButton, MemoText,
 * MemoContainer, MemoHeader, MemoLabel
 *
 * - MemoButton renders a real <button> with its children, merges the caller
 *   className with base styling, applies variant-specific classes
 *   ("default" | "destructive" | "outline" | "secondary" | "ghost" | "link",
 *   defaulting to "default") and size-specific classes
 *   ("default" | "sm" | "lg" | "icon", defaulting to "default"), forwards
 *   arbitrary button attributes (disabled, type, data-*), and invokes
 *   onClick when the user clicks.
 * - MemoText renders a <span>, MemoContainer a <div>, each passing className
 *   and arbitrary HTML attributes through and rendering children.
 * - MemoHeader renders an <h{level}> element for level 1-6 (default 3),
 *   passing className/attributes/children through.
 * - MemoLabel renders a <label> with htmlFor wired to the `htmlFor` prop and
 *   base label styling merged with the caller className.
 * - Every component is memoized with a custom comparator: re-rendering with
 *   identical compared props (MemoButton: children/className/variant/size/
 *   disabled/onClick; MemoText & MemoContainer: children/className;
 *   MemoHeader: those plus level; MemoLabel: children/className/htmlFor)
 *   skips the re-render entirely — changes to props outside that list are
 *   NOT reflected in the DOM. Changing any compared prop re-renders and
 *   picks up all pending prop changes.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  MemoButton,
  MemoText,
  MemoContainer,
  MemoHeader,
  MemoLabel,
} from '@/components/ui/memoized';

describe('MemoButton', () => {
  it('renders a button with children and default variant/size classes', () => {
    render(<MemoButton>Save</MemoButton>);

    const button = screen.getByRole('button', { name: 'Save' });
    expect(button.className).toContain('bg-primary');
    expect(button.className).toContain('h-10 px-4 py-2');
  });

  it.each([
    ['destructive', 'bg-destructive'],
    ['outline', 'border border-subtle'],
    ['secondary', 'bg-secondary'],
    ['ghost', 'hover:bg-accent'],
    ['link', 'underline-offset-4'],
  ] as const)('applies %s variant styling', (variant, expectedClass) => {
    render(<MemoButton variant={variant}>btn</MemoButton>);
    expect(screen.getByRole('button').className).toContain(expectedClass);
  });

  it.each([
    ['sm', 'h-9 rounded-md px-3'],
    ['lg', 'h-11 rounded-md px-8'],
    ['icon', 'h-10 w-10'],
  ] as const)('applies %s size styling', (size, expectedClass) => {
    render(<MemoButton size={size}>btn</MemoButton>);
    expect(screen.getByRole('button').className).toContain(expectedClass);
  });

  it('merges a caller className and forwards arbitrary attributes', () => {
    render(
      <MemoButton className="my-extra" type="submit" data-testid="mb">
        btn
      </MemoButton>,
    );

    const button = screen.getByTestId('mb');
    expect(button.className).toContain('my-extra');
    expect(button).toHaveAttribute('type', 'submit');
  });

  it('invokes onClick when clicked and not when disabled', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    const { rerender } = render(
      <MemoButton onClick={onClick}>Go</MemoButton>,
    );

    await user.click(screen.getByRole('button', { name: 'Go' }));
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(
      <MemoButton onClick={onClick} disabled>
        Go
      </MemoButton>,
    );
    const button = screen.getByRole('button', { name: 'Go' });
    expect(button).toBeDisabled();
    await user.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('skips re-render when compared props are unchanged, so uncompared prop changes are dropped', () => {
    const onClick = jest.fn();
    const { rerender } = render(
      <MemoButton onClick={onClick} title="old">
        Same
      </MemoButton>,
    );

    // Only `title` (not part of the comparator) changes → memo comparator
    // reports equality → no re-render → DOM keeps the stale title.
    rerender(
      <MemoButton onClick={onClick} title="new">
        Same
      </MemoButton>,
    );
    expect(screen.getByRole('button')).toHaveAttribute('title', 'old');
  });

  it.each([
    ['children', { children: 'Changed' }],
    ['className', { children: 'Same', className: 'other' }],
    ['variant', { children: 'Same', variant: 'ghost' as const }],
    ['size', { children: 'Same', size: 'lg' as const }],
    ['disabled', { children: 'Same', disabled: true }],
    ['onClick', { children: 'Same', onClick: jest.fn() }],
  ])(
    're-renders (picking up pending attribute changes) when %s changes',
    (_name, overrides) => {
      const onClick = jest.fn();
      const { rerender } = render(
        <MemoButton onClick={onClick} title="old">
          Same
        </MemoButton>,
      );

      const { children, ...rest } = overrides;
      rerender(
        <MemoButton onClick={onClick} title="new" {...rest}>
          {children}
        </MemoButton>,
      );
      expect(screen.getByRole('button')).toHaveAttribute('title', 'new');
    },
  );
});

describe('MemoText', () => {
  it('renders a span with children, className and passthrough attributes', () => {
    render(
      <MemoText className="txt" data-testid="mt" id="the-id">
        hello text
      </MemoText>,
    );

    const span = screen.getByTestId('mt');
    expect(span.tagName).toBe('SPAN');
    expect(span).toHaveTextContent('hello text');
    expect(span).toHaveClass('txt');
    expect(span).toHaveAttribute('id', 'the-id');
  });

  it('only re-renders when children or className change', () => {
    const { rerender } = render(
      <MemoText className="a" data-testid="mt" title="old">
        stable
      </MemoText>,
    );

    // Uncompared prop change alone is ignored.
    rerender(
      <MemoText className="a" data-testid="mt" title="new">
        stable
      </MemoText>,
    );
    expect(screen.getByTestId('mt')).toHaveAttribute('title', 'old');

    // Compared prop (className) change forces the update through.
    rerender(
      <MemoText className="b" data-testid="mt" title="new">
        stable
      </MemoText>,
    );
    const span = screen.getByTestId('mt');
    expect(span).toHaveClass('b');
    expect(span).toHaveAttribute('title', 'new');

    // Compared prop (children) change also forces the update through.
    rerender(
      <MemoText className="b" data-testid="mt" title="newer">
        changed
      </MemoText>,
    );
    expect(screen.getByTestId('mt')).toHaveTextContent('changed');
    expect(screen.getByTestId('mt')).toHaveAttribute('title', 'newer');
  });
});

describe('MemoContainer', () => {
  it('renders a div with children, className and passthrough attributes', () => {
    render(
      <MemoContainer className="box" data-testid="mc" role="group">
        <span>inner</span>
      </MemoContainer>,
    );

    const div = screen.getByTestId('mc');
    expect(div.tagName).toBe('DIV');
    expect(div).toHaveClass('box');
    expect(div).toHaveAttribute('role', 'group');
    expect(screen.getByText('inner')).toBeInTheDocument();
  });

  it('only re-renders when className or children change', () => {
    const { rerender } = render(
      <MemoContainer className="a" data-testid="mc" title="old">
        stable
      </MemoContainer>,
    );

    rerender(
      <MemoContainer className="a" data-testid="mc" title="new">
        stable
      </MemoContainer>,
    );
    expect(screen.getByTestId('mc')).toHaveAttribute('title', 'old');

    rerender(
      <MemoContainer className="b" data-testid="mc" title="new">
        stable
      </MemoContainer>,
    );
    expect(screen.getByTestId('mc')).toHaveAttribute('title', 'new');
    expect(screen.getByTestId('mc')).toHaveClass('b');
  });
});

describe('MemoHeader', () => {
  it('renders an h3 by default', () => {
    render(<MemoHeader>Default heading</MemoHeader>);
    expect(
      screen.getByRole('heading', { level: 3, name: 'Default heading' }),
    ).toBeInTheDocument();
  });

  it.each([1, 2, 4, 5, 6] as const)('renders an h%i for level=%i', (level) => {
    render(<MemoHeader level={level}>Heading {level}</MemoHeader>);
    expect(
      screen.getByRole('heading', { level, name: `Heading ${level}` }),
    ).toBeInTheDocument();
  });

  it('passes className and attributes through to the heading element', () => {
    render(
      <MemoHeader level={2} className="head" data-testid="mh">
        Title
      </MemoHeader>,
    );

    const heading = screen.getByTestId('mh');
    expect(heading.tagName).toBe('H2');
    expect(heading).toHaveClass('head');
  });

  it('re-renders when level changes but not for uncompared prop changes', () => {
    const { rerender } = render(
      <MemoHeader level={2} data-testid="mh" title="old">
        stable
      </MemoHeader>,
    );

    rerender(
      <MemoHeader level={2} data-testid="mh" title="new">
        stable
      </MemoHeader>,
    );
    expect(screen.getByTestId('mh')).toHaveAttribute('title', 'old');

    rerender(
      <MemoHeader level={4} data-testid="mh" title="new">
        stable
      </MemoHeader>,
    );
    const heading = screen.getByTestId('mh');
    expect(heading.tagName).toBe('H4');
    expect(heading).toHaveAttribute('title', 'new');
  });
});

describe('MemoLabel', () => {
  it('renders a label associated with a control via htmlFor', () => {
    render(
      <>
        <MemoLabel htmlFor="email">Email address</MemoLabel>
        <input id="email" type="text" />
      </>,
    );

    const input = screen.getByLabelText('Email address');
    expect(input).toHaveAttribute('id', 'email');
  });

  it('merges base label styling with a caller className', () => {
    render(
      <MemoLabel className="extra" data-testid="ml">
        Name
      </MemoLabel>,
    );

    const label = screen.getByTestId('ml');
    expect(label.tagName).toBe('LABEL');
    expect(label.className).toContain('text-sm font-medium');
    expect(label.className).toContain('extra');
  });

  it('re-renders when htmlFor changes but not for uncompared prop changes', () => {
    const { rerender } = render(
      <MemoLabel htmlFor="a" data-testid="ml" title="old">
        stable
      </MemoLabel>,
    );

    rerender(
      <MemoLabel htmlFor="a" data-testid="ml" title="new">
        stable
      </MemoLabel>,
    );
    expect(screen.getByTestId('ml')).toHaveAttribute('title', 'old');

    rerender(
      <MemoLabel htmlFor="b" data-testid="ml" title="new">
        stable
      </MemoLabel>,
    );
    const label = screen.getByTestId('ml');
    expect(label).toHaveAttribute('for', 'b');
    expect(label).toHaveAttribute('title', 'new');
  });
});
