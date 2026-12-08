/**
 * Utility to convert message parts from API responses into StreamingEvents
 * that can be rendered using the event renderer system
 */

import { MessagePart } from '@/lib/types';
import {
  StreamingEvent,
  ContentEvent,
  ErrorEvent,
  ToolCallEvent,
  ToolReturnEvent,
  CitationEvent,
  DocumentEvent,
  ReasoningEvent,
} from '@/lib/services/streaming-types';
import { toErrorEventFields } from '@/lib/utils/error-fields';

export function convertPartToEvent(
  part: MessagePart,
  messageId: string,
  sequence: number = 0,
): StreamingEvent | null {
  const baseEventProps = {
    response_id: messageId,
    timestamp: part.timestamp || new Date().toISOString(),
    sequence,
    // Origin identity persisted in part metadata: `source` is the parent
    // step lineage (nested SDK calls) or worker role; `source_id` is the
    // unique worker instance ("role#ordinal"). Restoring BOTH on every part
    // makes a database reload produce the same worker grouping (and nested
    // tool handling) as the live stream.
    source: (part.metadata?.source as string | undefined) ?? null,
    source_id: (part.metadata?.source_id as string | undefined) ?? null,
  };

  switch (part.part_kind) {
    case 'text':
      return {
        type: 'content',
        ...baseEventProps,
        content: part.content || '',
      } as ContentEvent;

    // `error_code` rides along, so a reloaded unrecoverable session renders as
    // one instead of degrading to generic "try again" copy. Parts persisted
    // before the field existed simply omit it and get the generic card.
    case 'error':
      return {
        type: 'error',
        ...baseEventProps,
        ...toErrorEventFields(
          part as unknown as Record<string, unknown>,
          'An error occurred',
        ),
      } as ErrorEvent;

    case 'tool-call':
      return {
        type: 'tool_call',
        ...baseEventProps,
        tool_name:
          (part as any).tool_name || part.metadata?.tool_name || 'Unknown Tool',
        tool_id:
          (part as any).tool_id ||
          part.metadata?.tool_id ||
          `tool_${Date.now()}`,
        tool_args: (part as any).tool_args || part.metadata?.tool_args || {},
      } as ToolCallEvent;

    case 'tool-return':
      return {
        type: 'tool_return',
        ...baseEventProps,
        tool_name:
          (part as any).tool_name || part.metadata?.tool_name || 'Unknown Tool',
        tool_id:
          (part as any).tool_id ||
          part.metadata?.tool_id ||
          `tool_${Date.now()}`,
        result:
          (part as any).result || part.metadata?.result || part.content || {},
      } as ToolReturnEvent;

    case 'citation':
      return {
        type: 'citation',
        ...baseEventProps,
        document_id:
          (part as any).document_id || part.metadata?.document_id || '',
        document_title:
          (part as any).document_title ||
          part.metadata?.document_title ||
          'Source',
        text: (part as any).text || part.metadata?.text || part.content || '',
        page: (part as any).page || part.metadata?.page,
        section: (part as any).section || part.metadata?.section,
        citation_id:
          (part as any).citation_id ||
          part.metadata?.citation_id ||
          `citation_${Date.now()}`,
        reference_number:
          (part as any).reference_number || part.metadata?.reference_number,
        dataset_id: (part as any).dataset_id || undefined,
        block_id: (part as any).block_id || undefined,
        bbox: (part as any).bbox || undefined,
      } as CitationEvent;

    case 'document':
      return {
        type: 'document',
        ...baseEventProps,
        document_id: part.file_id || '',
        title: part.title || part.metadata?.filename || 'Document',
        pointer: part.pointer || '',
        mime_type: part.mime_type || 'application/octet-stream',
        page_count: part.page_count,
        word_count: part.word_count,
      } as DocumentEvent;

    case 'reasoning':
      return {
        type: 'reasoning',
        ...baseEventProps,
        text: part.content || '',
        signature: (part as any).signature || part.metadata?.signature,
      } as ReasoningEvent;

    case 'image':
      // Images are handled separately in the UI, not as events
      return null;

    default:
      console.warn(
        `Unknown part_kind: ${part.part_kind}, converting to content event`,
      );
      return {
        type: 'content',
        ...baseEventProps,
        content: part.content || '',
      } as ContentEvent;
  }
}

export function convertPartsToEvents(
  parts: MessagePart[],
  messageId: string,
): StreamingEvent[] {
  return parts
    .map((part, index) => convertPartToEvent(part, messageId, index + 1))
    .filter((event): event is StreamingEvent => event !== null);
}
