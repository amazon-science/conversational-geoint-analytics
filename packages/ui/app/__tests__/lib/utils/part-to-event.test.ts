/**
 * Contract under test (lib/utils/part-to-event.ts):
 *
 * convertPartToEvent(part, messageId, sequence=0) -> StreamingEvent | null
 * - Maps a persisted MessagePart into the StreamingEvent shape used by the
 *   event renderer. Every returned event carries:
 *     response_id = messageId,
 *     timestamp   = part.timestamp when present, otherwise a fresh ISO string,
 *     sequence    = the sequence argument (default 0).
 * - part_kind mapping:
 *     'text'        -> { type: 'content', content: part.content ?? '' }
 *     'error'       -> { type: 'error', error_type (default 'Error'),
 *                        message (error_message || content || fallback),
 *                        details (default null) }
 *     'tool-call'   -> { type: 'tool_call', tool_name/tool_id/tool_args from
 *                        top-level fields first, then metadata, then defaults
 *                        ('Unknown Tool', generated id, {}); source from
 *                        metadata.source else null }
 *     'tool-return' -> { type: 'tool_return', same name/id fallbacks; result
 *                        from result || metadata.result || content || {};
 *                        source from metadata.source else null }
 *     'citation'    -> { type: 'citation', document_id/title/text/page/section/
 *                        citation_id/reference_number with top-level ->
 *                        metadata -> default fallbacks; dataset_id/block_id/
 *                        bbox passthrough from the top level }
 *     'document'    -> { type: 'document', document_id: file_id, title from
 *                        title || metadata.filename || 'Document', pointer,
 *                        mime_type default 'application/octet-stream',
 *                        page_count/word_count passthrough }
 *     'reasoning'   -> { type: 'reasoning', text: content ?? '', signature
 *                        from top level or metadata }
 *     'image'       -> null (images render elsewhere)
 *     anything else -> console.warn + generic content event
 *
 * convertPartsToEvents(parts, messageId) -> StreamingEvent[]
 * - Maps each part with 1-based sequence numbers and drops null results.
 */

import {
  convertPartToEvent,
  convertPartsToEvents,
} from '@/lib/utils/part-to-event';
import type { MessagePart } from '@/lib/types';

const MSG_ID = 'msg-123';

function part(overrides: Record<string, unknown>): MessagePart {
  return overrides as unknown as MessagePart;
}

