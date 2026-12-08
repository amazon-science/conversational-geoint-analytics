/**
 * Contract (from ErrorEventFields):
 *
 * toErrorEventFields(source, fallbackMessage) is the ONE mapping from an
 * error-carrying payload to ErrorEvent fields, shared by onErrorEvent,
 * updateMessageStatus and convertPartToEvent.
 * - message: message -> error_message -> error -> content -> fallbackMessage,
 *   skipping empty strings.
 * - error_type: defaults to 'Error'.
 * - details: details -> error_details -> null.
 * - error_code: OMITTED when absent (not null), matching
 *   ErrorEvent.error_code?: string | undefined. This is the convention the three
 *   hand-maintained copies disagreed on.
 */

import { toErrorEventFields } from '@/lib/utils/error-fields';

describe('toErrorEventFields', () => {
  it('reads the streaming-event spelling (message/details)', () => {
    expect(
      toErrorEventFields(
        {
          error_type: 'ValidationError',
          message: 'bad input',
          details: { field: 'x' },
          error_code: 'VALIDATION_ERROR',
        },
        'fallback',
      ),
    ).toEqual({
      error_type: 'ValidationError',
      message: 'bad input',
      details: { field: 'x' },
      error_code: 'VALIDATION_ERROR',
    });
  });

  it('reads the persisted-part spelling (error_message/error_details)', () => {
    expect(
      toErrorEventFields(
        {
          error_type: 'SessionError',
          error_message: 'history unavailable',
          error_details: { session_id: 's1' },
          error_code: 'SESSION_UNRECOVERABLE',
        },
        'fallback',
      ),
    ).toEqual({
      error_type: 'SessionError',
      message: 'history unavailable',
      details: { session_id: 's1' },
      error_code: 'SESSION_UNRECOVERABLE',
    });
  });

  it('reads the loose-object spelling (error)', () => {
    expect(toErrorEventFields({ error: 'nested boom' }, 'fallback')).toEqual({
      error_type: 'Error',
      message: 'nested boom',
      details: null,
    });
  });

  it('falls back through content to the supplied fallback message', () => {
    expect(toErrorEventFields({ content: 'boom' }, 'fallback').message).toBe(
      'boom',
    );
    expect(toErrorEventFields({}, 'fallback').message).toBe('fallback');
    expect(toErrorEventFields(null, 'fallback').message).toBe('fallback');
    expect(toErrorEventFields(undefined, 'fallback').message).toBe('fallback');
  });

  it('skips empty strings rather than treating them as present', () => {
    // The || behaviour every original call site relied on.
    expect(
      toErrorEventFields({ error_message: '', content: 'boom' }, 'fallback')
        .message,
    ).toBe('boom');
    expect(toErrorEventFields({ error_type: '' }, 'fallback').error_type).toBe(
      'Error',
    );
  });

  it('omits error_code when absent or empty, never nulls it', () => {
    // The divergence this helper exists to remove: one path emitted `null`, the
    // other `undefined`, so an empty code was dropped on one and kept on the
    // other.
    expect(toErrorEventFields({ message: 'x' }, 'f')).not.toHaveProperty(
      'error_code',
    );
    expect(
      toErrorEventFields({ message: 'x', error_code: '' }, 'f'),
    ).not.toHaveProperty('error_code');
    expect(
      toErrorEventFields({ message: 'x', error_code: null }, 'f'),
    ).not.toHaveProperty('error_code');
  });

  it('ignores non-object details', () => {
    expect(
      toErrorEventFields({ details: 'not-an-object' }, 'f').details,
    ).toBeNull();
  });
});
