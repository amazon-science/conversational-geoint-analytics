/**
 * Contract for components/ui/detail-header.tsx — DetailHeader, DetailHeaderAction
 *
 * DetailHeader:
 * - Renders a back button (arrow icon) that invokes onBack when clicked.
 * - Renders the title text; children are rendered after the title (actions).
 * - When onTitleChange is provided, double-clicking the title switches to an
 *   inline text input pre-filled with the current title, focused with its
 *   text selected.
 *   - Pressing Enter or blurring saves: onTitleChange(trimmedValue) is called
 *     only when the trimmed value is non-empty AND different from the current
 *     title; editing mode then ends and the title text is shown again.
 *   - Pressing Escape cancels editing without calling onTitleChange.
 *   - Saving an unchanged, whitespace-padded, or empty value exits editing
 *     without calling onTitleChange.
 * - When onTitleChange is absent, double-clicking does nothing (no input).
 * - sticky=true adds sticky positioning classes to the container.
 *
 * DetailHeaderAction:
 * - Renders a button with optional icon and label; clicking invokes onClick.
 * - disabled=true disables the button (onClick not invoked).
 * - variant selects styling: "default" | "accent" | "danger" (default:
 *   "default"); accent uses bg-accent, danger uses text-error styling.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// The shared __mocks__/lucide-react.js (wired via moduleNameMapper) does not
// export ArrowLeft, which DetailHeader renders. Extend the shared mock with
// just that icon; all other exports are unchanged.
jest.mock('lucide-react', () => {
  const actual = jest.requireActual('lucide-react');
  const React = jest.requireActual('react');
  const ArrowLeft = (props: Record<string, unknown>) =>
    React.createElement('svg', {
      'data-testid': 'lucide-arrowleft',
      'aria-label': 'ArrowLeft',
      ...props,
    });
  return { ...actual, ArrowLeft };
});

import {
  DetailHeader,
  DetailHeaderAction,
} from '@/components/ui/detail-header';

describe('DetailHeader', () => {
  it('renders the title and children, and calls onBack when the back button is clicked', async () => {
    const user = userEvent.setup();
    const onBack = jest.fn();

    render(
      <DetailHeader title="My Plan" onBack={onBack}>
        <span data-testid="child-action">extras</span>
      </DetailHeader>,
    );

    expect(screen.getByText('My Plan')).toBeInTheDocument();
    expect(screen.getByTestId('child-action')).toBeInTheDocument();

    await user.click(screen.getByRole('button'));
    expect(onBack).toHaveBeenCalledTimes(1);
    // still showing the title, not an input
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('does not enter edit mode on double-click when onTitleChange is absent', async () => {
    const user = userEvent.setup();
    render(<DetailHeader title="Read Only" onBack={jest.fn()} />);

    await user.dblClick(screen.getByText('Read Only'));

    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByText('Read Only')).toBeInTheDocument();
  });

  it('enters edit mode on double-click with the current title pre-filled, focused and selected', async () => {
    const user = userEvent.setup();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={jest.fn()}
      />,
    );

    await user.dblClick(screen.getByText('Original'));

    const input = screen.getByRole('textbox') as HTMLInputElement;
    expect(input.value).toBe('Original');
    expect(input).toHaveFocus();
    // text is selected so typing replaces it
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe('Original'.length);
    // the span is replaced by the input
    expect(screen.queryByText('Original')).toBeNull();
  });

  it('gives the inline title editor an accessible name', async () => {
    const user = userEvent.setup();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={jest.fn()}
      />,
    );

    await user.dblClick(screen.getByText('Original'));

    expect(screen.getByRole('textbox', { name: 'Title' })).toBeInTheDocument();
  });

  it('saves a new trimmed title on Enter and exits edit mode', async () => {
    const user = userEvent.setup();
    const onTitleChange = jest.fn();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={onTitleChange}
      />,
    );

    await user.dblClick(screen.getByText('Original'));
    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, '  New Name  {Enter}');

    expect(onTitleChange).toHaveBeenCalledTimes(1);
    expect(onTitleChange).toHaveBeenCalledWith('New Name');
    expect(screen.queryByRole('textbox')).toBeNull();
    // title prop unchanged, so the original title text is shown again
    expect(screen.getByText('Original')).toBeInTheDocument();
  });

  it('saves on blur', async () => {
    const user = userEvent.setup();
    const onTitleChange = jest.fn();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={onTitleChange}
      />,
    );

    await user.dblClick(screen.getByText('Original'));
    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, 'Blurred Name');
    await user.tab(); // blur the input

    expect(onTitleChange).toHaveBeenCalledWith('Blurred Name');
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('does not call onTitleChange when the value is unchanged or only whitespace-padded', async () => {
    const user = userEvent.setup();
    const onTitleChange = jest.fn();
    render(
      <DetailHeader
        title="Same"
        onBack={jest.fn()}
        onTitleChange={onTitleChange}
      />,
    );

    // unchanged
    await user.dblClick(screen.getByText('Same'));
    await user.keyboard('{Enter}');
    expect(onTitleChange).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).toBeNull();

    // whitespace-padded same value
    await user.dblClick(screen.getByText('Same'));
    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, '   Same   {Enter}');
    expect(onTitleChange).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('does not call onTitleChange when the value is emptied', async () => {
    const user = userEvent.setup();
    const onTitleChange = jest.fn();
    render(
      <DetailHeader
        title="Keep Me"
        onBack={jest.fn()}
        onTitleChange={onTitleChange}
      />,
    );

    await user.dblClick(screen.getByText('Keep Me'));
    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.keyboard('{Enter}');

    expect(onTitleChange).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByText('Keep Me')).toBeInTheDocument();
  });

  it('cancels editing on Escape without saving', async () => {
    const user = userEvent.setup();
    const onTitleChange = jest.fn();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={onTitleChange}
      />,
    );

    await user.dblClick(screen.getByText('Original'));
    const input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, 'Discarded');
    await user.keyboard('{Escape}');

    expect(onTitleChange).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByText('Original')).toBeInTheDocument();
  });

  it('re-entering edit mode after cancel starts from the current title, not the discarded draft', async () => {
    const user = userEvent.setup();
    render(
      <DetailHeader
        title="Original"
        onBack={jest.fn()}
        onTitleChange={jest.fn()}
      />,
    );

    await user.dblClick(screen.getByText('Original'));
    let input = screen.getByRole('textbox');
    await user.clear(input);
    await user.type(input, 'Draft');
    await user.keyboard('{Escape}');

    await user.dblClick(screen.getByText('Original'));
    input = screen.getByRole('textbox');
    expect(input).toHaveValue('Original');
  });

  it('applies sticky positioning classes only when sticky is true', () => {
    const { container, rerender } = render(
      <DetailHeader title="T" onBack={jest.fn()} />,
    );
    expect(container.firstElementChild!.className).not.toContain('sticky');

    rerender(<DetailHeader title="T" onBack={jest.fn()} sticky />);
    expect(container.firstElementChild!.className).toContain('sticky');
  });
});

describe('DetailHeaderAction', () => {
  it('renders the label and invokes onClick when clicked', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    render(<DetailHeaderAction label="Export" onClick={onClick} />);

    const button = screen.getByRole('button', { name: 'Export' });
    await user.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(onClick.mock.calls[0][0]).toMatchObject({ type: 'click' });
  });

  it('renders an icon component when provided', () => {
    const Icon = ({ className }: { className?: string }) => (
      <svg data-testid="my-icon" className={className} />
    );
    render(<DetailHeaderAction icon={Icon} label="With Icon" onClick={jest.fn()} />);

    expect(screen.getByTestId('my-icon')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'With Icon' }),
    ).toContainElement(screen.getByTestId('my-icon'));
  });

  it('does not invoke onClick when disabled', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    render(<DetailHeaderAction label="Nope" onClick={onClick} disabled />);

    const button = screen.getByRole('button', { name: 'Nope' });
    expect(button).toBeDisabled();
    await user.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it.each([
    ['accent', 'bg-accent'],
    ['danger', 'text-error'],
  ] as const)('applies %s variant styling', (variant, expectedClass) => {
    render(
      <DetailHeaderAction label="Styled" onClick={jest.fn()} variant={variant} />,
    );
    expect(
      screen.getByRole('button', { name: 'Styled' }).className,
    ).toContain(expectedClass);
  });

  it('defaults to the default variant styling', () => {
    render(<DetailHeaderAction label="Plain" onClick={jest.fn()} />);
    const cls = screen.getByRole('button', { name: 'Plain' }).className;
    expect(cls).toContain('text-content-secondary');
    expect(cls).not.toContain('bg-accent');
    expect(cls).not.toContain('text-error');
  });
});
