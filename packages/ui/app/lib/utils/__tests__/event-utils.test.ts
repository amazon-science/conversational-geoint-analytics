/**
 * Tests for event utility functions
 */

import { getEventId } from '../event-utils';
import { StreamingEvent } from '@/lib/services/streaming-types';

describe('getEventId', () => {
  it('should generate unique ID from event with all fields', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      sequence: 42,
      timestamp: '2025-01-01T00:00:00Z',
    };

    const id = getEventId(event);

    expect(id).toBe('resp-123-content-42-2025-01-01T00:00:00Z');
  });

  it('should handle missing sequence number', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      timestamp: '2025-01-01T00:00:00Z',
    };

    const id = getEventId(event);

    expect(id).toBe('resp-123-content--2025-01-01T00:00:00Z');
  });

  it('should handle missing timestamp', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      sequence: 42,
    };

    const id = getEventId(event);

    // Should use Date.now() as fallback
    expect(id).toMatch(/^resp-123-content-42-\d+$/);
  });

  it('should handle both sequence and timestamp missing', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
    };

    const id = getEventId(event);

    // Should use Date.now() as fallback
    expect(id).toMatch(/^resp-123-content--\d+$/);
  });

  it('should generate different IDs for different events', () => {
    const event1: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      sequence: 1,
      timestamp: '2025-01-01T00:00:00Z',
    };

    const event2: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      sequence: 2,
      timestamp: '2025-01-01T00:00:00Z',
    };

    const id1 = getEventId(event1);
    const id2 = getEventId(event2);

    expect(id1).not.toBe(id2);
  });

  it('should generate same ID for identical events', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'content',
      sequence: 42,
      timestamp: '2025-01-01T00:00:00Z',
    };

    const id1 = getEventId(event);
    const id2 = getEventId(event);

    expect(id1).toBe(id2);
  });

  it('should include response_id in generated ID', () => {
    const event: StreamingEvent = {
      response_id: 'custom-response-id',
      type: 'status',
      sequence: 1,
    };

    const id = getEventId(event);

    expect(id).toContain('custom-response-id');
  });

  it('should include event type in generated ID', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'tool_call',
      sequence: 1,
    };

    const id = getEventId(event);

    expect(id).toContain('tool_call');
  });

  it('should handle sequence number 0', () => {
    const event: StreamingEvent = {
      response_id: 'resp-123',
      type: 'response_start',
      sequence: 0,
      timestamp: '2025-01-01T00:00:00Z',
    };

    const id = getEventId(event);

    expect(id).toBe('resp-123-response_start-0-2025-01-01T00:00:00Z');
  });

  it('should handle empty string response_id', () => {
    const event: StreamingEvent = {
      response_id: '',
      type: 'content',
      sequence: 1,
    };

    const id = getEventId(event);

    expect(id).toMatch(/^-content-1-\d+$/);
  });
});
