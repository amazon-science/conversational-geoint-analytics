/**
 * jsdom shims required for @xyflow/react (React Flow) to fully render
 * nodes and edges in unit tests, per the React Flow testing guide.
 *
 * Import this module at the top of any test file that renders a flow.
 */

// dagre (and React Flow internals) use structuredClone, which some jsdom
// environments do not provide.
if (typeof globalThis.structuredClone !== "function") {
  globalThis.structuredClone = (v: unknown) => JSON.parse(JSON.stringify(v));
}

// React Flow measures nodes via ResizeObserver; the default jest.setup.js
// mock never invokes the callback, so nodes stay unmeasured and edges never
// render. This version fires immediately on observe.
class MockResizeObserver {
  callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(target: Element) {
    // @xyflow/react >=12.11 reads dimensions off the entry (contentRect /
    // borderBoxSize) instead of re-measuring the target, so the entry must
    // carry them.
    const el = target as HTMLElement;
    const width = el.offsetWidth ?? 0;
    const height = el.offsetHeight ?? 0;
    this.callback(
      [
        {
          target,
          contentRect: { x: 0, y: 0, width, height, top: 0, right: width, bottom: height, left: 0 },
          borderBoxSize: [{ inlineSize: width, blockSize: height }],
          contentBoxSize: [{ inlineSize: width, blockSize: height }],
          devicePixelContentBoxSize: [{ inlineSize: width, blockSize: height }],
        } as unknown as ResizeObserverEntry,
      ],
      this as unknown as ResizeObserver,
    );
  }
  unobserve() {}
  disconnect() {}
}
(globalThis as Record<string, unknown>).ResizeObserver = MockResizeObserver;

// Used by React Flow to read the current zoom level from CSS transforms.
class MockDOMMatrixReadOnly {
  m22: number;
  constructor(transform?: string) {
    const scale = transform?.match(/scale\(([1-9.]+)\)/)?.[1];
    this.m22 = scale !== undefined ? +scale : 1;
  }
}
(globalThis as Record<string, unknown>).DOMMatrixReadOnly =
  MockDOMMatrixReadOnly;

// jsdom reports 0 for offsetWidth/offsetHeight; give nodes real dimensions.
Object.defineProperties(HTMLElement.prototype, {
  offsetHeight: {
    configurable: true,
    get() {
      return parseFloat((this as HTMLElement).style.height) || 60;
    },
  },
  offsetWidth: {
    configurable: true,
    get() {
      return parseFloat((this as HTMLElement).style.width) || 180;
    },
  },
});

(SVGElement.prototype as unknown as Record<string, unknown>).getBBox = () => ({
  x: 0,
  y: 0,
  width: 0,
  height: 0,
});

export {};
