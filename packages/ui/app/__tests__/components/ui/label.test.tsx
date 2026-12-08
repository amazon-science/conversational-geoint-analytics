/**
 * Contract (from exports/types/call sites):
 * - `Label` renders a native <label> element (via Radix Label.Root) with its
 *   children as the accessible text.
 * - All standard label props are forwarded — in particular `htmlFor`
 *   associates the label with a form control so the control is labelled by
 *   the text and activates on label click.
 * - A caller-supplied className is merged with the base variant classes
 *   (both end up on the element).
 * - A forwarded ref points at the underlying <label> element.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { Label } from '@/components/ui/label';

describe('Label', () => {
  it('renders a <label> element with its text content', () => {
    render(<Label>Workspace name</Label>);

    const label = screen.getByText('Workspace name');
    expect(label.tagName).toBe('LABEL');
  });

  it('associates with a control via htmlFor so the input is labelled', () => {
    render(
      <div>
        <Label htmlFor="ws-name">Workspace name</Label>
        <input id="ws-name" />
      </div>,
    );

    // The input is findable by its accessible name only if htmlFor was
    // forwarded to the rendered <label>.
    const input = screen.getByLabelText('Workspace name');
    expect(input).toHaveAttribute('id', 'ws-name');
  });

  it('activates the associated control when clicked', () => {
    render(
      <div>
        <Label htmlFor="agree">Agree</Label>
        <input id="agree" type="checkbox" />
      </div>,
    );

    fireEvent.click(screen.getByText('Agree'));
    expect(
      (screen.getByLabelText('Agree') as HTMLInputElement).checked,
    ).toBe(true);
  });

  it('merges a caller-supplied className with the base classes', () => {
    render(<Label className="custom-label-class">Field</Label>);

    const label = screen.getByText('Field');
    expect(label).toHaveClass('custom-label-class');
    // base variant classes must not be dropped when a custom class is given
    expect(label).toHaveClass('text-sm');
  });

  it('forwards the ref to the underlying label element', () => {
    const ref = React.createRef<HTMLLabelElement>();
    render(<Label ref={ref}>Ref target</Label>);

    expect(ref.current).toBe(screen.getByText('Ref target'));
  });
});
