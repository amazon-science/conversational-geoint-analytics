import { StreamingEvent } from '@/lib/services/streaming-types';

/**
 * Generate a unique ID for a streaming event
 * Used for deduplication to prevent processing the same event twice
 */
export function getEventId(event: StreamingEvent): string {
  return `${event.response_id}-${event.type}-${event.sequence ?? ''}-${event.timestamp ?? Date.now()}`;
}
