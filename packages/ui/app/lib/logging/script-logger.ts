'use client';

/**
 * A simple JSON logger for Node.js scripts that don't have access to the full app logger
 */
export const scriptLogger = {
  debug: (message: string, data?: any) => {
    console.debug(
      JSON.stringify({
        timestamp: new Date().toISOString(),
        level: 'DEBUG',
        category: 'Script',
        message,
        ...(data ? { data } : {}),
      }),
    );
  },

  info: (message: string, data?: any) => {
    console.info(
      JSON.stringify({
        timestamp: new Date().toISOString(),
        level: 'INFO',
        category: 'Script',
        message,
        ...(data ? { data } : {}),
      }),
    );
  },

  warn: (message: string, data?: any) => {
    console.warn(
      JSON.stringify({
        timestamp: new Date().toISOString(),
        level: 'WARN',
        category: 'Script',
        message,
        ...(data ? { data } : {}),
      }),
    );
  },

  error: (message: string, data?: any) => {
    console.error(
      JSON.stringify({
        timestamp: new Date().toISOString(),
        level: 'ERROR',
        category: 'Script',
        message,
        ...(data ? { data } : {}),
      }),
    );
  },
};

export default scriptLogger;
