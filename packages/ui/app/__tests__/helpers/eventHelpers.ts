import {
  StreamingEvent,
  ContentEvent,
  StatusEvent,
  ReasoningEvent,
  ResponseStartEvent,
  ResponseEndEvent,
  ErrorEvent,
  ToolCallEvent,
  ToolReturnEvent,
  DocumentEvent,
  CitationEvent,
  MetadataEvent,
} from '@/lib/services/streaming-types';

/**
 * Generate a base streaming event with common properties
 */
export function createBaseEvent(
  type: string,
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<StreamingEvent> = {},
): Partial<StreamingEvent> {
  return {
    type: type as any,
    response_id: responseId,
    sequence: sequence,
    timestamp: new Date().toISOString(),
    ...overrides,
  };
}

/**
 * Create a content event
 */
export function createContentEvent(
  content: string = 'Sample content',
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ContentEvent> = {},
): ContentEvent {
  return {
    ...(createBaseEvent(
      'content',
      responseId,
      sequence,
      overrides,
    ) as ContentEvent),
    content,
    ...overrides,
  };
}

/**
 * Create a status event
 */
export function createStatusEvent(
  status: string = 'loading',
  message?: string,
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<StatusEvent> = {},
): StatusEvent {
  return {
    ...(createBaseEvent(
      'status',
      responseId,
      sequence,
      overrides,
    ) as StatusEvent),
    status,
    message,
    ...overrides,
  };
}

/**
 * Create a reasoning event
 */
export function createReasoningEvent(
  text: string = 'Reasoning content',
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ReasoningEvent> = {},
): ReasoningEvent {
  return {
    ...(createBaseEvent(
      'reasoning',
      responseId,
      sequence,
      overrides,
    ) as ReasoningEvent),
    text,
    ...overrides,
  };
}

/**
 * Create a response start event
 */
export function createResponseStartEvent(
  requestId: string = 'req-123',
  chatId: string = 'chat-123',
  task: string = 'chat',
  modelId: string = 'model-1',
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ResponseStartEvent> = {},
): ResponseStartEvent {
  return {
    ...(createBaseEvent(
      'response_start',
      responseId,
      sequence,
      overrides,
    ) as ResponseStartEvent),
    request_id: requestId,
    chat_id: chatId,
    task,
    model_id: modelId,
    ...overrides,
  };
}

/**
 * Create a response end event
 */
export function createResponseEndEvent(
  status: string = 'complete',
  metadata: Record<string, any> = {
    usage: { input_tokens: 100, output_tokens: 200, total_tokens: 300 },
    metrics: { latency_ms: 1500 },
  },
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ResponseEndEvent> = {},
): ResponseEndEvent {
  return {
    ...(createBaseEvent(
      'response_end',
      responseId,
      sequence,
      overrides,
    ) as ResponseEndEvent),
    status,
    metadata,
    ...overrides,
  };
}

/**
 * Create an error event
 */
export function createErrorEvent(
  errorType: string = 'runtime_error',
  message: string = 'An error occurred',
  details?: Record<string, any>,
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ErrorEvent> = {},
): ErrorEvent {
  return {
    ...(createBaseEvent(
      'error',
      responseId,
      sequence,
      overrides,
    ) as ErrorEvent),
    error_type: errorType,
    message,
    details,
    ...overrides,
  };
}

/**
 * Create a tool call event
 */
export function createToolCallEvent(
  toolName: string = 'calculator',
  toolId: string = 'tool-123',
  toolArgs: Record<string, any> = { x: 5, y: 10 },
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ToolCallEvent> = {},
): ToolCallEvent {
  return {
    ...(createBaseEvent(
      'tool_call',
      responseId,
      sequence,
      overrides,
    ) as ToolCallEvent),
    tool_name: toolName,
    tool_id: toolId,
    tool_args: toolArgs,
    ...overrides,
  };
}

/**
 * Create a tool return event
 */
export function createToolReturnEvent(
  toolName: string = 'calculator',
  toolId: string = 'tool-123',
  result: any = { result: 15 },
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<ToolReturnEvent> = {},
): ToolReturnEvent {
  return {
    ...(createBaseEvent(
      'tool_return',
      responseId,
      sequence,
      overrides,
    ) as ToolReturnEvent),
    tool_name: toolName,
    tool_id: toolId,
    result,
    ...overrides,
  };
}

