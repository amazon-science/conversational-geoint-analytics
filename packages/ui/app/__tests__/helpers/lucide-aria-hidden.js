/**
 * Faithful lucide-react stand-in for accessibility tests.
 *
 * The repo-wide mock (__mocks__/lucide-react.js) gives every icon an
 * `aria-label`, so an icon-only button looks named in tests even though the
 * real library renders icons `aria-hidden="true"`. That would hide exactly the
 * "button has no accessible name" bug axe is meant to catch. Use in a11y tests:
 *
 *   jest.mock('lucide-react', () => require('../../helpers/lucide-aria-hidden'));
 */
const React = require('react');

const icons = new Map();
function iconFor(name) {
  if (!icons.has(name)) {
    const Icon = React.forwardRef((props, ref) =>
      React.createElement('svg', { ref, 'aria-hidden': 'true', ...props }),
    );
    Icon.displayName = `Lucide${name}`;
    icons.set(name, Icon);
  }
  return icons.get(name);
}

module.exports = new Proxy(
  { __esModule: true },
  {
    get(target, prop) {
      if (prop in target || typeof prop === 'symbol') return target[prop];
      return iconFor(String(prop));
    },
  },
);
