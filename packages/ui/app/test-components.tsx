'use client';

// This file is for testing components after the refactor
// It imports and renders components that were modified

import React from 'react';
import { Chat } from '@/components/chat/chat';
import { EventStream } from '@/components/chat/event-stream';
import { DocumentSidebar } from '@/components/chat/document-sidebar';

export function TestComponents() {
  return (
    <div>
      <h1>Test Components</h1>

      <h2>Chat Component</h2>
      <div style={{ height: '300px', border: '1px solid #ccc' }}>
        <Chat />
      </div>

      <h2>EventStream Component</h2>
      <div style={{ border: '1px solid #ccc', padding: '10px' }}>
        <EventStream messageId="test-message" />
      </div>

      <h2>DocumentSidebar Component</h2>
      <div style={{ height: '300px', border: '1px solid #ccc' }}>
        <DocumentSidebar chatId="test-chat" />
      </div>
    </div>
  );
}
