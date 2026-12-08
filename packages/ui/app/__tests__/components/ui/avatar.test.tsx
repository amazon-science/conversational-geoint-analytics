/**
 * Contract for Avatar/AvatarImage/AvatarFallback (components/ui/avatar.tsx):
 * - Thin wrappers around Radix Avatar that (a) apply the design-system base
 *   classes, (b) merge caller classNames on top, (c) pass all other props
 *   through to the primitive, and (d) forward refs to the underlying DOM
 *   element.
 * - Radix semantics preserved: in an environment where the image never loads
 *   (jsdom), AvatarImage renders nothing and AvatarFallback content is shown.
 */

import { createRef } from 'react';
import { render, screen } from '@testing-library/react';
import { Avatar, AvatarImage, AvatarFallback } from '@/components/ui/avatar';

describe('Avatar', () => {
  it('shows the fallback content when the image cannot load', () => {
    render(
      <Avatar data-testid="avatar">
        <AvatarImage src="/nonexistent.png" alt="User avatar" />
        <AvatarFallback>DB</AvatarFallback>
      </Avatar>,
    );
    // jsdom never fires image load -> Radix hides the image, shows fallback
    expect(screen.getByText('DB')).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('passes arbitrary props through to the root element', () => {
    render(
      <Avatar data-testid="avatar" aria-label="Profile">
        <AvatarFallback>X</AvatarFallback>
      </Avatar>,
    );
    expect(screen.getByTestId('avatar')).toHaveAttribute(
      'aria-label',
      'Profile',
    );
  });

  it('merges caller className with the base classes on the root', () => {
    render(<Avatar data-testid="avatar" className="custom-root" />);
    const root = screen.getByTestId('avatar');
    expect(root).toHaveClass('custom-root');
    expect(root).toHaveClass('rounded-full'); // base style retained
  });

  it('merges caller className with the base classes on the fallback', () => {
    render(
      <Avatar>
        <AvatarFallback className="custom-fb" data-testid="fb">
          Y
        </AvatarFallback>
      </Avatar>,
    );
    const fb = screen.getByTestId('fb');
    expect(fb).toHaveClass('custom-fb');
    expect(fb).toHaveClass('items-center');
  });

  it('forwards refs to the underlying DOM nodes', () => {
    const rootRef = createRef<HTMLSpanElement>();
    const fbRef = createRef<HTMLSpanElement>();
    render(
      <Avatar ref={rootRef}>
        <AvatarFallback ref={fbRef}>
          Z
        </AvatarFallback>
      </Avatar>,
    );
    expect(rootRef.current).toBeInstanceOf(HTMLElement);
    expect(fbRef.current).toBeInstanceOf(HTMLElement);
    expect(fbRef.current).toHaveTextContent('Z');
  });

  it('AvatarImage accepts className and props without crashing when unloaded', () => {
    // Executes the AvatarImage wrapper; radix renders nothing until load
    const { container } = render(
      <Avatar>
        <AvatarImage
          className="custom-img"
          src="/a.png"
          alt="a"
          data-testid="img"
        />
      </Avatar>,
    );
    expect(container.querySelector('[data-testid="img"]')).toBeNull();
  });
});
