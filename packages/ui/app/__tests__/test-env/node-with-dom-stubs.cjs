/**
 * A node test environment for server-context suites (no `window`), with just
 * enough DOM globals stubbed for the shared jest.setup.js to load — it
 * unconditionally subclasses MouseEvent and patches HTMLElement.prototype,
 * both of which exist in jsdom but not in plain node.
 *
 * Use via a test-file docblock:
 *   @jest-environment ./__tests__/test-env/node-with-dom-stubs.cjs
 *
 * The .cjs extension is deliberate: this package is `"type": "module"`, so a
 * .js file would be loaded as ESM and the CommonJS require() below would throw
 * "require is not defined in ES module scope". .cjs forces CommonJS.
 */

'use strict';

const { TestEnvironment: NodeEnvironment } = require('jest-environment-node');

class NodeWithDomStubsEnvironment extends NodeEnvironment {
  async setup() {
    await super.setup();

    if (typeof this.global.MouseEvent === 'undefined') {
      this.global.MouseEvent = class MouseEvent {
        constructor(type, props = {}) {
          this.type = type;
          Object.assign(this, props);
        }
      };
    }

    if (typeof this.global.HTMLElement === 'undefined') {
      this.global.HTMLElement = class HTMLElement {};
    }
  }
}

module.exports = NodeWithDomStubsEnvironment;
