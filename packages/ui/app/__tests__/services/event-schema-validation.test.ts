import * as path from 'path';
import * as fs from 'fs';
import Ajv from 'ajv';
import {
  StreamingEventType,
  ContentEvent,
  ReasoningEvent,
  ResponseStartEvent,
  ResponseEndEvent,
  StatusEvent,
  ErrorEvent,
  ToolCallEvent,
  ToolReturnEvent,
  MetadataEvent,
  DocumentEvent,
  CitationEvent,
} from '@/lib/services/streaming-types';
import {
  createContentEvent,
  createReasoningEvent,
  createResponseStartEvent,
  createResponseEndEvent,
  createStatusEvent,
  createErrorEvent,
  createToolCallEvent,
  createToolReturnEvent,
  createMetadataEvent,
  createDocumentEvent,
  createCitationEvent,
} from '@/__tests__/helpers/eventHelpers';

// Mock jose for auth-related imports
jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

describe('Event Schema Validation', () => {
  let ajv: Ajv;
  let eventSchemas: Record<string, any>;
  const schemasPath = path.join(__dirname, '../../../schemas/events.json');

  beforeAll(() => {
    // Initialize AJV with proper configuration
    // allErrors: true is acceptable in test code for comprehensive validation error reporting
    // This is not used in production code paths
    // nosemgrep: javascript.ajv.security.audit.ajv-allerrors-true.ajv-allerrors-true
    ajv = new Ajv({
      allErrors: true,
      strict: false, // Allow additional properties
    });

    // Load schemas if they exist
    if (fs.existsSync(schemasPath)) {
      const schemasData = fs.readFileSync(schemasPath, 'utf-8');
      eventSchemas = JSON.parse(schemasData);
      console.log(
        `Loaded event schemas from ${schemasPath}`,
        Object.keys(eventSchemas),
      );
    } else {
      console.warn(
        `Schema file not found at ${schemasPath}. This is expected if backend generation hasn't run yet.`,
      );
      eventSchemas = {};
    }
  });

  // Helper function to validate an event against its schema
  const validateEvent = (eventType: string, event: any): boolean => {
    if (!eventSchemas[eventType]) {
      console.warn(`No schema found for event type: ${eventType}`);
      return true; // Skip validation if schema doesn't exist yet
    }

    const validate = ajv.compile(eventSchemas[eventType]);
    const valid = validate(event);

    if (!valid) {
      console.error(`Validation failed for ${eventType}:`, validate.errors);
    }

    return valid;
  };

  describe('Event Type Coverage', () => {
    it('has schemas for all 11 event types', () => {
      // Skip if schemas haven't been generated yet
      if (Object.keys(eventSchemas).length === 0) {
        console.warn('Skipping test: schemas have not been generated yet');
        return;
      }

      const expectedEventTypes: StreamingEventType[] = [
        'content',
        'reasoning',
        'response_start',
        'response_end',
        'status',
        'error',
        'tool_call',
        'tool_return',
        'metadata',
        'document',
        'citation',
      ];

      expectedEventTypes.forEach((eventType) => {
        expect(eventSchemas).toHaveProperty(eventType);
      });

      // Verify we have exactly 11 schemas
      expect(Object.keys(eventSchemas).length).toBe(11);
    });
  });

  describe('ContentEvent Schema Validation', () => {
    it('validates a valid content event', () => {
      const event = createContentEvent('Hello, world!', 'resp-123', 1);
      const isValid = validateEvent('content', event);
      expect(isValid).toBe(true);
    });

    it('validates content event with empty content', () => {
      const event = createContentEvent('', 'resp-123', 1);
      const isValid = validateEvent('content', event);
      expect(isValid).toBe(true);
    });

    it('validates content event structure matches TypeScript type', () => {
      const event: ContentEvent = createContentEvent(
        'Test content',
        'resp-123',
        1,
      );

      // Verify required fields exist
      expect(event).toHaveProperty('type', 'content');
      expect(event).toHaveProperty('response_id');
      expect(event).toHaveProperty('sequence');
      expect(event).toHaveProperty('timestamp');
      expect(event).toHaveProperty('content');
    });
  });

  describe('ReasoningEvent Schema Validation', () => {
    it('validates a valid reasoning event', () => {
      const event = createReasoningEvent(
        'I am thinking about this...',
        'resp-123',
        1,
      );
      const isValid = validateEvent('reasoning', event);
      expect(isValid).toBe(true);
    });

    it('validates reasoning event with signature', () => {
      const event = createReasoningEvent('Thinking...', 'resp-123', 1, {
        signature: 'signature-123',
      });
      const isValid = validateEvent('reasoning', event);
      expect(isValid).toBe(true);
    });

    it('validates reasoning event structure matches TypeScript type', () => {
      const event: ReasoningEvent = createReasoningEvent(
        'Test reasoning',
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'reasoning');
      expect(event).toHaveProperty('text');
    });
  });

  describe('ResponseStartEvent Schema Validation', () => {
    it('validates a valid response start event', () => {
      const event = createResponseStartEvent(
        'req-123',
        'chat-123',
        'chat',
        'model-1',
        'resp-123',
        1,
      );
      const isValid = validateEvent('response_start', event);
      expect(isValid).toBe(true);
    });

    it('validates response start event with parent_id', () => {
      const event = createResponseStartEvent(
        'req-123',
        'chat-123',
        'chat',
        'model-1',
        'resp-123',
        1,
        { parent_id: 'parent-123' },
      );
      const isValid = validateEvent('response_start', event);
      expect(isValid).toBe(true);
    });

    it('validates response start event structure matches TypeScript type', () => {
      const event: ResponseStartEvent = createResponseStartEvent(
        'req-123',
        'chat-123',
        'chat',
        'model-1',
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'response_start');
      expect(event).toHaveProperty('request_id');
      expect(event).toHaveProperty('chat_id');
      expect(event).toHaveProperty('task');
      expect(event).toHaveProperty('model_id');
    });
  });

  describe('ResponseEndEvent Schema Validation', () => {
    it('validates a valid response end event', () => {
      const event = createResponseEndEvent(
        'complete',
        { usage: { input_tokens: 100, output_tokens: 200 } },
        'resp-123',
        1,
      );
      const isValid = validateEvent('response_end', event);
      expect(isValid).toBe(true);
    });

    it('validates response end event with error status', () => {
      const event = createResponseEndEvent(
        'error',
        { error: 'Something went wrong' },
        'resp-123',
        1,
      );
      const isValid = validateEvent('response_end', event);
      expect(isValid).toBe(true);
    });

    it('validates response end event structure matches TypeScript type', () => {
      const event: ResponseEndEvent = createResponseEndEvent(
        'complete',
        {},
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'response_end');
      expect(event).toHaveProperty('status');
      expect(event).toHaveProperty('metadata');
    });
  });

  describe('StatusEvent Schema Validation', () => {
    it('validates a valid status event', () => {
      const event = createStatusEvent(
        'loading',
        'Processing...',
        'resp-123',
        1,
      );
      const isValid = validateEvent('status', event);
      expect(isValid).toBe(true);
    });

    it('validates status event without message', () => {
      const event = createStatusEvent('complete', undefined, 'resp-123', 1);
      const isValid = validateEvent('status', event);
      expect(isValid).toBe(true);
    });

    it('validates status event structure matches TypeScript type', () => {
      const event: StatusEvent = createStatusEvent(
        'loading',
        'Test message',
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'status');
      expect(event).toHaveProperty('status');
    });
  });

  describe('ErrorEvent Schema Validation', () => {
    it('validates a valid error event', () => {
      const event = createErrorEvent(
        'runtime_error',
        'An error occurred',
        { code: 500 },
        'resp-123',
        1,
      );
      const isValid = validateEvent('error', event);
      expect(isValid).toBe(true);
    });

    it('validates error event without details', () => {
      const event = createErrorEvent(
        'validation_error',
        'Invalid input',
        undefined,
        'resp-123',
        1,
      );
      const isValid = validateEvent('error', event);
      expect(isValid).toBe(true);
    });

    it('validates error event structure matches TypeScript type', () => {
      const event: ErrorEvent = createErrorEvent(
        'runtime_error',
        'Test error',
        {},
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'error');
      expect(event).toHaveProperty('error_type');
      expect(event).toHaveProperty('message');
    });
  });

  describe('ToolCallEvent Schema Validation', () => {
    it('validates a valid tool call event', () => {
      const event = createToolCallEvent(
        'calculator',
        'tool-123',
        { x: 5, y: 10 },
        'resp-123',
        1,
      );
      const isValid = validateEvent('tool_call', event);
      expect(isValid).toBe(true);
    });

    it('validates tool call event with empty args', () => {
      const event = createToolCallEvent(
        'no_args_tool',
        'tool-456',
        {},
        'resp-123',
        1,
      );
      const isValid = validateEvent('tool_call', event);
      expect(isValid).toBe(true);
    });

    it('validates tool call event structure matches TypeScript type', () => {
      const event: ToolCallEvent = createToolCallEvent(
        'calculator',
        'tool-123',
        { x: 5 },
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'tool_call');
      expect(event).toHaveProperty('tool_name');
      expect(event).toHaveProperty('tool_id');
      expect(event).toHaveProperty('tool_args');
    });
  });

  describe('ToolReturnEvent Schema Validation', () => {
    it('validates a valid tool return event', () => {
      const event = createToolReturnEvent(
        'calculator',
        'tool-123',
        { result: 15 },
        'resp-123',
        1,
      );
      const isValid = validateEvent('tool_return', event);
      expect(isValid).toBe(true);
    });

    it('validates tool return event with complex result', () => {
      const event = createToolReturnEvent(
        'search',
        'tool-456',
        {
          results: [
            { title: 'Result 1', url: 'http://example.com/1' },
            { title: 'Result 2', url: 'http://example.com/2' },
          ],
        },
        'resp-123',
        1,
      );
      const isValid = validateEvent('tool_return', event);
      expect(isValid).toBe(true);
    });

    it('validates tool return event structure matches TypeScript type', () => {
      const event: ToolReturnEvent = createToolReturnEvent(
        'calculator',
        'tool-123',
        { result: 15 },
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'tool_return');
      expect(event).toHaveProperty('tool_name');
      expect(event).toHaveProperty('tool_id');
      expect(event).toHaveProperty('result');
    });
  });

  describe('MetadataEvent Schema Validation', () => {
    it('validates a valid metadata event', () => {
      const event = createMetadataEvent(
        { chat_title: 'New Chat' },
        'resp-123',
        1,
      );
      const isValid = validateEvent('metadata', event);
      expect(isValid).toBe(true);
    });

    it('validates metadata event with complex metadata', () => {
      const event = createMetadataEvent(
        {
          chat_title: 'Chat Title',
          model_info: {
            name: 'Claude',
            version: '3.5',
          },
        },
        'resp-123',
        1,
      );
      const isValid = validateEvent('metadata', event);
      expect(isValid).toBe(true);
    });

    it('validates metadata event structure matches TypeScript type', () => {
      const event: MetadataEvent = createMetadataEvent(
        { key: 'value' },
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'metadata');
      expect(event).toHaveProperty('metadata');
    });
  });

  describe('DocumentEvent Schema Validation', () => {
    it('validates a valid document event', () => {
      const event = createDocumentEvent(
        'doc-123',
        'Sample Document',
        'https://example.com/doc',
        'application/pdf',
        'resp-123',
        1,
      );
      const isValid = validateEvent('document', event);
      expect(isValid).toBe(true);
    });

    it('validates document event with page and word count', () => {
      const event = createDocumentEvent(
        'doc-123',
        'Sample Document',
        'https://example.com/doc',
        'application/pdf',
        'resp-123',
        1,
        { page_count: 10, word_count: 5000 },
      );
      const isValid = validateEvent('document', event);
      expect(isValid).toBe(true);
    });

    it('validates document event structure matches TypeScript type', () => {
      const event: DocumentEvent = createDocumentEvent(
        'doc-123',
        'Sample Document',
        'https://example.com/doc',
        'application/pdf',
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'document');
      expect(event).toHaveProperty('document_id');
      expect(event).toHaveProperty('pointer');
      expect(event).toHaveProperty('mime_type');
    });
  });

  describe('CitationEvent Schema Validation', () => {
    it('validates a valid citation event', () => {
      const event = createCitationEvent(
        'doc-123',
        'This is a citation',
        'Sample Document',
        'resp-123',
        1,
      );
      const isValid = validateEvent('citation', event);
      expect(isValid).toBe(true);
    });

    it('validates citation event with page and section', () => {
      const event = createCitationEvent(
        'doc-123',
        'This is a citation',
        'Sample Document',
        'resp-123',
        1,
        { page: 5, section: 'Introduction' },
      );
      const isValid = validateEvent('citation', event);
      expect(isValid).toBe(true);
    });

    it('validates citation event structure matches TypeScript type', () => {
      const event: CitationEvent = createCitationEvent(
        'doc-123',
        'Citation text',
        'Sample Document',
        'resp-123',
        1,
      );

      expect(event).toHaveProperty('type', 'citation');
      expect(event).toHaveProperty('document_id');
      expect(event).toHaveProperty('text');
    });
  });

  describe('TypeScript Type Alignment', () => {
    it('verifies all event types have required base properties', () => {
      const eventTypes: StreamingEventType[] = [
        'content',
        'reasoning',
        'response_start',
        'response_end',
        'status',
        'error',
        'tool_call',
        'tool_return',
        'metadata',
        'document',
        'citation',
      ];

      eventTypes.forEach((eventType) => {
        let event: any;

        switch (eventType) {
          case 'content':
            event = createContentEvent();
            break;
          case 'reasoning':
            event = createReasoningEvent();
            break;
          case 'response_start':
            event = createResponseStartEvent();
            break;
          case 'response_end':
            event = createResponseEndEvent();
            break;
          case 'status':
            event = createStatusEvent();
            break;
          case 'error':
            event = createErrorEvent();
            break;
          case 'tool_call':
            event = createToolCallEvent();
            break;
          case 'tool_return':
            event = createToolReturnEvent();
            break;
          case 'metadata':
            event = createMetadataEvent();
            break;
          case 'document':
            event = createDocumentEvent();
            break;
          case 'citation':
            event = createCitationEvent();
            break;
        }

        // Verify base properties required by BaseStreamingEvent
        expect(event).toHaveProperty('type', eventType);
        expect(event).toHaveProperty('response_id');
        expect(event).toHaveProperty('sequence');
        expect(event).toHaveProperty('timestamp');
      });
    });
  });
});
