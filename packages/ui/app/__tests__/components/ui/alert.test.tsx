/**
 * Contract for components/ui/alert.tsx — Alert, AlertTitle, AlertDescription
 *
 * - Alert renders a div with role="alert" containing its children.
 * - Alert supports a `variant` prop ("default" | "destructive"); the
 *   destructive variant applies destructive styling tokens that the default
 *   variant does not. Omitting variant behaves like "default".
 * - All three components merge a caller-supplied className with their base
 *   styling and forward refs to the underlying DOM element.
 * - Arbitrary HTML attributes (e.g. data-*, id) pass through to the DOM node.
 * - AlertTitle renders a plain div (not a heading, so it never breaks the
 *   page's heading order); AlertDescription renders a div wrapping its
 *   children.
 */

import { createRef } from 'react';
import { render, screen } from '@testing-library/react';
import { Alert, AlertTitle, AlertDescription } from '@/components/ui/alert';

describe('Alert', () => {
  it('renders children inside an element with role="alert"', () => {
    render(<Alert>Something happened</Alert>);

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Something happened');
  });

  it('applies destructive styling only for the destructive variant', () => {
    const { rerender } = render(<Alert>msg</Alert>);
    expect(screen.getByRole('alert').className).not.toContain('destructive');

    rerender(<Alert variant="destructive">msg</Alert>);
    expect(screen.getByRole('alert').className).toContain('text-destructive');
  });

  it('treats an explicit default variant like the implicit default', () => {
    const { rerender } = render(<Alert variant="default">msg</Alert>);
    const explicitClasses = screen.getByRole('alert').className;

    rerender(<Alert>msg</Alert>);
    expect(screen.getByRole('alert').className).toBe(explicitClasses);
  });

  it('merges a custom className and passes through HTML attributes', () => {
    render(
      <Alert className="my-custom" data-testid="alrt" id="alert-1">
        msg
      </Alert>,
    );

    const alert = screen.getByTestId('alrt');
    expect(alert).toHaveClass('my-custom');
    expect(alert).toHaveAttribute('id', 'alert-1');
    // base styling is retained alongside the custom class
    expect(alert.className).toContain('rounded-lg');
  });

  it('forwards its ref to the underlying div', () => {
    const ref = createRef<HTMLDivElement>();
    render(<Alert ref={ref}>msg</Alert>);

    expect(ref.current).toBeInstanceOf(HTMLDivElement);
    expect(ref.current).toBe(screen.getByRole('alert'));
  });
});

describe('AlertTitle', () => {
  it('renders its children as a plain element, not a heading', () => {
    render(<AlertTitle>Warning</AlertTitle>);

    expect(screen.getByText('Warning').tagName).toBe('DIV');
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });

  it('merges custom className and forwards its ref', () => {
    const ref = createRef<HTMLDivElement>();
    render(
      <AlertTitle ref={ref} className="title-extra">
        T
      </AlertTitle>,
    );

    expect(ref.current).toBe(screen.getByText('T'));
    expect(ref.current).toHaveClass('title-extra');
    expect(ref.current!.className).toContain('font-medium');
  });
});

describe('AlertDescription', () => {
  it('renders its children and forwards refs and attributes', () => {
    const ref = createRef<HTMLDivElement>();
    render(
      <AlertDescription ref={ref} className="desc-extra" data-testid="desc">
        Details here
      </AlertDescription>,
    );

    const desc = screen.getByTestId('desc');
    expect(desc).toHaveTextContent('Details here');
    expect(desc.tagName).toBe('DIV');
    expect(ref.current).toBe(desc);
    expect(desc).toHaveClass('desc-extra');
    expect(desc.className).toContain('text-sm');
  });
});

describe('composed Alert', () => {
  it('renders title and description together inside the alert', () => {
    render(
      <Alert variant="destructive">
        <AlertTitle>Failed</AlertTitle>
        <AlertDescription>The request could not complete.</AlertDescription>
      </Alert>,
    );

    const alert = screen.getByRole('alert');
    expect(alert).toContainElement(
      screen.getByText('Failed'),
    );
    expect(alert).toHaveTextContent('The request could not complete.');
  });
});
