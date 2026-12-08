// Mock for @radix-ui/react-slot
const React = require('react');

const Slot = React.forwardRef(({ children, ...props }, ref) => {
  // Slot is a special component that merges props with its immediate child
  // For testing purposes, we'll just render the child with the merged props
  if (React.isValidElement(children)) {
    return React.cloneElement(children, {
      ...props,
      ...children.props,
      ref,
    });
  }
  // Fallback if children is not a valid element
  return React.createElement('span', { ref, ...props }, children);
});
Slot.displayName = 'Slot';

// Mock createSlot function used internally by Radix primitives
const createSlot = (name) => {
  const SlotComponent = React.forwardRef((props, ref) => {
    return React.createElement('div', { ref, ...props, 'data-slot': name });
  });
  SlotComponent.displayName = `Slot(${name})`;
  return SlotComponent;
};

// Mock createSlottable factory, imported at module load by newer Radix
// primitives (e.g. @radix-ui/react-scroll-area >= 1.4). Mirrors the real
// implementation: with a `child` prop, `children` is a render function.
const createSlottable = (name) => {
  const SlottableComponent = (props) =>
    'child' in props ? props.children(props.child) : props.children;
  SlottableComponent.displayName = `${name}.Slottable`;
  SlottableComponent.__radixId = Symbol.for('radix.slottable');
  return SlottableComponent;
};

module.exports.Slot = Slot;
module.exports.createSlot = createSlot;
module.exports.createSlottable = createSlottable;
module.exports.Slottable = ({ children }) => children;