/**
 * Create a document event
 */
export function createDocumentEvent(
  documentId: string = 'doc-123',
  title: string = 'Sample Document',
  pointer: string = 'https://example.com/document',
  mimeType: string = 'application/pdf',
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<DocumentEvent> = {},
): DocumentEvent {
  return {
    ...(createBaseEvent(
      'document',
      responseId,
      sequence,
      overrides,
    ) as DocumentEvent),
    document_id: documentId,
    pointer,
    mime_type: mimeType,
    title,
    ...overrides,
  };
}

/**
 * Create a citation event
 */
export function createCitationEvent(
  documentId: string = 'doc-123',
  text: string = 'Citation text',
  documentTitle: string = 'Sample Document',
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<CitationEvent> = {},
): CitationEvent {
  return {
    ...(createBaseEvent(
      'citation',
      responseId,
      sequence,
      overrides,
    ) as CitationEvent),
    document_id: documentId,
    citation_id:
      overrides.citation_id || `citation-${responseId}-${Date.now()}`,
    text,
    document_title: documentTitle,
    ...overrides,
  };
}

/**
 * Create a metadata event
 */
export function createMetadataEvent(
  metadata: Record<string, any> = { key: 'value' },
  responseId: string = 'resp-123',
  sequence: number = 1,
  overrides: Partial<MetadataEvent> = {},
): MetadataEvent {
  return {
    ...(createBaseEvent(
      'metadata',
      responseId,
      sequence,
      overrides,
    ) as MetadataEvent),
    metadata,
    ...overrides,
  };
}

/**
 * Create a timeline of mixed events
 */
export function createEventTimeline(
  responseId: string = 'resp-123',
  eventCount: number = 5,
): StreamingEvent[] {
  const events: StreamingEvent[] = [];

  // Add a response start event
  events.push(
    createResponseStartEvent(
      'req-123',
      'chat-123',
      'chat',
      'model-1',
      responseId,
      1,
    ),
  );

  // Add some content events
  for (let i = 0; i < eventCount; i++) {
    events.push(createContentEvent(`Content part ${i + 1}`, responseId, i + 2));
  }

  // Add a document event
  events.push(
    createDocumentEvent(
      'doc-123',
      'Sample Document',
      'https://example.com/document',
      'application/pdf',
      responseId,
      eventCount + 2,
    ),
  );

  // Add a citation event
  events.push(
    createCitationEvent(
      'doc-123',
      'Citation from the document',
      'Sample Document',
      responseId,
      eventCount + 3,
    ),
  );

  // Add a reasoning event
  events.push(
    createReasoningEvent(
      'I am thinking about this response',
      responseId,
      eventCount + 4,
    ),
  );

  // Add a tool call event
  events.push(
    createToolCallEvent(
      'calculator',
      'tool-123',
      { x: 5, y: 10 },
      responseId,
      eventCount + 5,
    ),
  );

  // Add a tool return event
  events.push(
    createToolReturnEvent(
      'calculator',
      'tool-123',
      { result: 15 },
      responseId,
      eventCount + 6,
    ),
  );

  // Add a response end event
  events.push(
    createResponseEndEvent(
      'complete',
      { tokens: { input: 100, output: 200 } },
      responseId,
      eventCount + 7,
    ),
  );

  return events;
}

/**
 * Create a mock event timeline state object
 */
export function createMockEventTimeline(
  responseId: string = 'resp-123',
  events: StreamingEvent[] = [],
) {
  // If no events provided, create a default timeline
  const timelineEvents =
    events.length > 0 ? events : createEventTimeline(responseId);

  // Group events by type
  const eventsByType: Record<string, StreamingEvent[]> = {};
  const latestEventByType: Record<string, StreamingEvent> = {};

  timelineEvents.forEach((event) => {
    // Add to type-specific groups
    if (!eventsByType[event.type]) {
      eventsByType[event.type] = [];
    }
    eventsByType[event.type].push(event);

    // Update latest event of this type
    latestEventByType[event.type] = event;
  });

  return {
    events: timelineEvents,
    eventsByType,
    latestEventByType,
  };
}
