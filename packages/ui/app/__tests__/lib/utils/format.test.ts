/**
 * Contract under test (lib/utils/format.ts):
 *
 * timeAgo(iso) -> string
 * - "" for null/undefined/empty input.
 * - Relative to Date.now(): <1 min -> "just now"; <60 min -> "Nm ago";
 *   <24 h -> "Nh ago"; otherwise "Nd ago" (all floored).
 *
 * - <60 s -> "Ns"; <60 min -> "Mm Ss"; <24 h -> "Hh Mm"; else "Dd Hh".
 *   Each tier rolls up so long runs read "1d 1h", not "1500m" (all floored).
 *
 * formatBytes(bytes) -> string
 * - <1 KiB -> "N B"; <1 MiB -> "N.N KB"; <1 GiB -> "N.N MB"; else "N.NN GB".
 *   Binary (1024) steps, so a 2 GiB object reads "2.00 GB", not "2048.0 MB".
 */

import { timeAgo, formatBytes } from '@/lib/utils/format';

describe('timeAgo', () => {
  const NOW = new Date('2026-07-07T12:00:00Z').getTime();

  beforeEach(() => {
    jest.useFakeTimers().setSystemTime(NOW);
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  const isoAgo = (ms: number) => new Date(NOW - ms).toISOString();

  it('returns "" for nullish input', () => {
    expect(timeAgo(null)).toBe('');
    expect(timeAgo(undefined)).toBe('');
    expect(timeAgo('')).toBe('');
  });

  it('returns "just now" under one minute', () => {
    expect(timeAgo(isoAgo(0))).toBe('just now');
    expect(timeAgo(isoAgo(59_000))).toBe('just now');
  });

  it('returns minutes between 1 and 59 minutes', () => {
    expect(timeAgo(isoAgo(60_000))).toBe('1m ago');
    expect(timeAgo(isoAgo(35 * 60_000))).toBe('35m ago');
    expect(timeAgo(isoAgo(59 * 60_000 + 59_000))).toBe('59m ago');
  });

  it('returns hours between 1 and 23 hours', () => {
    expect(timeAgo(isoAgo(60 * 60_000))).toBe('1h ago');
    expect(timeAgo(isoAgo(90 * 60_000))).toBe('1h ago'); // floored
    expect(timeAgo(isoAgo(23 * 3_600_000 + 59 * 60_000))).toBe('23h ago');
  });

  it('returns days from 24 hours onward', () => {
    expect(timeAgo(isoAgo(24 * 3_600_000))).toBe('1d ago');
    expect(timeAgo(isoAgo(3 * 24 * 3_600_000 + 5 * 3_600_000))).toBe('3d ago');
  });
});

describe('formatBytes', () => {
  it.each([
    [0, '0 B'],
    [1023, '1023 B'],
    [1024, '1.0 KB'],
    [2048, '2.0 KB'],
    [1024 * 1024, '1.0 MB'],
    [50 * 1024 * 1024, '50.0 MB'],
    [1024 * 1024 * 1024, '1.00 GB'],
    [2 * 1024 * 1024 * 1024, '2.00 GB'],
  ])('formats %d as %s', (bytes, expected) => {
    expect(formatBytes(bytes)).toBe(expected);
  });
});
