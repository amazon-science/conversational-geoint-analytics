/**
 * Contract for components/ui/button.tsx — Button + buttonVariants
 *
 * - Renders a native <button> by default with its children; clicking fires
 *   onClick; disabled buttons do not fire onClick.
 * - Variant/size/animation props select the corresponding cva classes;
 *   omitting them applies the defaults (variant "default", size "default",
 *   animation "subtle").
 * - A caller-supplied className is merged on top of the variant classes.
 * - asChild renders the child element instead of a <button>, with the
 *   button classes applied to that child.
 * - Forwards refs to the rendered element.
 * - buttonVariants() is exported and computes the same class strings
 *   standalone.
 */

import { createRef } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Button, buttonVariants } from '@/components/ui/button';

describe('Button', () => {
  it('renders a native button with its children', () => {
    render(<Button>Save</Button>);

    const el = screen.getByRole('button', { name: 'Save' });
    expect(el.tagName).toBe('BUTTON');
  });

  it('fires onClick when clicked', async () => {
    const user = userEvent.setup();
    let clicks = 0;
    render(<Button onClick={() => clicks++}>Go</Button>);

    await user.click(screen.getByRole('button', { name: 'Go' }));
    expect(clicks).toBe(1);
  });

  it('does not fire onClick when disabled', async () => {
    const user = userEvent.setup();
    let clicks = 0;
    render(
      <Button disabled onClick={() => clicks++}>
        Nope
      </Button>,
    );

    const el = screen.getByRole('button', { name: 'Nope' });
    expect(el).toBeDisabled();
    await user.click(el);
    expect(clicks).toBe(0);
  });

  it('applies default variant, size and animation classes when unspecified', () => {
    render(<Button>Defaults</Button>);

    const cls = screen.getByRole('button', { name: 'Defaults' }).className;
    expect(cls).toContain('bg-button-default');
    expect(cls).toContain('h-10');
    expect(cls).toContain('active:scale-95');
  });

  it('selects the classes for explicit variant/size/animation', () => {
    render(
      <Button variant="destructive" size="sm" animation="none">
        Delete
      </Button>,
    );

    const cls = screen.getByRole('button', { name: 'Delete' }).className;
    expect(cls).toContain('bg-destructive');
    expect(cls).toContain('h-9');
    expect(cls).not.toContain('bg-button-default');
    expect(cls).not.toContain('active:scale-95');
  });

  it('merges a custom className on top of variant classes', () => {
    render(<Button className="my-extra">Merge</Button>);

    const el = screen.getByRole('button', { name: 'Merge' });
    expect(el).toHaveClass('my-extra');
    expect(el.className).toContain('inline-flex');
  });

  it('asChild renders the child element with button classes instead of a <button>', () => {
    render(
      <Button asChild variant="link">
        <a href="/docs">Docs</a>
      </Button>,
    );

    const link = screen.getByRole('link', { name: 'Docs' });
    expect(link.tagName).toBe('A');
    expect(link).toHaveAttribute('href', '/docs');
    expect(link.className).toContain('text-primary');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('forwards its ref to the button element', () => {
    const ref = createRef<HTMLButtonElement>();
    render(<Button ref={ref}>Reffed</Button>);

    expect(ref.current).toBe(screen.getByRole('button', { name: 'Reffed' }));
  });
});

describe('buttonVariants', () => {
  it('computes default classes standalone', () => {
    const cls = buttonVariants({});
    expect(cls).toContain('bg-button-default');
    expect(cls).toContain('h-10');
  });

  it('honors overrides and custom className', () => {
    const cls = buttonVariants({
      variant: 'ghost',
      size: 'icon',
      className: 'zzz',
    });
    expect(cls).toContain('hover:bg-surface-accent');
    expect(cls).toContain('w-10');
    expect(cls).toContain('zzz');
    expect(cls).not.toContain('bg-button-default');
  });
});
