/**
 * Tests for CallTracker utility
 */

import { CallTracker } from '../call-tracker';

describe('CallTracker', () => {
  let tracker: CallTracker;

  beforeEach(() => {
    tracker = new CallTracker();
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  describe('shouldExecute', () => {
    it('should allow first call', () => {
      const result = tracker.shouldExecute('test-key', 1000);

      expect(result).toBe(true);
    });

    it('should block duplicate call within window', () => {
      tracker.shouldExecute('test-key', 1000);

      // Advance time by 500ms (within window)
      jest.advanceTimersByTime(500);

      const result = tracker.shouldExecute('test-key', 1000);

      expect(result).toBe(false);
    });

    it('should allow call after window expires', () => {
      tracker.shouldExecute('test-key', 1000);

      // Advance time beyond window
      jest.advanceTimersByTime(1001);

      const result = tracker.shouldExecute('test-key', 1000);

      expect(result).toBe(true);
    });

    it('should allow call exactly at window boundary', () => {
      tracker.shouldExecute('test-key', 1000);

      // Advance time exactly to window boundary
      jest.advanceTimersByTime(1000);

      const result = tracker.shouldExecute('test-key', 1000);

      expect(result).toBe(true);
    });

    it('should track different keys independently', () => {
      tracker.shouldExecute('key1', 1000);
      tracker.shouldExecute('key2', 1000);

      // Both should be blocked within window
      expect(tracker.shouldExecute('key1', 1000)).toBe(false);
      expect(tracker.shouldExecute('key2', 1000)).toBe(false);

      // Advance time
      jest.advanceTimersByTime(1001);

      // Both should be allowed after window
      expect(tracker.shouldExecute('key1', 1000)).toBe(true);
      expect(tracker.shouldExecute('key2', 1000)).toBe(true);
    });

    it('should handle different time windows', () => {
      tracker.shouldExecute('test-key', 500);

      // After 300ms - still blocked
      jest.advanceTimersByTime(300);
      expect(tracker.shouldExecute('test-key', 500)).toBe(false);

      // After 501ms total - allowed
      jest.advanceTimersByTime(201);
      expect(tracker.shouldExecute('test-key', 500)).toBe(true);
    });

    it('should only track successful executions', () => {
      // First call - successful
      expect(tracker.shouldExecute('test-key', 1000)).toBe(true);

      // Wait 600ms
      jest.advanceTimersByTime(600);

      // Second call blocked (600ms < 1000ms window)
      expect(tracker.shouldExecute('test-key', 1000)).toBe(false);

      // Wait another 600ms (1200ms total from first successful call)
      jest.advanceTimersByTime(600);

      // Should be allowed because 1200ms passed since last successful execution
      expect(tracker.shouldExecute('test-key', 1000)).toBe(true);
    });
  });

  describe('cleanup', () => {
    it('should cleanup old entries', () => {
      // Make multiple calls
      tracker.shouldExecute('old-key', 1000);
      tracker.shouldExecute('recent-key', 1000);

      // Advance time significantly (> 5x window)
      jest.advanceTimersByTime(6000);

      // Make a new call to trigger cleanup
      tracker.shouldExecute('new-key', 1000);

      // Old entries should be cleaned up
      expect(tracker.size()).toBe(1);
    });

    it('should not cleanup entries within 5x window', () => {
      tracker.shouldExecute('key1', 1000);
      tracker.shouldExecute('key2', 1000);

      // Advance time within 5x window
      jest.advanceTimersByTime(4000);

      // Make new call to trigger cleanup
      tracker.shouldExecute('key3', 1000);

      // All entries should still be present
      expect(tracker.size()).toBe(3);
    });

    it('should cleanup automatically on each call', () => {
      // Create 10 entries
      for (let i = 0; i < 10; i++) {
        tracker.shouldExecute(`key-${i}`, 1000);
      }

      expect(tracker.size()).toBe(10);

      // Advance time past cleanup threshold
      jest.advanceTimersByTime(6000);

      // Make new call to trigger cleanup
      tracker.shouldExecute('new-key', 1000);

      // Old entries should be cleaned up
      expect(tracker.size()).toBe(1);
    });
  });

  describe('clear', () => {
    it('should clear all tracked calls', () => {
      tracker.shouldExecute('key1', 1000);
      tracker.shouldExecute('key2', 1000);
      tracker.shouldExecute('key3', 1000);

      expect(tracker.size()).toBe(3);

      tracker.clear();

      expect(tracker.size()).toBe(0);
    });

    it('should allow calls after clear', () => {
      tracker.shouldExecute('test-key', 1000);
      tracker.clear();

      // Should allow immediately after clear
      const result = tracker.shouldExecute('test-key', 1000);

      expect(result).toBe(true);
    });
  });

  describe('size', () => {
    it('should return 0 for new tracker', () => {
      expect(tracker.size()).toBe(0);
    });

    it('should return number of tracked calls', () => {
      tracker.shouldExecute('key1', 1000);
      expect(tracker.size()).toBe(1);

      tracker.shouldExecute('key2', 1000);
      expect(tracker.size()).toBe(2);

      tracker.shouldExecute('key3', 1000);
      expect(tracker.size()).toBe(3);
    });

    it('should not increment on blocked calls', () => {
      tracker.shouldExecute('test-key', 1000);
      expect(tracker.size()).toBe(1);

      // Blocked call
      tracker.shouldExecute('test-key', 1000);
      expect(tracker.size()).toBe(1);
    });
  });

  describe('edge cases', () => {
    it('should handle zero window', () => {
      tracker.shouldExecute('test-key', 0);

      // Should always allow with 0 window
      expect(tracker.shouldExecute('test-key', 0)).toBe(true);
    });

    it('should handle very large window', () => {
      tracker.shouldExecute('test-key', 1000000);

      // Advance by 100ms
      jest.advanceTimersByTime(100);

      // Should still be blocked
      expect(tracker.shouldExecute('test-key', 1000000)).toBe(false);

      // Advance beyond window
      jest.advanceTimersByTime(1000001);

      // Should allow
      expect(tracker.shouldExecute('test-key', 1000000)).toBe(true);
    });

    it('should handle empty key', () => {
      const result = tracker.shouldExecute('', 1000);

      expect(result).toBe(true);

      // Should track empty key like any other
      expect(tracker.shouldExecute('', 1000)).toBe(false);
    });

    it('should handle special characters in key', () => {
      const key = 'test-key-!@#$%^&*()';

      tracker.shouldExecute(key, 1000);

      // Should track special characters
      expect(tracker.shouldExecute(key, 1000)).toBe(false);
    });

    it('should handle rapid successive calls', () => {
      // First call
      expect(tracker.shouldExecute('test-key', 1000)).toBe(true);

      // Rapid successive calls
      for (let i = 0; i < 10; i++) {
        expect(tracker.shouldExecute('test-key', 1000)).toBe(false);
      }
    });
  });

  describe('multiple instances', () => {
    it('should track independently across instances', () => {
      const tracker1 = new CallTracker();
      const tracker2 = new CallTracker();

      tracker1.shouldExecute('test-key', 1000);

      // Second tracker should allow the same key
      expect(tracker2.shouldExecute('test-key', 1000)).toBe(true);
    });
  });
});
