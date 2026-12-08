/**
 * Contract for components/ui/input.tsx — Input
 *
 * - Renders a native <input> element; the `type` prop is applied to it.
 * - Merges a caller-supplied className with the base styling (base styling
 *   is always present).
 * - Forwards refs to the underlying <input>.
 * - Passes through arbitrary input props (placeholder, disabled, value,
 *   onChange, aria-*).
 * - Works controlled and uncontrolled: typing updates the value and fires
 *   onChange with the typed text on event.target.value.
 */

import { createRef, useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Input } from '@/components/ui/input';

describe('Input', () => {
  it('renders a native input with the given type and pass-through props', () => {
    render(<Input type="password" placeholder="Secret" disabled />);

    const el = screen.getByPlaceholderText('Secret');
    expect(el.tagName).toBe('INPUT');
    expect(el).toHaveAttribute('type', 'password');
    expect(el).toBeDisabled();
  });

  it('merges custom className with base styling', () => {
    render(<Input placeholder="p" className="custom-class" />);

    const el = screen.getByPlaceholderText('p');
    expect(el).toHaveClass('custom-class');
    expect(el.className).toContain('h-10');
  });

  it('retains base styling when no className is given', () => {
    render(<Input placeholder="bare" />);
    expect(screen.getByPlaceholderText('bare').className).toContain(
      'rounded-md',
    );
  });

  it('forwards its ref to the input element', () => {
    const ref = createRef<HTMLInputElement>();
    render(<Input ref={ref} placeholder="reffed" />);

    expect(ref.current).toBe(screen.getByPlaceholderText('reffed'));
  });

  it('accepts typing when uncontrolled', async () => {
    const user = userEvent.setup();
    render(<Input placeholder="free" />);

    const el = screen.getByPlaceholderText('free');
    await user.type(el, 'hello');

    expect(el).toHaveValue('hello');
  });

  it('reports typed text through onChange and works controlled', async () => {
    const user = userEvent.setup();
    const seen: string[] = [];

    function Controlled() {
      const [value, setValue] = useState('');
      return (
        <Input
          placeholder="ctl"
          value={value}
          onChange={(e) => {
            seen.push(e.target.value);
            setValue(e.target.value);
          }}
        />
      );
    }

    render(<Controlled />);
    const el = screen.getByPlaceholderText('ctl');
    await user.type(el, 'ab');

    expect(el).toHaveValue('ab');
    expect(seen).toEqual(['a', 'ab']);
  });
});
