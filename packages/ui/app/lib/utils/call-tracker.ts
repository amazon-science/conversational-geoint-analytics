/**
 * CallTracker - Utility for preventing duplicate function calls within a time window
 *
 * Useful for preventing React StrictMode double-calling effects or other
 * scenarios where rapid duplicate calls need to be filtered.
 */
export class CallTracker {
  private calls = new Map<string, number>();

  /**
   * Check if a call should be executed based on the time window
   *
   * @param key - Unique identifier for this call (e.g., response_id)
   * @param windowMs - Time window in milliseconds (calls within this window are considered duplicates)
   * @returns true if the call should be executed, false if it's a duplicate
   */
  shouldExecute(key: string, windowMs: number): boolean {
    const now = Date.now();
    const lastCall = this.calls.get(key);

    if (lastCall && now - lastCall < windowMs) {
      return false;
    }

    this.calls.set(key, now);

    // Clean up old entries (5x the window size)
    this.cleanup(now, windowMs * 5);

    return true;
  }

  /**
   * Clean up old call records to prevent memory leaks
   */
  private cleanup(now: number, maxAge: number): void {
    const entries = Array.from(this.calls.entries());
    for (const [key, time] of entries) {
      if (now - time > maxAge) {
        this.calls.delete(key);
      }
    }
  }

  clear(): void {
    this.calls.clear();
  }

  size(): number {
    return this.calls.size;
  }
}
