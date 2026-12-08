/**
 * Contract for components/ui/animated-title.tsx — <AnimatedTitle />:
 *
 * - Renders `title` inside a <span> that receives `className`.
 * - On first render (no title change) it shows the full title with NO
 *   animated cursor ("|").
 * - When the `title` prop changes, it runs a typewriter animation (via
 *   useTypewriter): the old title is deleted character-by-character at
 *   `deletionSpeed` ms/char, then after `pauseBetween` ms the new title is
 *   typed at `typingSpeed` ms/char.
 * - While animating, a pulsing "|" cursor is rendered after the text; when
 *   the animation completes the cursor disappears and the full new title is
 *   shown.
 * - `onAnimationComplete` fires exactly once, when the new title is fully
 *   typed.
 * - Default speeds: deletionSpeed 50, typingSpeed 80, pauseBetween 200.
 */

import { act, render, screen } from '@testing-library/react';

import { AnimatedTitle } from '@/components/ui/animated-title';

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('AnimatedTitle', () => {
  it('renders the initial title without a cursor', () => {
    render(<AnimatedTitle title="Hello" className="title-cls" />);

    const text = screen.getByText('Hello');
    expect(text).toBeInTheDocument();
    expect(text).toHaveClass('title-cls');
    expect(screen.queryByText('|')).not.toBeInTheDocument();
  });

  it('deletes the old title character-by-character when title changes', () => {
    const { rerender, container } = render(
      <AnimatedTitle title="ab" deletionSpeed={10} typingSpeed={10} pauseBetween={10} />,
    );

    rerender(
      <AnimatedTitle title="xyz" deletionSpeed={10} typingSpeed={10} pauseBetween={10} />,
    );

    // Deletion of the last char happens synchronously on the title change.
    expect(container.textContent).toBe('a|');

    act(() => {
      jest.advanceTimersByTime(10);
    });
    expect(container.textContent).toBe('|'); // fully deleted, cursor remains
  });

  it('shows the pulsing cursor while animating and removes it when done', () => {
    const { rerender, container } = render(
      <AnimatedTitle title="ab" deletionSpeed={5} typingSpeed={5} pauseBetween={5} />,
    );

    rerender(
      <AnimatedTitle title="cd" deletionSpeed={5} typingSpeed={5} pauseBetween={5} />,
    );

    expect(screen.getByText('|')).toBeInTheDocument();

    act(() => {
      jest.runAllTimers();
    });

    expect(container.textContent).toBe('cd');
    expect(screen.queryByText('|')).not.toBeInTheDocument();
  });

  it('types the new title character-by-character after the pause', () => {
    const { rerender, container } = render(
      <AnimatedTitle title="a" deletionSpeed={10} typingSpeed={20} pauseBetween={30} />,
    );

    rerender(
      <AnimatedTitle title="new" deletionSpeed={10} typingSpeed={20} pauseBetween={30} />,
    );

    // "a" deleted synchronously; next timer (10ms) triggers charIndex<0 branch
    act(() => {
      jest.advanceTimersByTime(10);
    });
    expect(container.textContent).toBe('|');

    // pauseBetween elapses -> first char typed
    act(() => {
      jest.advanceTimersByTime(30);
    });
    expect(container.textContent).toBe('n|');

    act(() => {
      jest.advanceTimersByTime(20);
    });
    expect(container.textContent).toBe('ne|');

    act(() => {
      jest.advanceTimersByTime(20);
    });
    // 'new' fully typed; the completing tick both adds 'w' and, one tick
    // later, ends the animation.
    expect(container.textContent?.startsWith('new')).toBe(true);

    act(() => {
      jest.advanceTimersByTime(20);
    });
    expect(container.textContent).toBe('new');
  });

  it('calls onAnimationComplete exactly once when typing finishes', () => {
    let completions = 0;
    const props = {
      deletionSpeed: 5,
      typingSpeed: 5,
      pauseBetween: 5,
      onAnimationComplete: () => {
        completions += 1;
      },
    };
    const { rerender, container } = render(
      <AnimatedTitle title="one" {...props} />,
    );

    expect(completions).toBe(0);

    rerender(<AnimatedTitle title="two" {...props} />);
    expect(completions).toBe(0); // not yet — still animating

    act(() => {
      jest.runAllTimers();
    });

    expect(completions).toBe(1);
    expect(container.textContent).toBe('two');

    // No further timers fire spurious completions
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(completions).toBe(1);
  });
});
