/**
 * Debugging utilities to help diagnose and monitor message store issues,
 * particularly focusing on duplicate handler registrations and token replication.
 */

import { handlerRegistry } from '@/lib/store/core-registry';


import logger from '@/lib/utils/logger';

export const printDiagnostics = () => {
  const registryInfo = handlerRegistry.getDebugInfo();

  logger.debug(
    'MessageStoreDiagnostics',
    'Message Store Diagnostics - Registry Status',
    {
      handlersInitialized: registryInfo.handlersInitialized,
      handlerInitCount: registryInfo.handlerInitCount,
      storeCreationCount: registryInfo.storeCreationCount,
      authLogoutListenerCount: registryInfo.authLogoutListenerCount,
    },
  );

  console.log('Transport: SSE');

  if (registryInfo.handlerInitTimeStamps.length > 0) {
    console.log('🔹 Handler Initialization Timestamps:');
    registryInfo.handlerInitTimeStamps.forEach((timestamp, index) => {
      const date = new Date(timestamp);
      console.log(`   ${index + 1}. ${date.toISOString()}`);
    });
  }

  // Only show stack traces in verbose mode - they're large
  console.log(
    '🔹 Initialization Stack Traces Available:',
    registryInfo.handlerInitStackTraces.length,
  );

  console.groupEnd();

  // Return true if there are any signs of multiple initialization
  const hasDuplicates =
    registryInfo.handlerInitCount > 1 ||
    registryInfo.storeCreationCount > 1 ||
    registryInfo.authLogoutListenerCount > 1;

  return {
    hasDuplicates,
    handlerCount: registryInfo.handlerInitCount,
    storeCount: registryInfo.storeCreationCount,
    listenerCount: registryInfo.authLogoutListenerCount,
  };
};

/**
 * Monitor for duplicate streaming events by tracking content events
 * This can be used to detect duplicate event processing
 */
export const monitorForDuplicateEvents = () => {

  console.warn('monitorForDuplicateEvents: Event monitoring not implemented for SSE.');
  return {
    unsubscribe: () => {},
    getStats: () => ({
      totalTrackedEvents: 0,
      duplicateEvents: [],
    }),
  };
};

/**
 * Test logging that will execute when this module is imported
 */
console.log(`Debug utilities loaded at ${new Date().toISOString()}`);
if (typeof window !== 'undefined') {
  // Expose debug utilities to global scope for console access
  (window as any).messageStoreDebug = {
    printDiagnostics,
    monitorForDuplicateEvents,
    registryInfo: handlerRegistry.getDebugInfo,
  };
  console.log('Debug utilities exposed as window.messageStoreDebug');
}
