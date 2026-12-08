export interface FuzzConfig {
  seed: number;
  maxActions: number;
  actionDelayMs: number;
  routes: string[];
  dataPayloads: DataPayload[];
  viewportSizes: { width: number; height: number; label: string }[];
}

export interface DataPayload {
  label: string;
  value: string;
}

const XSS_PAYLOADS: DataPayload[] = [
  { label: 'script-tag', value: '<script>alert(1)</script>' },
  { label: 'img-onerror', value: '<img src=x onerror=alert(1)>' },
  { label: 'svg-onload', value: '<svg onload=alert(1)>' },
  { label: 'event-handler', value: '" onfocus="alert(1)" autofocus="' },
  { label: 'javascript-uri', value: 'javascript:alert(1)' },
];

const UNICODE_PAYLOADS: DataPayload[] = [
  { label: 'rtl-override', value: '‮reversed‬' },
  { label: 'null-byte', value: 'before\x00after' },
  { label: 'zalgo', value: 'h͜͡e͜͡l͜͡l͜͡o' },
  { label: 'emoji-sequence', value: '👨‍👩‍👧‍👦' },
  { label: 'zero-width', value: 'ab​cd​e​f' },
];

const BOUNDARY_PAYLOADS: DataPayload[] = [
  { label: 'empty', value: '' },
  { label: 'whitespace-only', value: '   \t\n  ' },
  { label: 'very-long', value: 'A'.repeat(10_000) },
  { label: 'sql-injection', value: "'; DROP TABLE users; --" },
  { label: 'path-traversal', value: '../../../etc/passwd' },
  { label: 'negative-number', value: '-99999999' },
  { label: 'float-overflow', value: '1.7976931348623157e+308' },
  { label: 'json-object', value: '{"__proto__":{"admin":true}}' },
];

export function createDefaultConfig(seed?: number): FuzzConfig {
  return {
    seed: seed ?? Date.now(),
    maxActions: 100,
    actionDelayMs: 200,
    routes: [
      '/',
      '/home',
      '/admin',
    ],
    dataPayloads: [...XSS_PAYLOADS, ...UNICODE_PAYLOADS, ...BOUNDARY_PAYLOADS],
    viewportSizes: [
      { width: 375, height: 667, label: 'mobile' },
      { width: 768, height: 1024, label: 'tablet' },
      { width: 1920, height: 1080, label: 'desktop' },
      { width: 3840, height: 2160, label: '4k' },
    ],
  };
}
