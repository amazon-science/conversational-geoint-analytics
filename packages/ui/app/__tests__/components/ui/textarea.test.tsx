/**
 * Contract for components/ui/textarea.tsx — Textarea
 *
 * - Renders a native <textarea> element.
 * - Merges a caller-supplied className with the base styling (base styling
 *   always present; the same className input always yields the same merged
 *   result — an internal cache must not change the output).
 * - Forwards refs to the underlying <textarea>.
 * - onChange receives the original change event (target.value reflects what
 *   was typed); onKeyDown receives the original keyboard event (key intact).
 * - Works uncontrolled (no onChange/onKeyDown) without errors.
 * - Passes through arbitrary textarea props (placeholder, disabled, value…).
 * - Memoized: re-rendering with identical value/disabled/className/handlers/
 *   placeholder skips the re-render, so changes to OTHER props (e.g. rows)
 *   alone are intentionally NOT applied; changing a compared prop such as
 *   placeholder does re-render and picks up sibling prop changes.
 */

import { createRef, useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Textarea } from '@/components/ui/textarea';

describe('Textarea', () => {
  it('renders a textarea with pass-through props', () => {
    render(<Textarea placeholder="Type here" disabled />);

    const el = screen.getByPlaceholderText('Type here');
    expect(el.tagName).toBe('TEXTAREA');
    expect(el).toBeDisabled();
  });

  it('merges custom className with base styling', () => {
    render(<Textarea placeholder="p" className="custom-class" />);

    const el = screen.getByPlaceholderText('p');
    expect(el).toHaveClass('custom-class');
    expect(el.className).toContain('min-h-[80px]');
  });

  it('produces identical merged classes for repeated identical className (cache stability)', () => {
    const { unmount } = render(<Textarea placeholder="a" className="dup" />);
    const first = screen.getByPlaceholderText('a').className;
    unmount();

    render(<Textarea placeholder="b" className="dup" />);
    expect(screen.getByPlaceholderText('b').className).toBe(first);
  });

  it('retains base styling when no className is given', () => {
    render(<Textarea placeholder="bare" />);
    expect(screen.getByPlaceholderText('bare').className).toContain(
      'rounded-md',
    );
  });

  it('forwards its ref to the textarea element', () => {
    const ref = createRef<HTMLTextAreaElement>();
    render(<Textarea ref={ref} placeholder="r" />);

    expect(ref.current).toBe(screen.getByPlaceholderText('r'));
  });

  it('invokes onChange with the original event carrying the typed value', async () => {
    const user = userEvent.setup();
    const seen: string[] = [];
    render(
      <Textarea
        placeholder="t"
        onChange={(e) => seen.push(e.target.value)}
      />,
    );

    await user.type(screen.getByPlaceholderText('t'), 'hi');

    expect(seen).toEqual(['h', 'hi']);
    expect(screen.getByPlaceholderText('t')).toHaveValue('hi');
  });

  it('invokes onKeyDown with the original keyboard event', () => {
    const keys: string[] = [];
    render(<Textarea placeholder="k" onKeyDown={(e) => keys.push(e.key)} />);

    const el = screen.getByPlaceholderText('k');
    fireEvent.keyDown(el, { key: 'Enter' });
    fireEvent.keyDown(el, { key: 'a', shiftKey: true });

    expect(keys).toEqual(['Enter', 'a']);
  });

  it('works uncontrolled without onChange or onKeyDown handlers', async () => {
    const user = userEvent.setup();
    render(<Textarea placeholder="free" />);

    const el = screen.getByPlaceholderText('free');
    await user.type(el, 'no handlers');
    fireEvent.keyDown(el, { key: 'Escape' });

    expect(el).toHaveValue('no handlers');
  });

  it('supports controlled usage: value updates flow back into the DOM', async () => {
    const user = userEvent.setup();
    function Controlled() {
      const [value, setValue] = useState('');
      return (
        <Textarea
          placeholder="c"
          value={value}
          onChange={(e) => setValue(e.target.value.toUpperCase())}
        />
      );
    }
    render(<Controlled />);

    await user.type(screen.getByPlaceholderText('c'), 'ab');

    expect(screen.getByPlaceholderText('c')).toHaveValue('AB');
  });

  describe('memoization contract', () => {
    it('skips re-render when only a non-compared prop (rows) changes', () => {
      const { rerender } = render(
        <Textarea placeholder="m" rows={2} />,
      );
      expect(screen.getByPlaceholderText('m')).toHaveAttribute('rows', '2');

      // rows is not part of the memo comparison → change is ignored
      rerender(<Textarea placeholder="m" rows={7} />);
      expect(screen.getByPlaceholderText('m')).toHaveAttribute('rows', '2');
    });

    it('re-renders when a compared prop (placeholder) changes, picking up sibling props', () => {
      const { rerender } = render(<Textarea placeholder="one" rows={2} />);

      rerender(<Textarea placeholder="two" rows={7} />);

      const el = screen.getByPlaceholderText('two');
      expect(el).toHaveAttribute('rows', '7');
    });

    it('re-renders when disabled changes', () => {
      const { rerender } = render(<Textarea placeholder="d" />);
      expect(screen.getByPlaceholderText('d')).toBeEnabled();

      rerender(<Textarea placeholder="d" disabled />);
      expect(screen.getByPlaceholderText('d')).toBeDisabled();
    });

    it('re-renders when className changes', () => {
      const { rerender } = render(<Textarea placeholder="cls" className="x1" />);
      expect(screen.getByPlaceholderText('cls')).toHaveClass('x1');

      rerender(<Textarea placeholder="cls" className="x2" />);
      const el = screen.getByPlaceholderText('cls');
      expect(el).toHaveClass('x2');
      expect(el).not.toHaveClass('x1');
    });
  });
});