describe('convertPartToEvent', () => {
  describe('base event props', () => {
    it('uses the part timestamp when present', () => {
      const ev = convertPartToEvent(
        part({ part_kind: 'text', content: 'hi', timestamp: '2024-01-02T03:04:05Z' }),
        MSG_ID,
        7,
      );
      expect(ev).toMatchObject({
        response_id: MSG_ID,
        timestamp: '2024-01-02T03:04:05Z',
        sequence: 7,
      });
    });

    it('generates an ISO timestamp when the part has none and defaults sequence to 0', () => {
      const before = Date.now();
      const ev = convertPartToEvent(part({ part_kind: 'text', content: 'x' }), MSG_ID);
      const after = Date.now();
      expect(ev!.sequence).toBe(0);
      const ts = Date.parse((ev as { timestamp: string }).timestamp);
      expect(ts).toBeGreaterThanOrEqual(before - 1000);
      expect(ts).toBeLessThanOrEqual(after + 1000);
    });
  });

  describe('text parts', () => {
    it('converts to a content event with the text', () => {
      const ev = convertPartToEvent(
        part({ part_kind: 'text', content: 'hello world' }),
        MSG_ID,
        1,
      );
      expect(ev).toMatchObject({ type: 'content', content: 'hello world' });
    });

    it('defaults missing content to an empty string', () => {
      const ev = convertPartToEvent(part({ part_kind: 'text' }), MSG_ID, 1);
      expect(ev).toMatchObject({ type: 'content', content: '' });
    });
  });

  describe('error parts', () => {
    it('uses explicit error fields when present', () => {
      const ev = convertPartToEvent(
        part({
          part_kind: 'error',
          error_type: 'ValidationError',
          error_message: 'bad input',
          error_details: { field: 'name' },
        }),
        MSG_ID,
        1,
      );
      expect(ev).toMatchObject({
        type: 'error',
        error_type: 'ValidationError',
        message: 'bad input',
        details: { field: 'name' },
      });
    });

    it('falls back to content for the message, then a generic fallback', () => {
      const fromContent = convertPartToEvent(
        part({ part_kind: 'error', content: 'boom' }),
        MSG_ID,
        1,
      );
      expect(fromContent).toMatchObject({
        type: 'error',
        error_type: 'Error',
        message: 'boom',
        details: null,
      });

      const bare = convertPartToEvent(part({ part_kind: 'error' }), MSG_ID, 1);
      expect(bare).toMatchObject({
        type: 'error',
        message: 'An error occurred',
      });
    });

    it('restores error_code so a reloaded session error renders as one', () => {
      // Without this the refresh path degrades an unrecoverable session back to
      // the generic "try again" card — the dead end the live-path fix removed.
      const ev = convertPartToEvent(
        part({
          part_kind: 'error',
          error_type: 'SessionError',
          error_message: 'history unavailable',
          error_code: 'SESSION_UNRECOVERABLE',
        }),
        MSG_ID,
        1,
      );
      expect(ev).toMatchObject({
        type: 'error',
        error_type: 'SessionError',
        error_code: 'SESSION_UNRECOVERABLE',
      });
    });

    it('leaves error_code undefined for parts persisted before the field existed', () => {
      const ev = convertPartToEvent(
        part({ part_kind: 'error', error_message: 'boom' }),
        MSG_ID,
        1,
      );
      expect((ev as { error_code?: string }).error_code).toBeUndefined();
    });
  });

  describe('tool-call parts', () => {
    it('prefers top-level tool fields', () => {
      const ev = convertPartToEvent(
        part({
          part_kind: 'tool-call',
          tool_name: 'query_features',
          tool_id: 'tc-1',
          tool_args: { layer: 'roads' },
          metadata: {
            tool_name: 'meta-name',
            tool_id: 'meta-id',
            tool_args: { meta: true },
            source: 'step-9',
          },
        }),
        MSG_ID,
        2,
      );
      expect(ev).toMatchObject({
        type: 'tool_call',
        tool_name: 'query_features',
        tool_id: 'tc-1',
        tool_args: { layer: 'roads' },
        source: 'step-9',
      });
    });

    it('falls back to metadata fields, then defaults', () => {
      const fromMeta = convertPartToEvent(
        part({
          part_kind: 'tool-call',
          metadata: { tool_name: 'meta-tool', tool_id: 'meta-id', tool_args: { a: 1 } },
        }),
        MSG_ID,
        2,
      );
      expect(fromMeta).toMatchObject({
        type: 'tool_call',
        tool_name: 'meta-tool',
        tool_id: 'meta-id',
        tool_args: { a: 1 },
        source: null,
      });

      const bare = convertPartToEvent(part({ part_kind: 'tool-call' }), MSG_ID, 2);
      expect(bare).toMatchObject({
        type: 'tool_call',
        tool_name: 'Unknown Tool',
        tool_args: {},
        source: null,
      });
      expect((bare as { tool_id: string }).tool_id).toMatch(/^tool_\d+$/);
    });
  });

  describe('tool-return parts', () => {
    it('prefers the top-level result', () => {
      const ev = convertPartToEvent(
        part({
          part_kind: 'tool-return',
          tool_name: 'query_features',
          tool_id: 'tr-1',
          result: { rows: 3 },
          metadata: { result: { rows: 99 }, source: 'step-2' },
          content: 'text fallback',
        }),
        MSG_ID,
        3,
      );
      expect(ev).toMatchObject({
        type: 'tool_return',
        tool_name: 'query_features',
        tool_id: 'tr-1',
        result: { rows: 3 },
        source: 'step-2',
      });
    });

    it('falls back through metadata.result, then content, then {}', () => {
      const fromMeta = convertPartToEvent(
        part({ part_kind: 'tool-return', metadata: { result: 'meta-result' } }),
        MSG_ID,
        3,
      );
      expect(fromMeta).toMatchObject({ result: 'meta-result' });

      const fromContent = convertPartToEvent(
        part({ part_kind: 'tool-return', content: 'plain output' }),
        MSG_ID,
        3,
      );
      expect(fromContent).toMatchObject({ result: 'plain output' });

      const bare = convertPartToEvent(part({ part_kind: 'tool-return' }), MSG_ID, 3);
      expect(bare).toMatchObject({
        type: 'tool_return',
        tool_name: 'Unknown Tool',
        result: {},
        source: null,
      });
    });
  });

  describe('citation parts', () => {
    it('passes dataset_id, block_id and bbox through', () => {
      const bbox = { left: 0.1, top: 0.2, width: 0.5, height: 0.05 };
      const ev = convertPartToEvent(
        part({
          part_kind: 'citation',
          document_id: 'doc-1',
          text: 'quoted passage',
          page: 4,
          dataset_id: 'ds-1',
          block_id: 'b-17',
          bbox,
        }),
        MSG_ID,
        1,
      );
      expect(ev).toMatchObject({
        type: 'citation',
        dataset_id: 'ds-1',
        block_id: 'b-17',
        bbox,
      });
    });

    it('leaves the block fields undefined for older citation parts', () => {
      const ev = convertPartToEvent(
        part({ part_kind: 'citation', document_id: 'doc-1', text: 'q' }),
        MSG_ID,
        1,
      ) as any;
      expect(ev.dataset_id).toBeUndefined();
      expect(ev.block_id).toBeUndefined();
      expect(ev.bbox).toBeUndefined();
    });

    it('maps all citation fields from the top level', () => {
      const ev = convertPartToEvent(
        part({
          part_kind: 'citation',
          document_id: 'doc-1',
          document_title: 'Intel Report',
          text: 'quoted passage',
          page: 4,
          section: '2.1',
          citation_id: 'cit-1',
          reference_number: 2,
        }),
        MSG_ID,
        4,
      );
      expect(ev).toMatchObject({
        type: 'citation',
        document_id: 'doc-1',
        document_title: 'Intel Report',
        text: 'quoted passage',
        page: 4,
        section: '2.1',
        citation_id: 'cit-1',
        reference_number: 2,
      });
    });

    it('falls back to metadata and then defaults', () => {
      const fromMeta = convertPartToEvent(
        part({
          part_kind: 'citation',
          metadata: {
            document_id: 'meta-doc',
            document_title: 'Meta Title',
            text: 'meta text',
            citation_id: 'meta-cit',
          },
        }),
        MSG_ID,
        4,
      );
      expect(fromMeta).toMatchObject({
        document_id: 'meta-doc',
        document_title: 'Meta Title',
        text: 'meta text',
        citation_id: 'meta-cit',
      });

      const bare = convertPartToEvent(
        part({ part_kind: 'citation', content: 'body text' }),
        MSG_ID,
        4,
      );
      expect(bare).toMatchObject({
        document_id: '',
        document_title: 'Source',
        text: 'body text',
      });
      expect((bare as { citation_id: string }).citation_id).toMatch(/^citation_\d+$/);
    });
  });

  describe('document parts', () => {
    it('maps document fields with title/mime defaults', () => {
      const full = convertPartToEvent(
        part({
          part_kind: 'document',
          file_id: 'file-7',
          title: 'Report.pdf',
          pointer: 's3://bucket/key',
          mime_type: 'application/pdf',
          page_count: 12,
          word_count: 3400,
        }),
        MSG_ID,
        5,
      );
      expect(full).toMatchObject({
        type: 'document',
        document_id: 'file-7',
        title: 'Report.pdf',
        pointer: 's3://bucket/key',
        mime_type: 'application/pdf',
        page_count: 12,
        word_count: 3400,
      });

      const fromMeta = convertPartToEvent(
        part({ part_kind: 'document', metadata: { filename: 'meta.docx' } }),
        MSG_ID,
        5,
      );
      expect(fromMeta).toMatchObject({
        document_id: '',
        title: 'meta.docx',
        pointer: '',
        mime_type: 'application/octet-stream',
      });

      const bare = convertPartToEvent(part({ part_kind: 'document' }), MSG_ID, 5);
      expect(bare).toMatchObject({ title: 'Document' });
    });
  });

  describe('reasoning parts', () => {
    it('maps content to text with optional signature fallback', () => {
      const ev = convertPartToEvent(
        part({ part_kind: 'reasoning', content: 'thinking...', signature: 'sig-1' }),
        MSG_ID,
        6,
      );
      expect(ev).toMatchObject({
        type: 'reasoning',
        text: 'thinking...',
        signature: 'sig-1',
      });

      const fromMeta = convertPartToEvent(
        part({ part_kind: 'reasoning', metadata: { signature: 'meta-sig' } }),
        MSG_ID,
        6,
      );
      expect(fromMeta).toMatchObject({ text: '', signature: 'meta-sig' });
    });
  });

  describe('image and unknown parts', () => {
    it('returns null for image parts', () => {
      expect(
        convertPartToEvent(part({ part_kind: 'image', pointer: 'p' }), MSG_ID, 1),
      ).toBeNull();
    });

    it('converts unknown part kinds into a generic content event and warns', () => {
      const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
      try {
        const ev = convertPartToEvent(
          part({ part_kind: 'mystery-kind', content: 'mystery body' }),
          MSG_ID,
          1,
        );
        expect(ev).toMatchObject({ type: 'content', content: 'mystery body' });
        expect(warnSpy).toHaveBeenCalledWith(
          expect.stringContaining('mystery-kind'),
        );
      } finally {
        warnSpy.mockRestore();
      }
    });
  });
});

