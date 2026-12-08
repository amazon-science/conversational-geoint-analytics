export function isExpectedError(error: string): boolean {
  const expected = [
    'Target closed',
    'Timeout',
    'Element is not attached',
    'Element is outside of the viewport',
    'intercept',
    'net::ERR_ABORTED',
  ];
  return expected.some((e) => error.includes(e));
}
