import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { MAIN_CONTENT_ID, SkipLink } from '@/components/accessibility/skip-link';
import { expectNoA11yViolations } from '../../helpers/a11y';

describe('SkipLink', () => {
  it('links to the main content landmark', () => {
    render(<SkipLink />);
    expect(
      screen.getByRole('link', { name: /skip to main content/i }),
    ).toHaveAttribute('href', `#${MAIN_CONTENT_ID}`);
  });

  it('has no axe violations alongside a focusable main landmark', async () => {
    const { container } = render(
      <>
        <SkipLink />
        <main id={MAIN_CONTENT_ID} tabIndex={-1}>
          content
        </main>
      </>,
    );
    await expectNoA11yViolations(container);
  });
});