describe('worker identity restoration (#609)', () => {
  // Persistence writes {source, source_id} into part metadata for EVERY
  // durable part kind; restoring both on every event makes a database reload
  // produce the same worker grouping as the live stream.
  const kinds: Array<Record<string, unknown>> = [
    { part_kind: 'text', content: 'worker text' },
    { part_kind: 'error', error_type: 'Boom', error_message: 'bad' },
    { part_kind: 'tool-call', tool_name: 't', tool_id: 'tc-1', tool_args: {} },
    { part_kind: 'tool-return', tool_name: 't', tool_id: 'tc-1', result: {} },
    { part_kind: 'citation', document_id: 'd1', text: 'q' },
    { part_kind: 'document', file_id: 'f1', pointer: 'p', mime_type: 'x' },
    { part_kind: 'reasoning', content: 'hmm' },
  ];

  it.each(kinds.map((k) => [k.part_kind, k] as const))(
    'restores source and source_id on %s parts',
    (_kind, overrides) => {
      const ev = convertPartToEvent(
        part({
          ...overrides,
          metadata: {
            ...((overrides.metadata as object) ?? {}),
            source: 'researcher',
            source_id: 'researcher#2',
          },
        }),
        MSG_ID,
        1,
      );
      expect(ev).toMatchObject({
        source: 'researcher',
        source_id: 'researcher#2',
      });
    },
  );

  it('keeps nested SDK lineage (tool id source) alongside source_id', () => {
    const ev = convertPartToEvent(
      part({
        part_kind: 'tool-call',
        tool_name: 'xylem_Query',
        tool_id: 'cedar-1',
        tool_args: {},
        metadata: { source: 'tooluse_STEP1', source_id: 'researcher#2' },
      }),
      MSG_ID,
      1,
    );
    expect(ev).toMatchObject({
      source: 'tooluse_STEP1',
      source_id: 'researcher#2',
    });
  });

  it('defaults both to null for lead parts', () => {
    const ev = convertPartToEvent(
      part({ part_kind: 'text', content: 'lead text' }),
      MSG_ID,
      1,
    );
    expect(ev).toMatchObject({ source: null, source_id: null });
  });
});

describe('convertPartsToEvents', () => {
  it('converts parts with 1-based sequences and drops image parts', () => {
    const parts = [
      part({ part_kind: 'text', content: 'first' }),
      part({ part_kind: 'image', pointer: 'skip-me' }),
      part({ part_kind: 'reasoning', content: 'why' }),
    ] as MessagePart[];

    const events = convertPartsToEvents(parts, MSG_ID);
    expect(events).toHaveLength(2);
    expect(events[0]).toMatchObject({
      type: 'content',
      content: 'first',
      sequence: 1,
      response_id: MSG_ID,
    });
    // Sequence reflects the original index (image was index 1 -> seq 2,
    // reasoning is index 2 -> seq 3).
    expect(events[1]).toMatchObject({ type: 'reasoning', text: 'why', sequence: 3 });
  });

  it('returns an empty array for no parts', () => {
    expect(convertPartsToEvents([], MSG_ID)).toEqual([]);
  });
});
