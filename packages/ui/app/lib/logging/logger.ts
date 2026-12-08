'use client';

/**
 * JSON logger utility for consistent logging across the application
 * Provides structured logging with timestamp and context information
 */

import { env } from '@/lib/env';

export enum LogLevel {
  DEBUG = 0,
  INFO = 1,
  WARN = 2,
  ERROR = 3,
}

// Can be controlled by environment variable in production
const MIN_LOG_LEVEL = env.isProductionBuild ? LogLevel.INFO : LogLevel.DEBUG;

const logHistory: LogEntry[] = [];
const MAX_LOG_ENTRIES = 1000;
const ENABLE_PERSISTENT_LOGGING = false;

interface LogEntry {
  timestamp: string;
  level: LogLevel;
  category: string;
  message: string;
  data?: any;
  correlationId?: string;
}

/**
 * Core logging function that formats all logs as JSON
 */
function logEntry(
  level: LogLevel,
  category: string,
  message: string,
  data?: any,
  correlationId?: string,
) {
  if (level < MIN_LOG_LEVEL) return;

  const timestamp = new Date().toISOString();
  const entry: LogEntry = {
    timestamp,
    level,
    category,
    message,
    correlationId,
    data,
  };

  const levelLabels = ['DEBUG', 'INFO', 'WARN', 'ERROR'];
  const jsonLog = JSON.stringify({
    timestamp: entry.timestamp,
    level: levelLabels[entry.level],
    category: entry.category,
    message: entry.message,
    ...(entry.correlationId ? { correlation_id: entry.correlationId } : {}),
    ...(entry.data ? { data: entry.data } : {}),
  });

  switch (level) {
    case LogLevel.DEBUG:
      console.debug(jsonLog);
      break;
    case LogLevel.INFO:
      console.info(jsonLog);
      break;
    case LogLevel.WARN:
      console.warn(jsonLog);
      break;
    case LogLevel.ERROR:
      console.error(jsonLog);
      break;
  }

  if (ENABLE_PERSISTENT_LOGGING) {
    logHistory.push(entry);

    if (logHistory.length > MAX_LOG_ENTRIES) {
      logHistory.shift();
    }

    if (typeof window !== 'undefined') {
      try {
        localStorage.setItem('appLogs', JSON.stringify(logHistory));
      } catch (_e) {
        // Handle storage failures silently
      }
    }
  }
}

/**
 * Message Stream specific logging with enhanced context
 */
export class MessageStreamLogger {
  private category = 'MessageStream';
  private messageId: string | null = null;
  private chatId: string | null = null;
  private startTime: number | null = null;

  constructor(chatId?: string, messageId?: string) {
    if (chatId) this.chatId = chatId;
    if (messageId) this.messageId = messageId;
  }

  setContext(chatId?: string, messageId?: string) {
    if (chatId) this.chatId = chatId;
    if (messageId) this.messageId = messageId;
    return this;
  }

  startTimer() {
    this.startTime = performance.now();
    return this;
  }

  getElapsedMs(): number | null {
    if (this.startTime === null) return null;
    return Math.round(performance.now() - this.startTime);
  }

  resetTimer() {
    this.startTime = null;
    return this;
  }

  private getCorrelationId(): string {
    const parts: string[] = [];
    if (this.chatId) parts.push(`chat:${this.chatId}`);
    if (this.messageId) parts.push(`msg:${this.messageId}`);
    return parts.length ? parts.join('|') : 'connection';
  }

  logStateChange(from: string, to: string, details?: Record<string, any>) {
    const elapsedMs = this.getElapsedMs();
    const data = {
      ...details,
      states: { from, to },
      ...(elapsedMs !== null ? { elapsedMs } : {}),
    };

    logEntry(
      LogLevel.INFO,
      this.category,
      `State change: ${from} -> ${to}`,
      data,
      this.getCorrelationId(),
    );

    return this;
  }

  logStreamEvent(
    event: 'start' | 'update' | 'complete' | 'error',
    details?: Record<string, any>,
  ) {
    const elapsedMs = this.getElapsedMs();
    const data = {
      ...details,
      ...(elapsedMs !== null ? { elapsedMs } : {}),
    };

    logEntry(
      event === 'error' ? LogLevel.ERROR : LogLevel.INFO,
      this.category,
      `Stream ${event}`,
      data,
      this.getCorrelationId(),
    );

    return this;
  }

  debug(message: string, data?: any) {
    logEntry(
      LogLevel.DEBUG,
      this.category,
      message,
      data,
      this.getCorrelationId(),
    );
    return this;
  }

  info(message: string, data?: any) {
    logEntry(
      LogLevel.INFO,
      this.category,
      message,
      data,
      this.getCorrelationId(),
    );
    return this;
  }

  warn(message: string, data?: any) {
    logEntry(
      LogLevel.WARN,
      this.category,
      message,
      data,
      this.getCorrelationId(),
    );
    return this;
  }

  error(message: string, data?: any) {
    logEntry(
      LogLevel.ERROR,
      this.category,
      message,
      data,
      this.getCorrelationId(),
    );
    return this;
  }
}

export const logger = {
  debug: (
    category: string,
    message: string,
    data?: any,
    correlationId?: string,
  ) => logEntry(LogLevel.DEBUG, category, message, data, correlationId),

  info: (
    category: string,
    message: string,
    data?: any,
    correlationId?: string,
  ) => logEntry(LogLevel.INFO, category, message, data, correlationId),

  warn: (
    category: string,
    message: string,
    data?: any,
    correlationId?: string,
  ) => logEntry(LogLevel.WARN, category, message, data, correlationId),

  error: (
    category: string,
    message: string,
    data?: any,
    correlationId?: string,
  ) => logEntry(LogLevel.ERROR, category, message, data, correlationId),

  forMessageStream: (chatId?: string, messageId?: string) =>
    new MessageStreamLogger(chatId, messageId),

  getLogHistory: () => (ENABLE_PERSISTENT_LOGGING ? [...logHistory] : []),
};

export default logger;
