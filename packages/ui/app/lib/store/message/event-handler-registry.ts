/**
 * Event Handler Auto-Discovery Registry
 *
 * This module automatically discovers and registers event handlers from message-handlers.ts
 * based on naming conventions.
 *
 * Naming Convention:
 * - Handler functions must follow the pattern: onXxxEvent
 * - Event types are snake_case (e.g., 'content', 'tool_call', 'response_start')
 * - Handler names are derived by converting snake_case to PascalCase:
 *   - 'content' → onContentEvent
 *   - 'tool_call' → onToolCallEvent
 *   - 'response_start' → onResponseStartEvent
 *
 * This eliminates the need for manual switch statements and registration.
 */

import { MessageState } from '@/lib/store/message/message-types';
import { StreamingEvent } from '@/lib/services/streaming-types';
import * as messageHandlers from './message-handlers';

export type EventHandler = (
  get: () => MessageState,
  set: (
    state:
      | Partial<MessageState>
      | ((state: MessageState) => Partial<MessageState>),
  ) => void,
  event: StreamingEvent,
) => void;

const handlerRegistry = new Map<string, EventHandler>();

let initialized = false;

/**
 * Convert snake_case event type to PascalCase handler name
 * Examples:
 * - 'content' → 'Content'
 * - 'tool_call' → 'ToolCall'
 * - 'response_start' → 'ResponseStart'
 */
function eventTypeToPascalCase(eventType: string): string {
  return eventType
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join('');
}

/**
 * Convert event type to handler function name
 * Examples:
 * - 'content' → 'onContentEvent'
 * - 'tool_call' → 'onToolCallEvent'
 * - 'response_start' → 'onResponseStartEvent'
 */
function eventTypeToHandlerName(eventType: string): string {
  return `on${eventTypeToPascalCase(eventType)}Event`;
}

/**
 * Auto-discover and register all event handlers from message-handlers.ts
 *
 * This function scans the message-handlers module for functions matching
 * the naming pattern onXxxEvent and registers them in the handler registry.
 */
export function initializeHandlerRegistry(): void {
  if (initialized) {
    console.debug('Handler registry already initialized, skipping');
    return;
  }

  console.debug('Initializing event handler registry...');

  const exports = messageHandlers as any;

  const discoveredHandlers: string[] = [];

  // Scan for handler functions matching the pattern onXxxEvent
  Object.keys(exports).forEach((exportName) => {
    const exportValue = exports[exportName];

    if (
      typeof exportValue === 'function' &&
      exportName.startsWith('on') &&
      exportName.endsWith('Event')
    ) {
      // onContentEvent → Content → content
      // onToolCallEvent → ToolCall → tool_call
      const eventTypePascal = exportName.slice(2, -5); // Remove 'on' prefix and 'Event' suffix

      // Convert PascalCase to snake_case
      const eventType = eventTypePascal
        .replace(/([A-Z])/g, '_$1')
        .toLowerCase()
        .slice(1); // Remove leading underscore

      handlerRegistry.set(eventType, exportValue as EventHandler);
      discoveredHandlers.push(`${eventType} → ${exportName}`);

      console.debug(`Registered handler: ${eventType} → ${exportName}`);
    }
  });

  initialized = true;

  console.log(
    `Handler registry initialized with ${handlerRegistry.size} handlers:`,
    discoveredHandlers,
  );
}

export function getEventHandler(eventType: string): EventHandler | null {
  if (!initialized) {
    initializeHandlerRegistry();
  }

  const handler = handlerRegistry.get(eventType);

  if (!handler) {
    console.warn(`No handler registered for event type: ${eventType}`);
    return null;
  }

  return handler;
}

export function hasEventHandler(eventType: string): boolean {
  if (!initialized) {
    initializeHandlerRegistry();
  }

  return handlerRegistry.has(eventType);
}

export function getAllHandlerTypes(): string[] {
  if (!initialized) {
    initializeHandlerRegistry();
  }

  return Array.from(handlerRegistry.keys()).sort();
}

export function getExpectedHandlerName(eventType: string): string {
  return eventTypeToHandlerName(eventType);
}

/**
 * Reset the handler registry — test-only.
 */
export function resetHandlerRegistry(): void {
  handlerRegistry.clear();
  initialized = false;
}
