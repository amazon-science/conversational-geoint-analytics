/**
 * axe-core accessibility assertion for jest/jsdom component tests.
 *
 *   const { container } = render(<Thing />);
 *   await expectNoA11yViolations(container);
 *
 * jsdom has no layout engine, so axe's `color-contrast` rule cannot run and is
 * disabled; check contrast in the browser (Playwright) instead.
 */
import { configureAxe, toHaveNoViolations } from 'jest-axe';

expect.extend(toHaveNoViolations);

const axe = configureAxe({
  rules: {
    'color-contrast': { enabled: false },
    // Component fixtures are rendered in isolation, not as whole pages.
    region: { enabled: false },
    'landmark-one-main': { enabled: false },
    'page-has-heading-one': { enabled: false },
  },
});

export async function expectNoA11yViolations(
  container: Element,
): Promise<void> {
  expect(await axe(container)).toHaveNoViolations();
}
