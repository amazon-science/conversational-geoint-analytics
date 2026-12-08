// Add TextEncoder/TextDecoder polyfill for Node.js environment
const { TextEncoder, TextDecoder } = require('util');
global.TextEncoder = TextEncoder;
global.TextDecoder = TextDecoder;

// Mock ResizeObserver for components that use ScrollArea
global.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// structuredClone polyfill — a standard global JSDOM does not implement. dagre
// (the script-flow diagram's layout) calls it, so without this the graph render
// throws ReferenceError under jest.
if (typeof global.structuredClone !== 'function') {
  global.structuredClone = (value) =>
    value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

// Mock PointerEvent for Radix UI components
// Radix UI uses PointerEvent which is not available in JSDOM
class MockPointerEvent extends MouseEvent {
  constructor(type, props) {
    super(type, props);
    this.pointerId = props?.pointerId || 0;
    this.width = props?.width || 0;
    this.height = props?.height || 0;
    this.pressure = props?.pressure || 0;
    this.tangentialPressure = props?.tangentialPressure || 0;
    this.tiltX = props?.tiltX || 0;
    this.tiltY = props?.tiltY || 0;
    this.twist = props?.twist || 0;
    this.pointerType = props?.pointerType || 'mouse';
    this.isPrimary = props?.isPrimary || false;
  }
}
global.PointerEvent = MockPointerEvent;

// Mock HTMLElement methods used by Radix UI
global.HTMLElement.prototype.scrollIntoView = jest.fn();
global.HTMLElement.prototype.hasPointerCapture = jest.fn();
global.HTMLElement.prototype.releasePointerCapture = jest.fn();
global.HTMLElement.prototype.setPointerCapture = jest.fn();

// Learn more: https://github.com/testing-library/jest-dom
import '@testing-library/jest-dom';
