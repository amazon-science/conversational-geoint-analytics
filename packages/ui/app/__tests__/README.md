# Event Timeline Testing Documentation

## Overview

This directory contains tests for the event timeline system components. The tests cover the core functionality, event registry, renderers, and UI components.

## Test Structure

### Helpers

- `__tests__/helpers/eventHelpers.ts` - Helper functions to generate sample events of different types for testing

### Core Tests

- `__tests__/lib/store/message/event-timeline-core.test.ts` - Tests for the core timeline functions

### Component Tests

- `__tests__/components/chat/event-registry.test.tsx` - Tests for the event registry system
- `__tests__/components/chat/event-renderers/status-event-renderer.test.tsx` - Tests for the status event renderer component
- `__tests__/components/chat/event-timeline-stub.test.tsx` - Simple stub test for the event timeline component

## Running Tests

```bash
# Run all tests
npm test

# Run specific tests
npm test -- __tests__/components/chat/event-registry.test.tsx

# Run tests with specific filename pattern
npm test -- --testPathPatterns=event-registry

# Run tests in watch mode
npm run test:watch
```

## Test Approach

1. **Core Functions Testing**
   - Unit tests for state management functions
   - Mock Zustand store for isolation
   - Test edge cases (empty timelines, missing events)

2. **Component Testing**
   - Verify proper rendering based on props
   - Test user interactions (expand/collapse)
   - Validate filtering mechanisms

3. **Event Registry Testing**
   - Test registration and retrieval of renderers
   - Verify fallbacks to default renderers
   - Test context provider integration

## Known Issues

- The `event-timeline.test.tsx` has ESM compatibility issues with certain dependencies
  - A stub test is provided in its place
  - Use `--testPathIgnorePatterns=event-timeline.test.tsx` to exclude it

## Future Improvements

- Add more integration tests with actual store
- Test interactions between components
- Add snapshot tests for consistent rendering
- Mock SSE events for end-to-end testing
